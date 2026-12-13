"""Dependency traversal and reusable, context-scoped graph fragments."""
from copy import deepcopy
from dataclasses import dataclass
from itertools import product
from math import prod

from agent.reasoning.analytical_ir import AnalyticalPlan
from agent.runtime.reasoning_cache import fingerprint


def stage_aggregate_calculations(plan):
    """Separate aggregate components from arithmetic without changing their grain."""
    from agent.reasoning.analytical_ir import Node, NamedExpression, col
    changed = set()
    for node in list(plan.nodes):
        if node.kind != "aggregate" or len(node.inputs) != 1 or node.predicate is not None:
            continue
        derived = [named for named in node.expressions if named.expression.kind != "aggregate"
                   and any(value.kind == "aggregate" for value in named.expression.walk())]
        if not derived or len(plan.nodes) >= 96:
            continue
        if any(value.kind == "window" or value.kind == "aggregate" and any(
                child.kind == "aggregate" for arg in value.args for child in arg.walk())
                for named in node.expressions for value in named.expression.walk()):
            continue
        if any(named.name not in node.group_by and not any(value.kind == "aggregate" for value in named.expression.walk())
               for named in node.expressions):
            continue
        serial = len(plan.nodes)
        identifier = "metric_aggregates_" + str(serial)
        while any(existing.id == identifier for existing in plan.nodes):
            serial += 1
            identifier = "metric_aggregates_" + str(serial)
        components = [deepcopy(named) for named in node.expressions
                      if named.name in node.group_by or named.expression.kind == "aggregate"]
        expressions = {named.expression.model_dump_json(): named.name for named in components}
        def rewrite(value, requirements):
            if value.kind == "aggregate":
                key = value.model_dump_json()
                if key not in expressions:
                    name = "component_" + str(len(components))
                    while any(named.name == name for named in components): name += "_"
                    components.append(NamedExpression(name=name, expression=deepcopy(value), requirements=list(requirements)))
                    expressions[key] = name
                return col(identifier, expressions[key])
            result = deepcopy(value)
            result.args = [rewrite(arg, requirements) for arg in value.args]
            return result
        outputs = [NamedExpression(name=named.name, requirements=list(named.requirements),
            expression=col(identifier, named.name) if named.name in node.group_by else rewrite(named.expression, named.requirements))
            for named in node.expressions]
        plan.nodes.append(Node(id=identifier, kind="aggregate", inputs=list(node.inputs),
            expressions=components, group_by=list(node.group_by), grain=list(node.grain),
            requirements=list(node.requirements), definitions=list(node.definitions)))
        node.kind, node.inputs, node.expressions = "derive", [identifier], outputs
        node.group_by, node.grain = [], []
        changed.update({identifier, node.id})
    return changed


@dataclass(frozen=True)
class GraphFragment:
    root: str
    nodes: tuple
    context_fingerprint: str

    def reuse(self, *, schema, authorization, definitions, capabilities, time_context, configuration):
        context = fingerprint([schema, authorization, definitions, capabilities, time_context, configuration])
        if context != self.context_fingerprint:
            raise ValueError("Graph fragment has incompatible schema, authorization, definitions or time context")
        return deepcopy(self.nodes)


def extract_fragment(plan, root, *, schema, authorization, definitions, capabilities, time_context, configuration):
    reachable = ancestors(plan, root)
    return GraphFragment(root, tuple(deepcopy(n) for n in plan.topological() if n.id in reachable),
                         fingerprint([schema, authorization, definitions, capabilities, time_context, configuration]))


def merge_identical_nodes(plan):
    """Common-subexpression reuse inside one schema/definition/permission context.

    Two aliases used by the same join are deliberately retained. No expression,
    predicate, ordering, time literal or definition is dropped from the identity.
    """
    protected = {frozenset(n.inputs) for n in plan.nodes if n.kind == "join"}
    mapping, candidates, origins, result = {}, {}, {}, []
    for original in plan.topological():
        node = deepcopy(original)
        node.inputs = [mapping[i] for i in node.inputs]
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        for expression in expressions:
            for value in expression.walk():
                if value.kind == "column":
                    value.ref = mapping.get(value.ref, value.ref)
        payload = node.model_dump(mode="json")
        payload.pop("id")
        payload.pop("requirements")
        for value in payload["expressions"]:
            value.pop("requirements")
        identity = fingerprint(payload)
        existing = next((candidate for candidate in candidates.get(identity, [])
                         if not any(frozenset((old, original.id)) in protected for old in origins[candidate.id])), None)
        if existing:
            mapping[original.id] = existing.id
            origins[existing.id].add(original.id)
            existing.requirements = sorted(set(existing.requirements + node.requirements))
            for left, right in zip(existing.expressions, node.expressions):
                left.requirements = sorted(set(left.requirements + right.requirements))
        else:
            mapping[original.id] = node.id
            origins[node.id] = {original.id}
            candidates.setdefault(identity, []).append(node)
            result.append(node)
    payload = plan.model_dump(mode="json")
    payload["nodes"] = [n.model_dump(mode="json") for n in result]
    payload["output"] = mapping[plan.output]
    return AnalyticalPlan.model_validate_json(__import__("json").dumps(payload))


def ancestors(plan: AnalyticalPlan, node_id: str) -> set[str]:
    nodes = {n.id: n for n in plan.nodes}
    found = set()
    def visit(key):
        if key in found:
            return
        found.add(key)
        for dep in nodes[key].inputs:
            visit(dep)
    visit(node_id)
    return found


def affected_nodes(plan: AnalyticalPlan, changed: set[str]) -> set[str]:
    affected = set(changed)
    for node in plan.topological():
        if affected.intersection(node.inputs):
            affected.add(node.id)
    return affected


def candidate_fingerprint(plan):
    """Identify equivalent proposals despite operation/field/requirement renames.

    Used only to stop repeated repair attempts; never authorizes execution.
    """
    identities, fields = {}, {}

    def normalize(value):
        if isinstance(value, list):
            return [normalize(item) for item in value]
        if not isinstance(value, dict):
            return value
        if value.get("kind") == "column":
            ref, name = value.get("ref"), value.get("name")
            return {"kind": "column", "ref": identities.get(ref, ref), "name": fields.get(ref, {}).get(name, name)}
        return {key: normalize(item) for key, item in value.items() if key != "requirements"}

    for node in plan.topological():
        values = {named.name: fingerprint(normalize(named.expression.model_dump(mode="json"))) for named in node.expressions}
        payload = node.model_dump(mode="json", exclude={"id", "expressions", "requirements", "inputs", "grain", "group_by"})
        payload = normalize(payload)
        payload["inputs"] = [identities[ref] for ref in node.inputs]
        payload["expressions"] = sorted(values.values())
        for key in ("grain", "group_by"):
            payload[key] = sorted(values.get(name, name) for name in getattr(node, key))
        identities[node.id] = fingerprint(payload)
        if not node.expressions and len(node.inputs) == 1:
            values = fields[node.inputs[0]].copy()
        fields[node.id] = values
    contract = plan.contract.model_dump(mode="json")
    for value in contract["fields"]:
        value["name"] = fields[plan.output].get(value["name"], value["name"])
        value.pop("requirements")
    contract["grain"] = sorted(fields[plan.output].get(name, name) for name in contract["grain"])
    return fingerprint([identities[plan.output], sorted(identities.values()), contract])


def fuse_output_aggregates(plan: AnalyticalPlan) -> set[str]:
    """Share a scan for explicitly requested, otherwise disconnected metrics.

    Only terminal aggregates over the identical input, grouping and row/null
    semantics can fuse. No joins, missing requirements or formulas are invented.
    """
    output = next(n for n in plan.nodes if n.id == plan.output)
    if output.kind != "aggregate":
        return set()
    wanted = {f.name for f in plan.contract.fields}
    reachable = ancestors(plan, plan.output)
    changed = set()
    for candidate in list(plan.nodes):
        if (candidate.kind != "aggregate" or candidate.id in reachable
                or any(candidate.id in n.inputs for n in plan.nodes)
                or any(n.order_by or n.limit is not None or n.predicate for n in (output, candidate))):
            continue
        if any(getattr(candidate, field) != getattr(output, field)
               for field in ("inputs", "group_by", "grain", "nulls", "duplicates", "missing")):
            continue
        existing = {e.name: e for e in output.expressions}
        proposed = {e.name: e for e in candidate.expressions}
        additions = proposed.keys() - existing.keys()
        if (not additions or not additions <= wanted - existing.keys()
                or any(proposed[name].expression != existing[name].expression for name in proposed.keys() & existing.keys())):
            continue
        for named in candidate.expressions:
            if named.name in existing:
                existing[named.name].requirements = sorted(set(existing[named.name].requirements + named.requirements))
            else:
                output.expressions.append(deepcopy(named))
        output.requirements = sorted(set(output.requirements + candidate.requirements))
        output.definitions = sorted(set(output.definitions + candidate.definitions))
        plan.nodes.remove(candidate)
        changed.update((output.id, candidate.id))
    return changed


def resolve_duplicate_bindings(payload, schema, question, history=None):
    """Decode reused operation IDs only if one fully verified binding exists.

    References are scoped to explicit immediate inputs. Self-dependencies are
    excluded, but array order, model confidence and source-name guesses provide
    no evidence. Multiple valid meanings remain an error for model repair.
    """
    from pydantic import ValidationError
    from agent.runtime.execution_budget import active_budget
    from agent.reasoning.ambiguity_resolver import ground_verified_definitions
    from agent.reasoning.tot_controller import deterministic_repair
    from agent.verification.plan_verifier import verify_plan
    budget = active_budget.get()
    nodes = payload.get("nodes")
    if not isinstance(nodes, list) or not all(isinstance(n, dict) and isinstance(n.get("id"), str)
            and isinstance(n.get("inputs", []), list) and all(isinstance(i, str) for i in n.get("inputs", [])) for n in nodes):
        return None
    ids = [n["id"] for n in nodes]
    duplicated = {key for key in ids if ids.count(key) > 1}
    if not duplicated or not isinstance(payload.get("output"), str):
        return None
    if any(len(n.get("inputs", [])) != len(set(n.get("inputs", []))) for n in nodes):
        return None  # Repeated input aliases need more evidence than one binding.
    renamed, used, alternatives = [], set(ids), {}
    for index, node in enumerate(nodes):
        key = node["id"]
        if key in duplicated:
            key = f"{key}__binding_{index}"
            while key in used:
                key += "_"
            used.add(key)
            alternatives.setdefault(node["id"], []).append(key)
        renamed.append(key)
    slots, options = [], []
    for index, node in enumerate(nodes):
        for key in node.get("inputs", []):
            if key in duplicated:
                slots.append((index, key))
                options.append([choice for choice in alternatives[key] if choice != renamed[index]])
    if payload["output"] in duplicated:
        slots.append((None, payload["output"]))
        options.append(alternatives[payload["output"]])
    maximum = budget.max_active_candidates if budget else 3
    attempted = budget.structural_candidate_attempts if budget else 0
    if not slots or not all(options) or prod(map(len, options)) > maximum - attempted:
        return None
    verified, remaining_repairs = {}, budget.max_repairs if budget else 3
    for choices in product(*options):
        if budget:
            budget.check()
            budget.structural_candidate_attempts += 1
        candidate = deepcopy(payload)
        bindings = dict(zip(slots, choices))
        for index, node in enumerate(candidate["nodes"]):
            node["id"] = renamed[index]
            scope = {key: bindings[(index, key)] for key in node.get("inputs", []) if (index, key) in bindings}
            node["inputs"] = [scope.get(key, key) for key in node.get("inputs", [])]
            def bind(value):
                if isinstance(value, dict):
                    if value.get("kind") == "column" and value.get("ref") in scope:
                        value["ref"] = scope[value["ref"]]
                    for child in value.values():
                        bind(child)
                elif isinstance(value, list):
                    for child in value:
                        bind(child)
            for field in ("expressions", "predicate", "order_by"):
                bind(node.get(field))
        candidate["output"] = bindings.get((None, payload["output"]), payload["output"])
        try:
            plan = AnalyticalPlan.model_validate_json(__import__("json").dumps(candidate))
            plan = ground_verified_definitions(plan, schema, question, history)
        except (ValidationError, ValueError):
            continue  # Invalid references/cycles cannot be candidate bindings.
        report, _ = verify_plan(plan, schema, question, history)
        if not report.verified and remaining_repairs:
            remaining_repairs -= 1
            repaired, _ = deterministic_repair(plan, report, schema, question)
            if repaired is not None:
                plan = repaired
                report, _ = verify_plan(plan, schema, question, history)
        if report.verified:
            verified[plan.fingerprint()] = plan
    return next(iter(verified.values())) if len(verified) == 1 else None


def column_identity(plan: AnalyticalPlan, node_id: str, name: str):
    """Trace exact column passthrough; transformed values remain distinct.

    This never bypasses a relational operation. Consumers can rebind an ancestor
    field to an immediate input only when that input exposes this same identity.
    Aggregates, arithmetic, dates and windows stop the trace at their own field.
    """
    indexed, visited = {n.id: n for n in plan.nodes}, set()
    while node_id in indexed and (node_id, name) not in visited:
        visited.add((node_id, name))
        node = indexed[node_id]
        matches = [e for e in node.expressions if e.name == name]
        if len(matches) > 1:
            return None
        named = matches[0] if matches else None
        if named is not None:
            if named.expression.kind != "column":
                return node_id, name
            node_id, name = named.expression.ref, named.expression.name
        elif node.kind == "source":
            return node_id, name
        elif len(node.inputs) == 1 and not node.expressions and node.kind in {"filter", "compare", "sort", "limit", "output"}:
            node_id = node.inputs[0]
        elif node.kind == "join" and node.join_type in {"semi", "anti"} and not node.expressions:
            node_id = node.inputs[0]
        else:
            return None
    return None


def exactly_one_row(plan: AnalyticalPlan, node_id: str) -> bool:
    """Global aggregates return one row, even for empty input; filters may not."""
    indexed = {n.id: n for n in plan.nodes}
    node, visited = indexed[node_id], set()
    while node.id not in visited:
        visited.add(node.id)
        if node.kind == "aggregate":
            return not node.group_by and node.predicate is None
        if node.kind not in {"project", "derive", "sort", "limit", "output"} or len(node.inputs) != 1 or node.predicate:
            return False
        node = indexed[node.inputs[0]]
    return False


def scalar_broadcast(plan: AnalyticalPlan, node) -> bool:
    return (node.kind == "join" and node.join_type == "inner" and len(node.inputs) == 2
        and node.predicate is not None and node.predicate.kind == "literal" and node.predicate.value is True
        and any(exactly_one_row(plan, dep) for dep in node.inputs))
