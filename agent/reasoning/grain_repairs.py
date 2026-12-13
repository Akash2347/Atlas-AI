"""Narrow relational repairs using inspected entity keys and metric operands."""
from copy import deepcopy
from functools import lru_cache
import re

from agent.reasoning.analytical_ir import col, Expression, NamedExpression, Node
from agent.reasoning.deterministic_planner import verified_keys
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.reasoning.schema_repairs import lookup_column_maps
from agent.verification.entity_grain import (
    requested_entity_sources,
    requires_entity_domain,
)
from agent.verification.plan_verifier import _join_pairs, verify_plan


def restore_calendar_group_expression(plan, ctx, question):
    """Complete a declared calendar output from one physical date binding."""
    from agent.verification.question_constraints import requested_calendar_grain
    unit = requested_calendar_grain(question)
    if (not unit or unit == "week"
            or any(re.search(r"\b(?:fiscal|financial)\b", text, re.I)
                   for text in (ctx.schema.get("verified_definitions") or {}).values())):
        return set()
    indexed, changed = {n.id: n for n in plan.nodes}, set()
    contract = {field.name for field in plan.contract.fields}
    for node in plan.nodes:
        if node.kind != "aggregate" or len(node.inputs) != 1:
            continue
        names = {named.name for named in node.expressions}
        missing = set(node.group_by) - names
        if len(missing) != 1 or not missing <= contract:
            continue
        if any(named.name in node.group_by and named.expression.kind == "date" and named.expression.op == "date_trunc"
               and named.expression.unit == unit for named in node.expressions):
            continue  # An unknown additional dimension is not another date.
        if any(indexed[n].kind == "aggregate" for n in ancestors(plan, node.inputs[0])):
            continue  # Never regrain a global/second-stage comparison.
        incoming = ctx.shapes.get(node.inputs[0])
        if incoming is None or missing & incoming.fields.keys():
            continue  # Known physical groups use the existing calendar repair.
        dates = {}
        for name, info in sorted(incoming.fields.items()):
            origin = column_identity(plan, node.inputs[0], name)
            if info.dtype in {"date", "datetime"} and origin and indexed[origin[0]].kind == "source":
                dates.setdefault(origin, name)
        if len(dates) != 1:
            continue
        alias, date_column = next(iter(missing)), next(iter(dates.values()))
        node.expressions.append(NamedExpression(name=alias, expression=Expression(kind="date", op="date_trunc", unit=unit,
            args=[col(node.inputs[0], date_column)]), requirements=list(node.requirements)))
        node.grain = list(node.group_by)
        changed.add(node.id)
    return changed


def materialize_bound_threshold_metric(plan, schema, ctx, report, question):
    """Implement one already verified metric behind a missing-field threshold.

    A declared formula, explicit requested entity, complete unique relationship,
    and the model's existing comparison are all required. No filter is dropped.
    """
    from agent.reasoning.analytical_ir import Definition
    from agent.reasoning.requirements import source_catalog
    bindings = {d.aggregate_binding.model_dump_json(): d.aggregate_binding for d in report.failures if d.aggregate_binding}
    entities = requested_entity_sources(schema, question)
    if len(bindings) != 1 or len(entities) != 1 or any(r.kind == "time" for r in plan.requirements):
        return set()
    if any(e.kind in {"aggregate", "window"} for n in plan.nodes for named in n.expressions for e in named.expression.walk()):
        return set()
    binding, (entity, metadata) = next(iter(bindings.values())), entities[0]
    definition = (schema.get("verified_definitions") or {}).get(binding.definition)
    qualifiers = r"\b(?:where|only|when|if|between|during|last|current|previous|recent|window|excluding|except|weighted|fiscal|converted|coalesce|ifnull|zero|today|time|daily|weekly|monthly|yearly|days?|weeks?|months?|years?|quarters?)\b"
    if (not definition or re.search(qualifiers, definition, re.I) or re.search(qualifiers, question, re.I)
            or binding.operator not in {"avg", "sum", "min", "max"}
            or binding.source == entity or binding.source.kind != entity.kind
            or entity.kind == "sql" and binding.source.source_id != entity.source_id):
        return set()
    catalog = {s.model_dump_json(): m for s, m in source_catalog(schema)}
    fact_columns = catalog.get(binding.source.model_dump_json(), {}).get("columns", {})
    if binding.column not in fact_columns:
        return set()
    indexed, candidates = {n.id: n for n in plan.nodes}, []
    for node in plan.nodes:
        predicate = node.predicate
        if (node.kind != "filter" or len(node.inputs) != 1 or not predicate
                or predicate.op not in {"gt", "ge", "lt", "le", "eq"} or len(predicate.args) != 2):
            continue
        columns = [e for e in predicate.args if e.kind == "column"]
        literals = [e for e in predicate.args if e.kind == "literal" and type(e.value) in {int, float}]
        before = node.inputs[0]
        shape = ctx.shapes.get(before)
        if (len(columns) != 1 or len(literals) != 1 or columns[0].ref != before or columns[0].name != binding.column
                or shape is None or binding.column in shape.fields):
            continue
        lineage = ancestors(plan, before)
        if (any(indexed[n].kind not in {"source", "filter", "project", "output"} or indexed[n].limit
                or indexed[n].duplicates != "preserve" for n in lineage)
                or any(indexed[n].source != entity for n in lineage if indexed[n].kind == "source")):
            continue
        keys = {}
        for name in shape.fields:
            origin = column_identity(plan, before, name)
            if origin and indexed[origin[0]].source == entity:
                keys.setdefault(origin[1], []).append(name)
        options = []
        for mapping in lookup_column_maps(schema, binding.source, entity, set(fact_columns), include_identity=False):
            for key in verified_keys(metadata):
                if (set(mapping.values()) == set(key) and len(mapping) == len(key)
                        and all(len(keys.get(column, [])) == 1 for column in key)):
                    options.append(tuple(sorted((fact, keys[target][0]) for fact, target in mapping.items())))
        if len(set(options)) == 1:
            candidates.append((node, before, options[0]))
    if len(candidates) != 1:
        return set()
    threshold, before, keys = candidates[0]
    if binding.column in {k for k, _ in keys}:
        return set()
    def identifier(stem):
        while stem in indexed:
            stem += "_"
        indexed[stem] = None
        return stem
    raw = next((n for n in plan.nodes if n.kind == "source" and n.source == binding.source), None)
    if raw is None:
        raw = Node(id=identifier("defined_metric_source"), kind="source", source=binding.source)
        plan.nodes.append(raw)
    aggregate = Node(id=identifier("defined_metric_aggregate"), kind="aggregate", inputs=[raw.id],
        group_by=[k for k, _ in keys], grain=[k for k, _ in keys], nulls="ignore", requirements=list(threshold.requirements),
        definitions=[binding.definition], expressions=[NamedExpression(name=k, expression=col(raw.id, k)) for k, _ in keys] + [
            NamedExpression(name=binding.column, expression=Expression(kind="aggregate", op=binding.operator,
                distinct=binding.distinct, args=[col(raw.id, binding.column)]), requirements=list(threshold.requirements))])
    pairs = [Expression(kind="binary", op="eq", args=[col(before, target), col(aggregate.id, fact)]) for fact, target in keys]
    predicate = pairs[0] if len(pairs) == 1 else Expression(kind="binary", op="and", args=pairs)
    join = Node(id=identifier("defined_metric_lookup"), kind="join", inputs=[before, aggregate.id], join_type="left",
        predicate=predicate, requirements=list(threshold.requirements),
        expressions=[NamedExpression(name=name, expression=col(before, name)) for name in ctx.shapes[before].fields] + [
            NamedExpression(name=binding.column, expression=col(aggregate.id, binding.column), requirements=list(threshold.requirements))])
    if not any(d.id == binding.definition for d in plan.definitions):
        plan.definitions.append(Definition(id=binding.definition, text=definition, evidence="verified metadata", origin="metadata"))
    plan.nodes.extend([aggregate, join])
    threshold.inputs = [join.id]
    for value in threshold.predicate.walk():
        if value.kind == "column" and value.ref == before:
            value.ref = join.id
    changed = {raw.id, aggregate.id, join.id, threshold.id}
    wanted = {field.name for field in plan.contract.fields}
    explicitly_requested = {name for requirement in plan.requirements for name in requirement.outputs}
    if (plan.output == threshold.id and wanted == set(ctx.shapes[before].fields)
            and binding.column not in explicitly_requested):
        # The original filter exposed precisely its input entity fields. The
        # newly introduced threshold calculation stays internal to that same
        # output contract; no requested column or operation is discarded.
        output = Node(id=identifier("defined_metric_output"), kind="project", inputs=[threshold.id],
            requirements=list(threshold.requirements), expressions=[NamedExpression(name=field.name,
                expression=col(threshold.id, field.name), requirements=list(field.requirements)) for field in plan.contract.fields])
        plan.nodes.append(output)
        plan.output = output.id
        changed.add(output.id)
    return changed


def restore_declared_entity_join_grain(plan, schema, question):
    """Expose an entity key already requested by a supplied aggregate lookup.

    Only a first-stage raw metric and a complete inspected FK qualify. Never
    change a global benchmark, introduce a relationship, or guess a new key.
    """
    from agent.reasoning.requirements import source_catalog
    if re.search(r"\b(?:overall|global|grand|entire|than|compared|versus|vs)\b", question, re.I):
        return set()
    targets = requested_entity_sources(schema, question)
    if len(targets) != 1:
        return set()
    target, metadata = targets[0]
    if target.kind != "sql":
        return set()
    indexed, changes = {n.id: n for n in plan.nodes}, []
    relationships = schema["sql"]["databases"][target.source_id].get("relationships", [])
    catalog = dict((s.model_dump_json(), m) for s, m in source_catalog(schema))
    for join in (n for n in plan.nodes if n.kind == "join"):
        pairs = _join_pairs(join.predicate)
        def equality_only(value):
            return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
                or value.op == "and" and all(equality_only(a) for a in value.args)))
        if not equality_only(join.predicate):
            continue
        for dependency in join.inputs:
            aggregate, tail = indexed[dependency], []
            while (aggregate.kind in {"filter", "sort", "output", "project"} and len(aggregate.inputs) == 1
                   and not aggregate.expressions and aggregate.limit is None and aggregate.duplicates == "preserve"):
                tail.append(aggregate.id)
                aggregate = indexed[aggregate.inputs[0]]
            if aggregate.kind != "aggregate" or len(aggregate.inputs) != 1 or aggregate.duplicates != "preserve" or aggregate.limit:
                continue
            raw = indexed[aggregate.inputs[0]]
            if raw.kind != "source" or not raw.source or raw.source.kind != "sql" or raw.source.source_id != target.source_id:
                continue
            metrics = [n.expression for n in aggregate.expressions if n.expression.kind == "aggregate"]
            if not metrics or any(e.kind != "column" or e.ref != raw.id for m in metrics for e in m.args):
                continue
            bound = {a.name: b.name for pair in pairs for a, b in (pair, tuple(reversed(pair))) if a.ref == dependency}
            if len(bound) != len(pairs):
                continue
            matches = []
            for relationship in relationships:
                keys, destination = relationship.get("from_columns", []), relationship.get("to_columns", [])
                if (relationship.get("from_table") != raw.source.table or relationship.get("to_table") != target.table
                        or not keys or len(keys) != len(destination) or set(bound) != set(keys)
                        or not any(set(key) == set(destination) for key in verified_keys(metadata))
                        or any(bound[k] != d for k, d in zip(keys, destination))):
                    continue
                if set(keys) <= catalog[raw.source.model_dump_json()].get("columns", {}).keys():
                    matches.append(tuple(keys))
            if len(set(matches)) != 1:
                continue
            keys = list(matches[0])
            if aggregate.group_by and set(aggregate.group_by) != set(keys):
                continue
            names = {n.name: n.expression for n in aggregate.expressions}
            if any(k in names and names[k] != col(raw.id, k) for k in keys):
                continue
            if set(keys) <= names.keys() and aggregate.group_by:
                continue
            changes.append((aggregate, raw, keys, tail))
    # Multiple eligible aggregate lookups may establish different grains.
    if len(changes) != 1:
        return set()
    aggregate, raw, keys, tail = changes[0]
    for key in keys:
        if not any(n.name == key for n in aggregate.expressions):
            aggregate.expressions.append(NamedExpression(name=key, expression=col(raw.id, key), requirements=list(aggregate.requirements)))
    aggregate.group_by, aggregate.grain = list(keys), list(keys)
    return {aggregate.id, *tail}


def restore_source_entity_group(plan, ctx, question):
    """Bind an explicitly supplied entity-node group to its inspected row key.

    Only a first-stage ranked metric over an existing entity lookup qualifies.
    Supplied labels remain functionally dependent on the complete entity key;
    no relationship, measure, filter, or ranking policy is introduced here.
    """
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.entity_grain import ranking_entities
    from agent.reasoning.schema_repairs import forward_ancestor_columns
    targets = list(ranking_entities(ctx.schema, selection_facts(question, ctx.schema)))
    if len(targets) != 1:
        return set(), set()
    _, target, metadata = targets[0]
    indexed = {n.id: n for n in plan.nodes}
    owners = [n for n in plan.nodes if n.kind == "source" and n.source == target]
    keys = verified_keys(metadata)
    if len(owners) != 1 or not keys:
        return set(), set()
    owner = owners[0]
    for node in plan.nodes:
        if (node.kind != "aggregate" or len(node.inputs) != 1
                or owner.id not in node.group_by or not set(node.group_by) <= {owner.id, node.inputs[0]}
                or node.grain and set(node.grain) != set(node.group_by)
                or any(e.name in node.group_by or e.expression.kind != "aggregate"
                       or e.expression.op not in {"sum", "avg", "min", "max"} for e in node.expressions)):
            continue
        raw = ancestors(plan, node.inputs[0])
        def equality_only(value):
            return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
                or value.op == "and" and value.args and all(equality_only(a) for a in value.args)))
        if (owner.id not in raw or len([n for n in raw if indexed[n].kind == "source"]) > 2
                or any(indexed[n].kind not in {"source", "join", "project", "output"}
                       or indexed[n].limit is not None or indexed[n].duplicates != "preserve"
                       or indexed[n].kind == "join" and not equality_only(indexed[n].predicate)
                       or indexed[n].predicate is not None and indexed[n].kind != "join" for n in raw)):
            continue
        incoming = ctx.shapes[node.inputs[0]]
        arguments = [a for named in node.expressions for a in named.expression.args]
        if (not arguments or any(a.kind != "column" or a.ref != node.inputs[0]
                or a.name not in incoming.fields or incoming.fields[a.name].dtype == "unknown"
                or incoming.fields[a.name].multiplied for a in arguments)):
            continue
        key = keys[0]  # verified_keys prioritizes the complete primary key.
        labels = {e.name for consumer in plan.nodes if node.id in ancestors(plan, consumer.id)
                  for named in consumer.expressions for e in named.expression.walk()
                  if e.kind == "column" and e.ref == owner.id}
        raw_sources = [n for n in raw if indexed[n].kind == "source"]
        labels.update(f.name for f in plan.contract.fields if f.name in ctx.shapes[owner.id].fields
                      and sum(f.name in ctx.shapes[n].fields for n in raw_sources) == 1)
        fields = set(key) | labels
        if (not fields <= ctx.shapes[owner.id].fields.keys()
                or fields & {e.name for e in node.expressions}):
            continue
        bindings = {}
        for name, info in incoming.fields.items():
            origin = column_identity(plan, node.inputs[0], name)
            source = indexed.get(origin[0]) if origin else None
            if not source or source.kind != "source" or info.nullable:
                continue
            for mapping in lookup_column_maps(ctx.schema, source.source, target,
                    set(ctx.shapes[source.id].fields), include_identity=source.id == owner.id):
                destination = mapping.get(origin[1], origin[1] if source.id == owner.id else None)
                if destination in key:
                    bindings.setdefault(destination, set()).add(name)
        if any(len(bindings.get(name, ())) != 1 for name in key):
            continue
        probe = deepcopy(plan)
        aggregate = next(n for n in probe.nodes if n.id == node.id)
        aggregate.group_by = aggregate.grain = sorted(fields)
        aggregate.expressions[:0] = [NamedExpression(name=name,
            expression=col(node.inputs[0], next(iter(bindings[name]))) if name in key else col(owner.id, name),
            requirements=list(node.requirements)) for name in sorted(fields)]
        # Downstream explicit owner labels now denote the projected group fields.
        for consumer in probe.nodes:
            if consumer.id == aggregate.id or aggregate.id not in ancestors(probe, consumer.id):
                continue
            for named in consumer.expressions:
                for value in named.expression.walk():
                    if value.kind == "column" and value.ref == owner.id and value.name in fields:
                        value.ref = aggregate.id
        changed = forward_ancestor_columns(probe, ctx.schema, question) | {node.id}
        report, proof = verify_plan(probe, ctx.schema, question)
        protected = {"schema_reference", "type_compatibility", "join_relationship", "join_cardinality", "grain_consistency"}
        if any(d.constraint in protected and d.node in raw | {node.id} for d in report.failures):
            continue
        if not any(k <= fields for k in proof.shapes[node.id].keys):
            continue
        plan.nodes = probe.nodes
        return changed, {(node.id, name) for name in key}
    return set(), set()


def restore_ranked_entity_grain(plan, ctx, question):
    """Complete a missing first-stage grouping for one explicit entity ranking.

    Preserve the proposed metric and selection. Only one raw, unmultiplied
    aggregate with a lossless unary ranking tail is eligible; global benchmarks,
    filters, additional grains and ambiguous key bindings are excluded.
    """
    from agent.reasoning.question_operations import selection_facts, final_order
    from agent.verification.entity_grain import ranking_entities
    if re.search(r"\b(?:overall|global|grand|entire|above|below|than|compared|versus|vs)\b", question, re.I):
        return set(), set()
    ordering = final_order(plan)
    targets = list(ranking_entities(ctx.schema, selection_facts(question, ctx.schema)))
    if len(targets) != 1 or not ordering or ordering[0].expression.kind != "column":
        return set(), set()
    fact, target, metadata = targets[0]
    if fact.per_group or ordering[0].descending != fact.descending:
        return set(), set()
    identity = column_identity(plan, ordering[0].expression.ref, ordering[0].expression.name)
    indexed = {node.id: node for node in plan.nodes}
    aggregate = indexed.get(identity[0]) if identity else None
    if not aggregate or aggregate.kind != "aggregate" or aggregate.group_by or len(aggregate.inputs) != 1:
        return set(), set()
    if (len(aggregate.expressions) != 1 or aggregate.expressions[0].expression.kind != "aggregate"
            or aggregate.expressions[0].expression.op not in {"sum", "avg", "min", "max", "count", "count_distinct"}):
        return set(), set()
    raw = ancestors(plan, aggregate.inputs[0])
    if any(indexed[node].kind not in {"source", "join", "project"} or indexed[node].limit is not None
           or indexed[node].duplicates != "preserve" or indexed[node].predicate is not None and indexed[node].kind != "join" for node in raw):
        return set(), set()
    tail = ancestors(plan, plan.output) - raw - {aggregate.id}
    if any(indexed[node].kind not in {"project", "output", "sort", "limit"} or len(indexed[node].inputs) != 1
           or indexed[node].predicate is not None or indexed[node].duplicates != "preserve" for node in tail):
        return set(), set()
    incoming = ctx.shapes[aggregate.inputs[0]]
    value = aggregate.expressions[0].expression
    if any(argument.kind != "column" or argument.ref != aggregate.inputs[0]
           or argument.name not in incoming.fields or incoming.fields[argument.name].multiplied for argument in value.args):
        return set(), set()
    owners = [indexed[node] for node in raw if indexed[node].source == target]
    if len(owners) != 1:
        return set(), set()
    physical = {}
    for name, info in incoming.fields.items():
        origin = column_identity(plan, aggregate.inputs[0], name)
        source = indexed.get(origin[0]) if origin else None
        if source and source.kind == "source" and not info.nullable:
            physical[name] = (source.source, origin[1])
    bindings = None
    for key in verified_keys(metadata):
        options = {column: set() for column in key}
        for name, (source, column) in physical.items():
            available = {field for owner, field in physical.values() if owner == source}
            for mapping in lookup_column_maps(ctx.schema, source, target, available, include_identity=source == target):
                if source != target and column not in mapping:
                    continue
                destination = mapping.get(column, column)
                if destination in options:
                    options[destination].add(name)
        if all(len(options[column]) == 1 for column in key):
            bindings = [next(iter(options[column])) for column in key]
            break
    if not bindings:
        return set(), set()
    used = {named.name for node in plan.nodes for named in node.expressions}
    aliases = []
    for index, binding in enumerate(bindings):
        alias = f"entity_key_{index}"
        while alias in used:
            alias += "_"
        used.add(alias)
        aliases.append(alias)
        aggregate.expressions.append(NamedExpression(name=alias, expression=col(aggregate.inputs[0], binding),
                                                     requirements=list(aggregate.requirements)))
    aggregate.group_by = list(aliases)
    aggregate.grain = list(aliases)
    changed, carriers = {aggregate.id}, {aggregate.id}
    for node in plan.topological():
        if node.id not in tail or node.inputs[0] not in carriers:
            continue
        if node.expressions:
            node.expressions.extend(NamedExpression(name=alias, expression=col(node.inputs[0], alias),
                                                   requirements=list(node.requirements)) for alias in aliases)
        carriers.add(node.id)
        changed.add(node.id)
    return changed, {(aggregate.id, alias) for alias in aliases}


def restore_lookup_ranking(plan, ctx, question):
    """Restore order after total unique-key lookups of an already ranked set."""
    from agent.reasoning.analytical_ir import Order
    from agent.reasoning.question_operations import selection_facts, aggregate_output_names, final_order
    facts = [fact for fact in selection_facts(question, ctx.schema) if fact.ranking and not fact.per_group]
    limited = [node for node in plan.nodes if node.limit is not None]
    if (len(facts) != 1 or len(limited) != 1 or final_order(plan)
            or len(aggregate_output_names(plan)) != 1):
        return set()
    selected, fact = limited[0], facts[0]
    if selected.limit != fact.count or not selected.order_by or selected.order_by[0].descending != fact.descending:
        return set()
    if plan.contract.max_rows not in {None, fact.count}:
        return set()
    indexed = {node.id: node for node in plan.nodes}

    def physical(value):
        identity = column_identity(plan, value.ref, value.name)
        source = indexed.get(identity[0]) if identity else None
        return (source.source, identity[1]) if source and source.kind == "source" else None

    def equalities(value):
        return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
            or value.op == "and" and all(equalities(a) for a in value.args)))

    @lru_cache(None)
    def preserves(identifier):
        if identifier == selected.id:
            return True
        node = indexed[identifier]
        if node.duplicates != "preserve" or node.limit is not None:
            return False
        if node.kind != "join":
            return node.kind in {"project", "output", "sort"} and node.predicate is None and len(node.inputs) == 1 and preserves(node.inputs[0])
        if not equalities(node.predicate):
            return False
        pairs = _join_pairs(node.predicate)
        for side, other, outer in ((node.inputs[0], node.inputs[1], "left"), (node.inputs[1], node.inputs[0], "right")):
            lookup = indexed[other]
            if lookup.kind != "source" or node.join_type not in {"inner", outer} or not preserves(side):
                continue
            aligned = [(a, b) if a.ref == side else (b, a) for a, b in pairs]
            if not all(a.ref == side and b.ref == other for a, b in aligned):
                continue
            if not any(key <= {b.name for _, b in aligned} for key in ctx.shapes[other].keys):
                continue
            if node.join_type == outer:
                return True
            # An INNER lookup is total only for the same unfiltered entity key,
            # already known non-NULL on the selected side.
            if all(physical(a) is not None and physical(a) == physical(b)
                   and a.name in ctx.shapes[side].fields and not ctx.shapes[side].fields[a.name].nullable for a, b in aligned):
                return True
        return False

    if not preserves(plan.output):
        return set()
    ordering = []
    for term in selected.order_by:
        value = term.expression
        if value.kind != "column":
            return set()
        identity = column_identity(plan, value.ref, value.name)
        matches = [name for name in ctx.shapes[plan.output].fields if column_identity(plan, plan.output, name) == identity]
        if len(matches) != 1:
            return set()
        ordering.append(Order(expression=col(plan.output, matches[0]), descending=term.descending, nulls=term.nulls))
    identifier = "lookup_rank_order"
    while identifier in indexed:
        identifier += "_"
    plan.nodes.append(Node(id=identifier, kind="sort", inputs=[plan.output], order_by=ordering,
                           requirements=[requirement.id for requirement in plan.requirements]))
    plan.output = identifier
    plan.contract.max_rows = fact.count
    return {identifier}


def factor_entity_metrics(plan, schema, question):
    """Factor an unfiltered, per-entity report into independent aggregates.

    Only existing SUM/AVG/MIN/MAX expressions and contract fields are used.
    Every fact must have exactly one complete inspected relationship to the
    requested entity. Filters, windows, counts, DISTINCT, other grains and
    additional computations retain the normal candidate-repair path.
    """
    targets = requested_entity_sources(schema, question)
    if len(targets) != 1:
        return None
    target, metadata = targets[0]
    reachable = ancestors(plan, plan.output)
    if any(n.id not in reachable and not (n.kind == "source" and n.source == target) for n in plan.nodes):
        return None
    if any(n.kind not in {"source", "join", "aggregate", "project", "output"}
           or n.limit is not None or n.order_by or n.duplicates != "preserve"
           or n.nulls == "zero" or n.missing != "preserve"
           or n.kind != "aggregate" and n.nulls != "preserve"
           or n.kind == "join" and n.join_type not in {"inner", "left"}
           or n.predicate is not None and n.kind != "join" for n in plan.nodes):
        return None
    indexed = {n.id: n for n in plan.nodes}
    sources = {n.id: n for n in plan.nodes if n.kind == "source"}
    owners = [n for n in sources.values() if n.source == target]
    requirements = {r.id for r in plan.requirements}
    definitions = {d.id for d in plan.definitions}
    if (len(owners) > 1 or any(n.expressions for n in sources.values())
            or any(set(n.definitions) - definitions or set(n.requirements) - requirements
                   or any(set(e.requirements) - requirements for e in n.expressions) for n in plan.nodes)):
        return None
    _, ctx = verify_plan(plan, schema, question)
    if not requires_entity_domain(ctx):
        return None  # A join may intentionally restrict the report to matching entities.
    if owners:
        owner = owners[0]
    else:
        owner_id = "entity_roster"
        while owner_id in indexed:
            owner_id += "_"
        owner = Node(id=owner_id, kind="source", source=target, requirements=sorted(requirements))
        sources[owner.id] = owner

    def equalities(value):
        return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
            or value.op == "and" and all(equalities(a) for a in value.args)))

    if any(not equalities(n.predicate) for n in plan.nodes if n.kind == "join"):
        return None  # Do not discard additional ON conditions or unproved joins.

    def physical(identifier, name):
        identity = column_identity(plan, identifier, name)
        origin = sources.get(identity[0]) if identity else None
        return (origin, identity[1]) if origin else None

    metrics, dimensions = {}, []
    for node in plan.nodes:
        for named in node.expressions:
            value = named.expression
            if value.kind == "column":
                if node.kind == "aggregate":
                    binding = physical(value.ref, value.name)
                    if not binding:
                        return None
                    if named.name in node.group_by:
                        dimensions.append(binding)
                    elif binding[0].source != target:
                        return None  # An ungrouped fact attribute is not an entity label.
                continue
            if (node.kind != "aggregate" or not node.group_by or value.kind != "aggregate"
                    or value.op not in {"sum", "avg", "min", "max"} or len(value.args) != 1
                    or value.args[0].kind != "column"):
                return None
            operand = value.args[0]
            binding = physical(operand.ref, operand.name)
            if not binding or binding[0].source == target:
                return None
            metrics[(node.id, named.name)] = (node, named, binding)
    facts = {binding[0].id for _, _, binding in metrics.values()}
    if len(facts) < 2 or set(sources) != facts | {owner.id}:
        return None
    # Choose a common certified entity key only when every fact has one binding.
    options = []
    for key in verified_keys(metadata):
        mappings = {}
        for identifier in sorted(facts):
            source = sources[identifier]
            columns = set(ctx.shapes[identifier].fields)
            candidates = [mapping for mapping in lookup_column_maps(schema, source.source, target, columns, include_identity=False)
                          if set(key) <= set(mapping.values())]
            if len(candidates) != 1:
                break
            reverse = {destination: origin for origin, destination in candidates[0].items()}
            if len(reverse) != len(candidates[0]):
                break
            mappings[identifier] = reverse
        else:
            options.append((list(key), mappings))
    if len(options) != 1:
        return None
    key, mappings = options[0]
    for source, name in dimensions:
        if source.source != target and (source.id not in mappings or name not in mappings[source.id].values()):
            return None

    def entity_column(binding):
        if not binding:
            return None
        source, column = binding
        if source.source == target:
            return column
        matches = [destination for destination, origin in mappings.get(source.id, {}).items() if origin == column]
        return matches[0] if len(matches) == 1 else None

    for join in (n for n in plan.nodes if n.kind == "join"):
        pairs = _join_pairs(join.predicate)
        # A shared inspected parent can justify regrouping two keyed facts,
        # but is not a direct fact-to-fact FK. Lower it to explicit parent
        # LEFT joins below and run the unchanged relationship verifier again.
        covered = []
        for left, right in pairs:
            a, b = entity_column(physical(left.ref, left.name)), entity_column(physical(right.ref, right.name))
            if a is None or a != b:
                return None
            covered.append(a)
        if len(covered) != len(key) or set(covered) != set(key):
            return None

    field_bindings, used = {}, set()
    for field in plan.contract.fields:
        identity = column_identity(plan, plan.output, field.name)
        if identity in metrics:
            field_bindings[field.name] = identity
            used.add(identity)
        else:
            column = entity_column(physical(plan.output, field.name))
            if column is None:
                return None
            field_bindings[field.name] = column
    if used != set(metrics):
        return None  # Do not discard an additional proposed analytical calculation.

    repaired = deepcopy(plan)
    nodes = [deepcopy(source) for source in sources.values()]
    identifiers = set(indexed)
    serial = 0

    def identifier(prefix):
        nonlocal serial
        while (value := f"{prefix}_{serial}") in identifiers:
            serial += 1
        identifiers.add(value)
        return value

    names = set(metadata["columns"]) | {f.name for f in plan.contract.fields}
    metric_names = {}
    for index, identity in enumerate(metrics):
        name = f"atlas_metric_{index}"
        while name in names:
            name += "_"
        names.add(name)
        metric_names[identity] = name
    annotations = [requirement.id for requirement in plan.requirements]
    current, available = owner.id, list(metadata["columns"])
    for fact in sorted(facts):
        grouped = identifier("entity_metric")
        key_names = [f"atlas_key_{index}" for index in range(len(key))]
        while set(key_names) & set(metric_names.values()):
            key_names = [name + "_" for name in key_names]
        expressions = [NamedExpression(name=alias, expression=col(fact, mappings[fact][column]))
                       for alias, column in zip(key_names, key)]
        selected = [identity for identity, (_, _, binding) in metrics.items() if binding[0].id == fact]
        for identity in selected:
            _, named, (_, column) = metrics[identity]
            value = deepcopy(named.expression)
            value.args = [col(fact, column)]
            expressions.append(NamedExpression(name=metric_names[identity], expression=value, requirements=list(named.requirements)))
        nodes.append(Node(id=grouped, kind="aggregate", inputs=[fact], expressions=expressions,
                          group_by=key_names, grain=key_names, requirements=annotations,
                          definitions=sorted({definition for identity in selected for definition in metrics[identity][0].definitions})))
        predicate = None
        for column, alias in zip(key, key_names):
            equality = Expression(kind="binary", op="eq", args=[col(current, column), col(grouped, alias)])
            predicate = equality if predicate is None else Expression(kind="binary", op="and", args=[predicate, equality])
        joined = identifier("entity_metrics")
        projections = [NamedExpression(name=name, expression=col(current, name)) for name in available]
        projections += [NamedExpression(name=metric_names[identity], expression=col(grouped, metric_names[identity])) for identity in selected]
        nodes.append(Node(id=joined, kind="join", join_type="left", inputs=[current, grouped],
                          predicate=predicate, expressions=projections, requirements=annotations))
        current = joined
        available += [metric_names[identity] for identity in selected]
    nodes.append(Node(id=plan.output, kind="project", inputs=[current], requirements=annotations,
        expressions=[NamedExpression(name=field.name, expression=col(current, metric_names[binding] if isinstance(binding, tuple) else binding),
                                     requirements=list(field.requirements))
                     for field in plan.contract.fields for binding in [field_bindings[field.name]]]))
    repaired.nodes = nodes
    if not verify_plan(repaired, schema, question)[0].verified:
        return None
    return repaired
