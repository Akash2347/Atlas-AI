"""Lower a narrowly recognized, verified recorded-period comparison policy.

This is not a question planner. The question/model must identify an established
metric and policy; unknown definitions, relationships and extra filters remain
with normal verification/clarification. No dataset identifiers are prescribed.
"""
from copy import deepcopy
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
    Order,
    SourceReference,
)
from agent.reasoning.graph_builder import column_identity
from agent.verification.constraint_registry import AggregateBinding


@dataclass(frozen=True)
class RecordedPeriodPolicy:
    definition: str
    metric: AggregateBinding
    unit: str
    comparison: str
    adjacent: bool


@dataclass(frozen=True)
class PeriodLayout:
    entity: SourceReference
    entity_metadata: dict
    fact_metadata: dict
    date_column: str
    entity_keys: tuple[str, ...]
    fact_keys: tuple[str, ...]
    mapping: dict


def period_layout(schema, question, policy):
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.reasoning.schema_repairs import lookup_column_maps
    from agent.verification.entity_grain import requested_entity_sources
    from agent.verification.plan_verifier import type_family
    entities = requested_entity_sources(schema, question)
    if len(entities) != 1:
        return None
    entity, entity_metadata = entities[0]
    if (entity == policy.metric.source or entity.kind != policy.metric.source.kind
            or entity.kind == "sql" and entity.source_id != policy.metric.source.source_id):
        return None
    sources = {s.model_dump_json(): m for s, m in source_catalog(schema)}
    fact_metadata = sources.get(policy.metric.source.model_dump_json(), {})
    dates = [name for name, info in fact_metadata.get("columns", {}).items()
             if type_family(info.get("type") if isinstance(info, dict) else info) in {"date", "datetime"}]
    keys = verified_keys(entity_metadata)
    if len(dates) != 1 or not keys:
        return None
    key = keys[0]
    mappings = [m for m in lookup_column_maps(schema, policy.metric.source, entity,
                set(fact_metadata.get("columns", {})), include_identity=False) if set(key) <= set(m.values())]
    if len(mappings) != 1:
        return None
    inverse = {right: left for left, right in mappings[0].items()}
    return PeriodLayout(entity, entity_metadata, fact_metadata, dates[0], tuple(key), tuple(inverse[name] for name in key), mappings[0])


def recorded_period_policy(plan, schema, question, *, require_declared=False):
    from agent.verification.question_constraints import aggregate_definition_bindings, _words
    if re.search(r"\b(?:this|current|previous|last)\s+(?:month|year)\b", question, re.I) and not re.search(r"\brecorded\b", question, re.I):
        return None  # Explicit calendar scopes override a latest-recorded default.
    directions = {"declining": "lt", "declined": "lt", "decreasing": "lt", "decreased": "lt",
                  "falling": "lt", "increasing": "gt", "increased": "gt", "rising": "gt"}
    requested = {direction for word, direction in directions.items() if word in _words(question)}
    if not requested:
        return None
    candidates = [(b, labels) for b, labels in aggregate_definition_bindings(question, schema)
                  if isinstance(b, AggregateBinding)]
    if len(candidates) != 1:
        return None
    binding, labels = candidates[0]
    metric_text = (schema.get("verified_definitions") or {}).get(binding.definition, "")
    if re.search(r"\b(?:weighted|conditional|where|when|unless|except|excluding|converted)\b|\bonly\b(?!\s+non[- ]?null\b)", metric_text, re.I):
        return None  # An unimplemented qualification is not the plain aggregate.
    policies = []
    for identifier, text in (schema.get("verified_definitions") or {}).items():
        parts = re.split(r"\bmeans\b", text, maxsplit=1, flags=re.I)
        if len(parts) != 2 or not labels.intersection(_words(parts[0])):
            continue
        title, body = parts
        comparisons = {op for phrase, op in (("lower than", "lt"), ("less than", "lt"),
                        ("higher than", "gt"), ("greater than", "gt")) if phrase in body.casefold()}
        units = set(re.findall(r"\bcalendar[- ](month|year)\b", body, re.I))
        if (len(comparisons) != 1 or not comparisons <= requested or len(units) != 1
                or not re.search(r"\blatest\s+recorded\b", body, re.I)
                or not re.search(r"\bprevious\s+recorded\b", body, re.I)
                or re.search(r"\b(?:weighted|rolling|moving|cumulative|median|percent|percentage|ratio|fiscal)\b|\b\d+\b", body, re.I)):
            continue
        unit = next(iter(units)).casefold()
        reference = re.compile(r"(?<![\w-])" + re.escape(identifier) + r"(?![\w-])")
        declared = any(r.kind == "definition" and (r.text == text or reference.search(r.evidence)) for r in plan.requirements)
        declared |= any(d.id == identifier and d.origin == "metadata" and d.text == text for d in plan.definitions)
        if require_declared and not declared:
            continue
        adjacent = bool(re.search(r"\bmissing\s+" + unit + r"s?\s+do\s+not\s+establish\b", body, re.I))
        policies.append(RecordedPeriodPolicy(identifier, binding, unit, next(iter(comparisons)), adjacent))
    return policies[0] if len(policies) == 1 else None


def period_ordinal(value, unit):
    year = E(kind="date", op="date_part", unit="year", args=[deepcopy(value)])
    if unit == "year":
        return year
    return E(kind="binary", op="add", args=[
        E(kind="binary", op="mul", args=[year, literal(12)]),
        E(kind="date", op="date_part", unit="month", args=[deepcopy(value)])])


def lower_recorded_period_policy(plan, schema, question):
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.question_constraints import question_filter_hints
    from agent.verification.plan_verifier import verify_plan
    from agent.reasoning.clause_coverage import decompose_question
    policy = recorded_period_policy(plan, schema, question, require_declared=True)
    if (not policy or question_filter_hints(question, schema)
            or len(decompose_question(question)) != 1
            or selection_facts(question, schema)
            or any(r.kind not in {"definition", "output", "metric", "comparison"} for r in plan.requirements)
            or re.search(r"\b(?:where|during|between|before|after|except|excluding|since|weighted|define|means|ordered|sorted)\b", question, re.I)):
        return None
    layout = period_layout(schema, question, policy)
    if layout is None:
        return None
    entity, entity_metadata, fact_metadata = layout.entity, layout.entity_metadata, layout.fact_metadata
    key, fact_keys = list(layout.entity_keys), list(layout.fact_keys)
    allowed_sources = {entity.model_dump_json(), policy.metric.source.model_dump_json()}
    indexed = {node.id: node for node in plan.nodes}
    metric_aliases = set()
    for node in plan.nodes:
        if (node.source and node.source.model_dump_json() not in allowed_sources
                or node.limit is not None or node.duplicates != "preserve"
                or node.kind not in {"source", "join", "aggregate", "sort", "filter", "project", "output"}):
            return None
        if node.predicate and node.kind != "join":
            value = node.predicate
            if (value.op not in {"lt", "gt", "ne"} or len(value.args) != 2
                    or not all(v.kind == "column" for v in value.args)
                    or column_identity(plan, value.args[0].ref, value.args[0].name) is None
                    or column_identity(plan, value.args[0].ref, value.args[0].name) != column_identity(plan, value.args[1].ref, value.args[1].name)):
                return None
        if node.kind == "join":
            from agent.verification.plan_verifier import _join_pairs
            def equality_only(value):
                return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
                    or value.op == "and" and value.args and all(equality_only(a) for a in value.args)))
            if not equality_only(node.predicate): return None
            expected = {frozenset(((policy.metric.source.model_dump_json(), fk), (entity.model_dump_json(), pk)))
                        for fk, pk in zip(fact_keys, key)}
            actual = set()
            for left, right in _join_pairs(node.predicate):
                pair = []
                for operand in (left, right):
                    origin = column_identity(plan, operand.ref, operand.name)
                    source = indexed.get(origin[0]) if origin else None
                    if not source or not source.source: return None
                    pair.append((source.source.model_dump_json(), origin[1]))
                actual.add(frozenset(pair))
            if actual != expected: return None
        for named in node.expressions:
            value = named.expression
            if value.kind == "aggregate" and value.op == policy.metric.operator and len(value.args) == 1:
                operand = value.args[0]
                origin = column_identity(plan, operand.ref, operand.name) if operand.kind == "column" else None
                source = indexed.get(origin[0]) if origin else None
                if source and source.source == policy.metric.source and origin[1] == policy.metric.column:
                    metric_aliases.add(named.name)
    if len(metric_aliases) != 1:
        return None
    used = set(fact_metadata.get("columns", {})) | set(entity_metadata.get("columns", {})) | {f.name for f in plan.contract.fields}
    def fresh(base):
        while base in used: base += "_"
        used.add(base)
        return base
    period, metric, prior_metric, prior_period, position = [fresh(name) for name in (
        "analysis_period", "analysis_value", "comparison_value", "comparison_period", "period_position")]
    all_ids = [r.id for r in plan.requirements]
    def named(name, expression): return N(name=name, expression=expression, requirements=all_ids)
    fact = Node(id="temporal_fact", kind="source", source=policy.metric.source)
    dated = Node(id="temporal_dated", kind="filter", inputs=[fact.id], requirements=all_ids,
                 predicate=E(kind="unary", op="is_not_null", args=[col(fact.id, layout.date_column)]))
    groups = fact_keys + [period]
    aggregate = Node(id="temporal_aggregate", kind="aggregate", inputs=[dated.id], group_by=groups, grain=groups,
        requirements=all_ids, definitions=[policy.metric.definition], expressions=[
            *[named(name, col(dated.id, name)) for name in fact_keys],
            named(period, E(kind="date", op="date_trunc", unit=policy.unit, args=[col(dated.id, layout.date_column)])),
            named(metric, E(kind="aggregate", op=policy.metric.operator, distinct=policy.metric.distinct,
                           args=[col(dated.id, policy.metric.column)]))])
    partitions = [col(aggregate.id, name) for name in fact_keys]
    ordered = [Order(expression=col(aggregate.id, period))]
    window = Node(id="temporal_windows", kind="derive", inputs=[aggregate.id], requirements=all_ids, definitions=[policy.definition],
        expressions=[*[named(name, col(aggregate.id, name)) for name in groups + [metric]],
            named(prior_metric, E(kind="window", op="lag", args=[col(aggregate.id, metric)], partition_by=partitions, order_by=ordered)),
            named(prior_period, E(kind="window", op="lag", args=[col(aggregate.id, period)], partition_by=partitions, order_by=ordered)),
            named(position, E(kind="window", op="row_number", partition_by=partitions,
                               order_by=[Order(expression=col(aggregate.id, period), descending=True)]))])
    predicates = [E(kind="binary", op="eq", args=[col(window.id, position), literal(1)]),
                  E(kind="binary", op=policy.comparison, args=[col(window.id, metric), col(window.id, prior_metric)])]
    if policy.adjacent:
        predicates.append(E(kind="binary", op="eq", args=[period_ordinal(col(window.id, period), policy.unit),
            E(kind="binary", op="add", args=[period_ordinal(col(window.id, prior_period), policy.unit), literal(1)])]))
    predicate = predicates[0]
    for term in predicates[1:]: predicate = E(kind="binary", op="and", args=[predicate, term])
    selected = Node(id="temporal_selected", kind="filter", inputs=[window.id], requirements=all_ids,
                    definitions=[policy.definition], predicate=predicate)
    owner = Node(id="temporal_entity", kind="source", source=entity)
    join_predicate = None
    for fk, pk in zip(fact_keys, key):
        equality = E(kind="binary", op="eq", args=[col(selected.id, fk), col(owner.id, pk)])
        join_predicate = equality if join_predicate is None else E(kind="binary", op="and", args=[join_predicate, equality])
    outputs = []
    for field in plan.contract.fields:
        if field.name in metric_aliases and (field.name in entity_metadata.get("columns", {}) or field.name in layout.mapping):
            return None  # The supplied output binding is ambiguous.
        if field.name in entity_metadata.get("columns", {}):
            expression = col(owner.id, field.name)
        elif field.name in layout.mapping:
            expression = col(owner.id, layout.mapping[field.name])
        elif field.name in metric_aliases:
            from agent.reasoning.deterministic_planner import words
            if set(words(field.name)) & {"previous", "prior", "last"}:
                return None  # No supplied LAG expression binds this output role.
            expression = col(selected.id, metric)
        else:
            return None
        outputs.append(named(field.name, expression))
    output = Node(id="temporal_output", kind="join", inputs=[selected.id, owner.id], requirements=all_ids,
                  predicate=join_predicate, expressions=outputs)
    payload = plan.model_dump(mode="python")
    payload.update(nodes=[n.model_dump(mode="python") for n in (fact, dated, aggregate, window, selected, owner, output)], output=output.id)
    for identifier in (policy.metric.definition, policy.definition):
        if not any(d["id"] == identifier for d in payload["definitions"]):
            payload["definitions"].append(Definition(id=identifier, origin="metadata", text=schema["verified_definitions"][identifier], evidence="Verified workspace metadata").model_dump(mode="python"))
    result = AnalyticalPlan.model_validate(payload)
    report, context = verify_plan(result, schema, question)
    for field in result.contract.fields:
        if field.dtype == "unknown" and field.name in context.shapes[result.output].fields:
            field.dtype = context.shapes[result.output].fields[field.name].dtype
    return result if verify_plan(result, schema, question)[0].verified else None
