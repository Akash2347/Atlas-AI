"""Verified entity-metric comparisons with independent population means.

Lower only a model's explicit comparisons with an established reference-grain
definition. Keys, metrics and displayed attributes come from current metadata.
"""
from dataclasses import dataclass
import re

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Definition,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
    OutputField,
)
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.verification.constraint_registry import AggregateBinding


@dataclass(frozen=True)
class MeanRequest:
    metric: AggregateBinding
    comparison: str


@dataclass(frozen=True)
class GroupReference:
    group: str
    operator: str
    comparison: str
    target_text: str = ""


def group_reference_requests(question):
    requests = []
    for match in re.finditer(r"\b(above|below|exceeds?|higher than|lower than)\s+"
            r"(?:their\s+|its\s+|the\s+)?([\w]+(?:[ -][\w]+){0,2})(?:'s|’s)\s+(average|mean|median)\b", question, re.I):
        target = re.split(r"\b(?:whose|where|having|but|and)\b", question[:match.start()], flags=re.I)[-1].strip()
        requests.append(GroupReference(match[2].casefold(), "median" if match[3].casefold() == "median" else "avg",
            "lt" if match[1].casefold() in {"below", "lower than"} else "gt", target))
    return requests


def group_reference_bindings(schema, group):
    """Keep complete inspected group keys, including composite identities."""
    from agent.reasoning.deterministic_planner import words, source_aliases, verified_keys
    from agent.reasoning.requirements import source_catalog
    def stems(value):
        return tuple(word[:-1] if len(word) > 3 and word.endswith("s") else word for word in words(value))
    catalog, bindings, entity_bindings = source_catalog(schema), [], []
    target = stems(group)
    for source, metadata in catalog:
        keys = verified_keys(metadata) if target in {stems(" ".join(alias)) for alias in source_aliases(source, metadata)} else []
        if keys:
            entity_bindings.extend((source, tuple(key)) for key in keys)
        else:
            bindings.extend((source, (name,)) for name in metadata.get("columns", {}) if stems(name) == target)
    bindings = entity_bindings or bindings
    if not bindings:
        import sqlglot
        from sqlglot import exp
        for identifier, text in (schema.get("verified_definitions") or {}).items():
            parts = re.split(r"\bmeans\b", text, maxsplit=1, flags=re.I)
            if len(parts) != 2 or target not in {stems(identifier), stems(parts[0].strip())}: continue
            try: column = sqlglot.parse_one(parts[1].strip().rstrip("."))
            except sqlglot.errors.SqlglotError: continue
            if not isinstance(column, exp.Column): continue
            matches = [(source, (column.name,)) for source, metadata in catalog
                if column.name in metadata.get("columns", {}) and (not column.table or stems(column.table) in {
                    stems(" ".join(alias)) for alias in source_aliases(source, metadata)})]
            if len(matches) == 1: bindings.extend(matches)
    return list({(source.model_dump_json(), keys): (source, keys) for source, keys in bindings}.values())


def group_key_origins(schema, group):
    """Equivalent key columns come only from inspected complete relationships."""
    from agent.source_ranker import _verified_relationships
    graph = {}
    def connect(left, right):
        graph.setdefault(left, set()).add(right)
        graph.setdefault(right, set()).add(left)
    for dbid, database in schema.get("sql", {}).get("databases", {}).items():
        for relation in _verified_relationships(database):
            for left, right in zip(relation["from_columns"], relation["to_columns"]):
                connect(("sql", dbid, relation["from_table"], left), ("sql", dbid, relation["to_table"], right))
    for relation in schema.get("verified_relationships", []):
        left, right = relation["left"], relation["right"]
        for a, b in zip(left["columns"], right["columns"]):
            connect(tuple(left["source"][key] for key in ("kind", "source_id", "table")) + (a,),
                    tuple(right["source"][key] for key in ("kind", "source_id", "table")) + (b,))
    result = []
    for source, keys in group_reference_bindings(schema, group):
        components = []
        for key in keys:
            pending, visited = [(source.kind, source.source_id, source.table, key)], set()
            while pending:
                current = pending.pop()
                if current in visited: continue
                visited.add(current)
                pending.extend(graph.get(current, set()) - visited)
            components.append(frozenset(visited))
        result.append(tuple(components))
    return result


def relative_mean_requests(schema, question):
    from agent.verification.question_constraints import aggregate_definition_bindings, metric_label_matches
    segments = list(re.finditer(r"\b(above|below)[ -](?:average|mean)\s+(.+?)(?=\s+(?:but|and|or)\b|[?.;,]|$)", question, re.I))
    if not segments: return [], []
    bindings = list(aggregate_definition_bindings(question, schema))
    requests = []
    for segment in segments:
        candidates = [b for b, labels in bindings if isinstance(b, AggregateBinding) and metric_label_matches(labels, segment[2])]
        if len(candidates) != 1:
            return segments, []
        requests.append(MeanRequest(candidates[0], "gt" if segment[1].casefold() == "above" else "lt"))
    return segments, requests


def mean_layout(schema, question):
    from agent.verification.entity_grain import requested_entity_sources
    from agent.reasoning.deterministic_planner import source_aliases, verified_keys
    from agent.verification.question_constraints import _words
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.schema_repairs import lookup_column_maps
    segments, requests = relative_mean_requests(schema, question)
    if not segments: return None
    targets = requested_entity_sources(schema, question)
    if not segments or len(requests) != len(segments) or len(targets) != 1:
        return None
    entity, metadata = targets[0]
    policies = []
    for identifier, text in (schema.get("verified_definitions") or {}).items():
        # Reference population and NULL policy must be explicitly established.
        if (not re.search(r"\b(?:average|mean)\s+of\s+(?:the\s+)?per[- ]", text, re.I)
                or not re.search(r"\bexcluding\s+NULL\s+metrics\b", text, re.I)
                or re.search(r"\b(?:weighted|rolling|median|percent|ratio|only|where|when|unless|except)\b", text, re.I)):
            continue
        if any(re.search(r"\bper[- ]" + re.escape(" ".join(_words(" ".join(alias)))).replace(r"\ ", r"[- ]") + r"s?\s+metrics\b", text, re.I)
               for alias in source_aliases(entity, metadata)):
            policies.append(identifier)
    if len(policies) != 1:
        return None
    catalog = {s.model_dump_json(): m for s, m in source_catalog(schema)}
    options = []
    for key in verified_keys(metadata):
        mappings = {}
        for request in requests:
            binding = request.metric
            text = schema["verified_definitions"].get(binding.definition, "")
            text = re.sub(r"\bNULL\s+\w+\s+remain\s+NULL\s+when\s+no\s+non[- ]NULL\s+\w+\s+exist\b", "", text, flags=re.I)
            if (binding.source == entity or binding.operator not in {"sum", "avg", "min", "max"} or binding.distinct
                    or re.search(r"\b(?:weighted|conditional|where|when|unless|except|excluding|converted)\b|\bonly\b(?!\s+non[- ]?null\b)", text, re.I)):
                break
            candidates = [m for m in lookup_column_maps(schema, binding.source, entity,
                set(catalog.get(binding.source.model_dump_json(), {}).get("columns", {})), include_identity=False)
                if set(m.values()) == set(key) and len(m) == len(key)]
            if len(candidates) != 1:
                break
            mappings[binding.source.model_dump_json()] = candidates[0]
        else:
            options.append((tuple(key), mappings))
    if len(options) != 1:
        return None
    return entity, metadata, requests, policies[0], *options[0]


def _physical(plan, value):
    if value.kind != "column": return None
    identity = column_identity(plan, value.ref, value.name)
    node = next((n for n in plan.nodes if identity and n.id == identity[0]), None)
    return (node.source, identity[1]) if node and node.kind == "source" else None


def requested_entity_fields(metadata, question):
    from agent.verification.question_constraints import _words
    tokens = _words(question)
    return [name for name in metadata.get("columns", {}) if (parts := _words(name))
            and any(tokens[i:i + len(parts)] == parts for i in range(len(tokens)))]


def lower_relative_means(plan, schema, question):
    from agent.reasoning.clause_coverage import decompose_question
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.question_constraints import question_filter_hints
    from agent.verification.plan_verifier import verify_plan, _join_pairs
    layout = mean_layout(schema, question)
    if (not layout or len(decompose_question(question)) != 1 or question_filter_hints(question, schema)
            or selection_facts(question, schema)
            or re.search(r"\b(?:or|where|during|between|before|after|except|excluding|since|weighted|define|means|ordered|sorted|months?|years?)\b", question, re.I)
            or re.search(r"\b(?:in|at|from|within|across|only|without|provided|unless|if|not)\b", question, re.I)
            or any(r.kind not in {"comparison", "definition", "output", "metric", "dimension"} for r in plan.requirements)):
        return None
    entity, metadata, requests, policy, keys, mappings = layout
    allowed = {entity.model_dump_json(), *(r.metric.source.model_dump_json() for r in requests)}
    reachable = ancestors(plan, plan.output)
    raw_metrics, means = {}, {}
    for node in plan.nodes:
        if (node.kind not in {"source", "join", "aggregate", "filter", "compare", "project", "output"}
                or node.id not in reachable and not (node.kind == "source" and node.source == entity)
                or node.limit is not None or node.order_by or node.duplicates != "preserve"
                or node.nulls == "zero" or node.missing != "preserve"
                or node.source and node.source.model_dump_json() not in allowed):
            return None
        if node.kind == "source" and node.expressions: return None
        for named in node.expressions:
            value = named.expression
            if value.kind == "column": continue
            if value.kind != "aggregate" or len(value.args) != 1 or value.distinct:
                return None
            binding = _physical(plan, value.args[0])
            matched = [i for i, r in enumerate(requests) if binding == (r.metric.source, r.metric.column) and value.op == r.metric.operator]
            if len(matched) == 1:
                raw_metrics[node.id, named.name] = matched[0]
            elif value.op == "avg" and value.args[0].kind == "column":
                means[node.id, named.name] = column_identity(plan, value.args[0].ref, value.args[0].name)
            else:
                return None
    if set(raw_metrics.values()) != set(range(len(requests))): return None
    def entity_column(value):
        origin = _physical(plan, value)
        if not origin: return None
        source, name = origin
        return name if source == entity else mappings.get(source.model_dump_json(), {}).get(name)
    seen = set()
    for node in plan.nodes:
        if not node.predicate: continue
        if node.kind == "join":
            def equality_only(value):
                return bool(value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
                    or value.op == "and" and value.args and all(equality_only(a) for a in value.args))
            if node.join_type not in {"inner", "left"} or not equality_only(node.predicate): return None
            pairs = [(entity_column(a), entity_column(b)) for a, b in _join_pairs(node.predicate)]
            if len(pairs) != len(keys) or {a for a, b in pairs if a is not None and a == b} != set(keys): return None
        else:
            from agent.verification.temporal_verifier import _necessary
            terms = _necessary(node.predicate)
            if any(e.op == "or" for e in node.predicate.walk()): return None
            for term in terms:
                if term.op not in {"gt", "lt"} or len(term.args) != 2: return None
                a, b = term.args
                if a.kind != "column": return None
                identity = column_identity(plan, a.ref, a.name)
                request_index = raw_metrics.get(identity)
                if request_index is None or term.op != requests[request_index].comparison: return None
                if b.kind == "aggregate" and b.op == "avg" and not b.distinct and len(b.args) == 1 and b.args[0].kind == "column":
                    other = column_identity(plan, b.args[0].ref, b.args[0].name)
                elif b.kind == "column":
                    other = means.get(column_identity(plan, b.ref, b.name))
                else: return None
                if other != identity: return None
                seen.add(request_index)
    if seen != set(range(len(requests))): return None
    # Every original output must retain its inspected physical/metric binding.
    output_bindings = {}
    for field in plan.contract.fields:
        identity = column_identity(plan, plan.output, field.name)
        if identity in raw_metrics:
            output_bindings[field.name] = ("metric", raw_metrics[identity])
        elif (name := entity_column(col(plan.output, field.name))) is not None:
            output_bindings[field.name] = ("entity", name)
        else: return None
    ids = [r.id for r in plan.requirements]
    def named(name, value): return N(name=name, expression=value, requirements=ids)
    nodes = [Node(id="mean_entity", kind="source", source=entity)]
    current, available = nodes[0].id, list(metadata["columns"])
    metric_names = []
    for i, request in enumerate(requests):
        binding = request.metric
        fact = Node(id=f"mean_fact_{i}", kind="source", source=binding.source)
        reverse = {b: a for a, b in mappings[binding.source.model_dump_json()].items()}
        name = f"atlas_entity_metric_{i}"
        while name in available: name += "_"
        metric_names.append(name)
        key_aliases = [f"atlas_key_{j}" for j in range(len(keys))]
        aggregate = Node(id=f"mean_metric_{i}", kind="aggregate", inputs=[fact.id], requirements=ids,
            definitions=[binding.definition], group_by=key_aliases, grain=key_aliases, expressions=[
                *[named(alias, col(fact.id, reverse[key])) for alias, key in zip(key_aliases, keys)],
                named(name, E(kind="aggregate", op=binding.operator, args=[col(fact.id, binding.column)]))])
        predicate = None
        for key, alias in zip(keys, key_aliases):
            equality = E(kind="binary", op="eq", args=[col(current, key), col(aggregate.id, alias)])
            predicate = equality if predicate is None else E(kind="binary", op="and", args=[predicate, equality])
        joined = Node(id=f"mean_roster_{i}", kind="join", join_type="left", inputs=[current, aggregate.id],
            predicate=predicate, requirements=ids, expressions=[*[named(n, col(current, n)) for n in available], named(name, col(aggregate.id, name))])
        nodes += [fact, aggregate, joined]
        current, available = joined.id, available + [name]
    references = [f"atlas_reference_mean_{i}" for i in range(len(requests))]
    while set(references) & set(available): references = [n + "_" for n in references]
    scalar = Node(id="mean_population", kind="aggregate", inputs=[current], requirements=ids, definitions=[policy],
        expressions=[named(alias, E(kind="aggregate", op="avg", args=[col(current, name)])) for alias, name in zip(references, metric_names)])
    broadcast = Node(id="mean_broadcast", kind="join", inputs=[current, scalar.id], predicate=literal(True), requirements=ids,
        expressions=[*[named(n, col(current, n)) for n in available], *[named(n, col(scalar.id, n)) for n in references]])
    predicate = None
    for request, metric, reference in zip(requests, metric_names, references):
        term = E(kind="binary", op=request.comparison, args=[col(broadcast.id, metric), col(broadcast.id, reference)])
        predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
    selected = Node(id="mean_selected", kind="filter", inputs=[broadcast.id], predicate=predicate, requirements=ids)
    payload = plan.model_dump(mode="python")
    for name in requested_entity_fields(metadata, question):
        if name not in output_bindings:
            output_bindings[name] = ("entity", name)
            payload["contract"]["fields"].append(OutputField(name=name, dtype="unknown", requirements=ids).model_dump(mode="python"))
    output = Node(id="mean_output", kind="project", inputs=[selected.id], requirements=ids,
        expressions=[named(name, col(selected.id, metric_names[value] if kind == "metric" else value))
                     for name, (kind, value) in output_bindings.items()])
    nodes += [scalar, broadcast, selected, output]
    payload.update(nodes=[n.model_dump(mode="python") for n in nodes], output=output.id)
    for identifier in {policy, *(r.metric.definition for r in requests)}:
        if not any(d["id"] == identifier for d in payload["definitions"]):
            payload["definitions"].append(Definition(id=identifier, origin="metadata", text=schema["verified_definitions"][identifier], evidence="Verified workspace metadata").model_dump(mode="python"))
    result = AnalyticalPlan.model_validate(payload)
    _, ctx = verify_plan(result, schema, question)
    for field in result.contract.fields:
        if field.dtype == "unknown" and field.name in ctx.shapes[result.output].fields:
            field.dtype = ctx.shapes[result.output].fields[field.name].dtype
    return result if verify_plan(result, schema, question)[0].verified else None
