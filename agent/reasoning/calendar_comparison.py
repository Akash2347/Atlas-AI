"""Typed current/prior calendar comparisons grounded in one verified metric."""
from dataclasses import dataclass
from datetime import date, timedelta
import re

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Definition,
    Expression as E,
    literal,
    NamedExpression as N,
    Node,
)
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.verification.constraint_registry import AggregateBinding


@dataclass(frozen=True)
class CalendarChange:
    metric: AggregateBinding
    unit: str
    comparison: str
    current: date
    previous: date
    following: date

    @property
    def disclosure(self):
        return ("Comparison scope: current calendar " + self.unit + " starting " + self.current.isoformat()
                + " versus the previous calendar " + self.unit + " starting " + self.previous.isoformat()
                + ". The current period may be incomplete; missing values remain NULL.")


def calendar_change(schema, question, *, today=None):
    from agent.verification.question_constraints import aggregate_definition_bindings
    directions = {"increased": "gt", "increasing": "gt", "decreased": "lt", "decreasing": "lt",
                  "higher": "gt", "greater": "gt", "lower": "lt", "less": "lt"}
    comparison = re.search(r"\b(" + "|".join(directions) + r")\b.*?\b(?:compared\s+(?:with|to)|versus|than)\s+(?:the\s+)?(?:previous|last)\s+(month|year)\b", question, re.I)
    if (not comparison or re.search(r"\b(?:not|over\s+time|recorded|each\s+(?:month|year)|every\s+(?:month|year)|historical|fiscal|financial)\b", question, re.I)
            or any(re.search(r"\b(?:fiscal|financial)\s+(?:calendar|months?|years?|periods?)\b", text, re.I)
                   for text in (schema.get("verified_definitions") or {}).values())):
        return None
    bindings = [b for b, _ in aggregate_definition_bindings(question, schema) if isinstance(b, AggregateBinding)]
    if len(bindings) != 1: return None
    binding = bindings[0]
    text = (schema.get("verified_definitions") or {}).get(binding.definition, "")
    text = re.sub(r"\bNULL\s+\w+\s+remain\s+NULL\s+when\s+no\s+non[- ]NULL\s+\w+\s+exist\b", "", text, flags=re.I)
    if (binding.operator not in {"sum", "avg", "min", "max"} or binding.distinct
            or re.search(r"\b(?:weighted|conditional|where|when|unless|except|excluding|converted|rolling|cumulative)\b|\bonly\b(?!\s+non[- ]?null\b)", text, re.I)):
        return None
    from agent.runtime.execution_budget import active_budget
    budget = active_budget.get()
    today = today or (budget.reference_timestamp.date() if budget else date.today())
    unit = comparison[2].casefold()
    if unit == "year":
        current, previous, following = date(today.year, 1, 1), date(today.year - 1, 1, 1), date(today.year + 1, 1, 1)
    else:
        current = today.replace(day=1)
        previous = (current - timedelta(days=1)).replace(day=1)
        following = (current + timedelta(days=32)).replace(day=1)
    return CalendarChange(binding, unit, directions[comparison[1].casefold()], current, previous, following)


def lower_calendar_comparison(plan, schema, question):
    from agent.reasoning.clause_coverage import decompose_question
    from agent.reasoning.question_operations import selection_facts
    from agent.reasoning.temporal_policy import period_layout
    from agent.reasoning.relative_means import _physical
    from agent.verification.question_constraints import question_filter_hints
    from agent.verification.plan_verifier import verify_plan, _join_pairs
    policy = calendar_change(schema, question)
    if (not policy or len(decompose_question(question)) != 1 or question_filter_hints(question, schema)
            or selection_facts(question, schema)
            or re.search(r"\b(?:or|where|during|between|before|after|except|excluding|since|weighted|define|means|ordered|sorted|only|without|unless|in|at|within|from|by|across|per|each)\b", question, re.I)
            or any(d.origin != "metadata" for d in plan.definitions)
            or any(r.kind not in {"comparison", "definition", "output", "metric", "dimension", "time"} for r in plan.requirements)):
        return None
    layout = period_layout(schema, question, policy)
    if not layout: return None
    allowed = {layout.entity.model_dump_json(), policy.metric.source.model_dump_json()}
    aliases = set()
    for node in plan.nodes:
        if (node.source and node.source.model_dump_json() not in allowed
                or node.limit is not None or node.order_by or node.duplicates != "preserve"
                or node.nulls == "zero" or node.missing != "preserve"
                or node.kind not in {"source", "join", "aggregate", "filter", "compare", "project", "output"}): return None
        if node.kind == "source" and node.expressions: return None
        for named in node.expressions:
            e = named.expression
            if e.kind == "column": continue
            if (e.kind != "aggregate" or e.op != policy.metric.operator or e.distinct != policy.metric.distinct
                    or len(e.args) != 1 or _physical(plan, e.args[0]) != (policy.metric.source, policy.metric.column)): return None
            aliases.add((node.id, named.name))
    if not aliases: return None
    indexed = {n.id: n for n in plan.nodes}
    metric_nodes = {identifier for identifier, _ in aliases}
    date_scopes = {}
    for node in plan.nodes:
        p = node.predicate
        if not p or node.kind == "join" or p.op != "eq" or len(p.args) != 2: continue
        a, b = p.args
        if a.kind == "literal": a, b = b, a
        if _physical(plan, a) != (policy.metric.source, layout.date_column): continue
        if b.kind != "literal" or b.value not in {policy.current.isoformat(), policy.previous.isoformat()}: return None
        date_scopes[node.id] = "current" if b.value == policy.current.isoformat() else "previous"
    if date_scopes and (set(date_scopes.values()) != {"current", "previous"} or not calendar_operation_scope(schema, question)):
        return None
    roles = {}
    for identifier in metric_nodes:
        periods = {date_scopes[n] for n in ancestors(plan, identifier) if n in date_scopes}
        if len(periods) > 1: return None
        if periods: roles[identifier] = next(iter(periods))
    def entity_column(value):
        origin = _physical(plan, value)
        if origin:
            source, name = origin
            if source == layout.entity and name in layout.entity_keys: return name
            if source == policy.metric.source: return layout.mapping.get(name)
        # A model may refer to a certified key it omitted from an aggregate's
        # projection. Restore it only on an already bound entity metric.
        if value.kind == "column" and value.ref in metric_nodes and value.name in layout.mapping:
            return layout.mapping[value.name]
        return None
    def equalities(e):
        return bool(e.op == "eq" and len(e.args) == 2 and all(v.kind == "column" for v in e.args)
            or e.op == "and" and e.args and all(equalities(v) for v in e.args))
    comparisons = 0
    for node in plan.nodes:
        if not node.predicate: continue
        if node.id in date_scopes: continue
        if node.kind == "join" or equalities(node.predicate):
            if node.kind == "join" and node.join_type not in {"inner", "left"} or not equalities(node.predicate): return None
            columns = []
            for a, b in _join_pairs(node.predicate):
                left, right = entity_column(a), entity_column(b)
                if left is None or left != right: return None
                columns.append(left)
            if len(columns) != len(layout.entity_keys) or set(columns) != set(layout.entity_keys): return None
        else:
            # This local repair replaces an incorrectly undated comparison
            # only when the question and existing metric establish its meaning.
            p = node.predicate
            if p.op != policy.comparison or len(p.args) != 2 or p.args[0].kind != "column": return None
            identity = column_identity(plan, p.args[0].ref, p.args[0].name)
            b = p.args[1]
            if identity not in aliases: return None
            if (b.kind == "aggregate" and b.op == "avg" and not b.distinct and len(b.args) == 1
                    and b.args[0].kind == "column" and column_identity(plan, b.args[0].ref, b.args[0].name) == identity):
                comparisons += 1
            elif b.kind == "column" and column_identity(plan, b.ref, b.name) in aliases:
                other = column_identity(plan, b.ref, b.name)
                if date_scopes and (roles.get(identity[0]) != "current" or roles.get(other[0]) != "previous"): return None
                comparisons += 1
            else: return None
    if comparisons != 1: return None
    from agent.reasoning.deterministic_planner import words
    metric_aliases = {name for _, name in aliases}
    metric_outputs = {}
    for field in plan.contract.fields:
        if field.name in layout.entity_metadata["columns"] or field.name in layout.mapping: continue
        identity = column_identity(plan, plan.output, field.name)
        if identity in aliases and identity[0] in roles:
            metric_outputs[field.name] = roles[identity[0]]
        elif field.name in metric_aliases and not set(words(field.name)) & {"previous", "prior", "last"}:
            metric_outputs[field.name] = "current"
        else: return None
    return _compile_calendar_operation(plan.model_dump(mode="python"), schema, question, policy, layout, metric_outputs)


def _compile_calendar_operation(payload, schema, question, policy, layout, metric_outputs):
    """Lower a completely bound calendar operation to the shared graph/IR."""
    from agent.verification.plan_verifier import verify_plan
    ids = [r["id"] for r in payload["requirements"]]
    def named(name, expression): return N(name=name, expression=expression, requirements=ids)
    fact = Node(id="calendar_fact", kind="source", source=policy.metric.source)
    owner = Node(id="calendar_entity", kind="source", source=layout.entity)
    nodes = [fact, owner]
    aggregates = []
    for role, start, stop in (("current", policy.current, policy.following), ("previous", policy.previous, policy.current)):
        filtered = Node(id="calendar_" + role, kind="filter", inputs=[fact.id], requirements=ids,
            predicate=E(kind="binary", op="and", args=[
                E(kind="binary", op="ge", args=[col(fact.id, layout.date_column), literal(start.isoformat())]),
                E(kind="binary", op="lt", args=[col(fact.id, layout.date_column), literal(stop.isoformat())])]))
        aggregate = Node(id="calendar_" + role + "_metric", kind="aggregate", inputs=[filtered.id], group_by=list(layout.fact_keys),
            grain=list(layout.fact_keys), requirements=ids, definitions=[policy.metric.definition], expressions=[
                *[named(key, col(filtered.id, key)) for key in layout.fact_keys],
                named("atlas_period_metric", E(kind="aggregate", op=policy.metric.operator, args=[col(filtered.id, policy.metric.column)]))])
        nodes += [filtered, aggregate]; aggregates.append(aggregate)
    current, previous = aggregates
    predicate = None
    for key in layout.fact_keys:
        term = E(kind="binary", op="eq", args=[col(current.id, key), col(previous.id, key)])
        predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
    joined = Node(id="calendar_metrics", kind="join", inputs=[current.id, previous.id], predicate=predicate, requirements=ids,
        expressions=[*[named(key, col(current.id, key)) for key in layout.fact_keys],
            named("atlas_current_metric", col(current.id, "atlas_period_metric")), named("atlas_previous_metric", col(previous.id, "atlas_period_metric"))])
    selected = Node(id="calendar_selected", kind="filter", inputs=[joined.id], requirements=ids,
        predicate=E(kind="binary", op=policy.comparison, args=[col(joined.id, "atlas_current_metric"), col(joined.id, "atlas_previous_metric")]))
    predicate = None
    for fk, pk in zip(layout.fact_keys, layout.entity_keys):
        term = E(kind="binary", op="eq", args=[col(selected.id, fk), col(owner.id, pk)])
        predicate = term if predicate is None else E(kind="binary", op="and", args=[predicate, term])
    outputs = []
    for field in payload["contract"]["fields"]:
        name = field["name"]
        if name in layout.entity_metadata["columns"]:
            if name in metric_outputs: return None
            value = col(owner.id, name)
        elif name in layout.mapping:
            value = col(owner.id, layout.mapping[name])
        elif name in metric_outputs:
            value = col(selected.id, "atlas_previous_metric" if metric_outputs[name] == "previous" else "atlas_current_metric")
        else: return None
        outputs.append(named(name, value))
    output = Node(id="calendar_output", kind="join", inputs=[selected.id, owner.id], predicate=predicate, expressions=outputs, requirements=ids)
    nodes += [joined, selected, output]
    payload.update(nodes=[n.model_dump(mode="python") for n in nodes], output=output.id)
    identifier = policy.metric.definition
    if not any(d["id"] == identifier for d in payload["definitions"]):
        payload["definitions"].append(Definition(id=identifier, origin="metadata", text=schema["verified_definitions"][identifier], evidence="Verified workspace metadata").model_dump(mode="python"))
    result = AnalyticalPlan.model_validate(payload)
    _, ctx = verify_plan(result, schema, question)
    for field in result.contract.fields:
        if field.dtype == "unknown" and field.name in ctx.shapes[result.output].fields: field.dtype = ctx.shapes[result.output].fields[field.name].dtype
    return result if verify_plan(result, schema, question)[0].verified else None


def deterministic_calendar_plan(question, schema, history=None):
    """An existing-planner strategy, usable only for a fully grounded clause."""
    from agent.reasoning.analytical_ir import Requirement, OutputContract, OutputField
    from agent.reasoning.clause_coverage import decompose_question
    from agent.reasoning.requirements import requirement_id
    if history: return None
    operation = calendar_operation_scope(schema, question)
    if not operation: return None
    policy, layout = operation
    clauses = decompose_question(question)
    if len(clauses) != 1: return None
    rid = requirement_id(question)
    names = set(layout.entity_metadata["columns"])
    outputs = {}
    for role in ("current", "previous"):
        name = role + "_" + policy.metric.column
        while name in names: name += "_"
        names.add(name); outputs[name] = role
    fields = [OutputField(name=name, requirements=[rid]) for name in [*layout.entity_keys, *outputs]]
    requirement = Requirement(id=rid, kind="comparison", text=question, evidence=question,
        source_clause_ids=[c.id for c in clauses], outputs=[f.name for f in fields])
    payload = {"version": "2.1", "mode": "exploratory", "question_clauses": [c.model_dump(mode="python") for c in clauses],
        "requirements": [requirement.model_dump(mode="python")], "definitions": [],
        "contract": OutputContract(fields=fields, grain=list(layout.entity_keys), unique_grain=True).model_dump(mode="python")}
    return _compile_calendar_operation(payload, schema, question, policy, layout, outputs)


def calendar_operation_scope(schema, question):
    """Scope metadata only when a complete computational clause is grounded.

    This never changes the execution schema or removes business definitions.
    Unknown modifiers, additional clauses and uncertain sources retain the
    broader planning context.
    """
    from agent.reasoning.deterministic_planner import source_aliases
    from agent.verification.question_constraints import _words, aggregate_definition_bindings, metric_label_matches
    from agent.reasoning.temporal_policy import period_layout
    policy = calendar_change(schema, question)
    if not policy: return None
    syntax = re.fullmatch(r"\s*(?:identify|find|show|list)\s+(?:all\s+)?(.+?)\s+(?:whose|with)\s+(.+?)\s+(?:increased|increasing|decreased|decreasing|higher|greater|lower|less)\s+(?:compared\s+(?:with|to)|versus|than)\s+(?:the\s+)?(?:previous|last)\s+(?:month|year)\s*[?.]?\s*", question, re.I)
    layout = period_layout(schema, question, policy)
    if not syntax or not layout: return None
    aliases = {_words(" ".join(alias)) for alias in source_aliases(layout.entity, layout.entity_metadata)}
    if _words(syntax[1]) not in aliases: return None
    title = re.split(r"\b(?:means|defined as|is)\b", schema["verified_definitions"][policy.metric.definition], maxsplit=1, flags=re.I)[0]
    allowed = set(_words(title)) | set({"sum": "total", "avg": "average", "min": "minimum", "max": "maximum"}[policy.metric.operator].split())
    if not set(_words(syntax[2])) <= set(allowed): return None
    candidates = [(binding, labels) for binding, labels in aggregate_definition_bindings(question, schema) if isinstance(binding, AggregateBinding)]
    if len(candidates) != 1 or not metric_label_matches(candidates[0][1], syntax[2]): return None
    return policy, layout
