"""Bounded best-first candidate search; a verified first proposal has no branches."""
import copy
from dataclasses import dataclass, field, replace
import heapq
import logging
import re

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    NamedExpression,
    Node,
    Order,
)
from agent.reasoning.calendar_comparison import lower_calendar_comparison
from agent.reasoning.deterministic_planner import (
    bind_source_reference,
    identifier_pattern,
    verified_keys,
)
from agent.reasoning.grain_repairs import (
    factor_entity_metrics,
    restore_calendar_group_expression,
    restore_declared_entity_join_grain,
    restore_lookup_ranking,
    restore_ranked_entity_grain,
    restore_source_entity_group,
)
from agent.reasoning.graph_builder import (
    affected_nodes,
    ancestors,
    candidate_fingerprint,
    column_identity,
    fuse_output_aggregates,
    stage_aggregate_calculations,
)
from agent.reasoning.question_operations import (
    aggregate_output_names,
    final_order,
    selection_facts,
)
from agent.reasoning.relative_means import lower_relative_means
from agent.reasoning.requirements import normalize_requirement_semantics
from agent.reasoning.requirements import source_catalog
from agent.reasoning.schema_operators import resolve_value_listing
from agent.reasoning.schema_repairs import (
    complete_bare_join_key,
    forward_ancestor_columns,
    lift_source_projections,
    lookup_column_maps,
    normalize_group_references,
    repair_calendar_predicates,
    repair_group_node_identifiers,
    repair_join_key_projections,
    repair_question_comparisons,
    restore_declared_output_columns,
    restore_requested_group_contract,
    restore_resolved_metrics,
)
from agent.reasoning.temporal_policy import lower_recorded_period_policy
from agent.verification.constraint_registry import Status
from agent.verification.entity_grain import (
    ranking_entities,
    requested_entity_sources,
    verify_entity_ranking,
)
from agent.verification.plan_verifier import (
    _join_pairs,
    _relationship_evidence,
    Shape,
    verify_plan,
)
from agent.verification.question_constraints import (
    calendar_period_equalities,
    raw_calendar_groups,
)

@dataclass
class SearchResult:
    plan: AnalyticalPlan | None
    report: object
    candidates: list[dict] = field(default_factory=list)
    repairs: int = 0
    branches: int = 0


def _failure_signature(report):
    return frozenset((d.constraint, d.status.value, d.node, d.requirement, d.reason) for d in report.failures)


def deterministic_repair(plan, report, schema, question=""):
    """Repair explicit graph wiring/aliases and question constraints, then reverify."""
    
    projection = resolve_value_listing(question, schema)
    if (projection.plan and not report.verified
            and {r.kind for r in plan.requirements} <= {"dimension", "output"}
            and {f.name for f in plan.contract.fields} == {f.name for f in projection.plan.contract.fields}
            and all(n.kind in {"source", "join", "project", "output"} and not n.order_by and n.limit is None
                    and (n.predicate is None or n.kind == "join") for n in plan.nodes)):
        candidate = projection.plan
        candidate.version = plan.version
        candidate.requirements = copy.deepcopy(plan.requirements)
        candidate.question_clauses = copy.deepcopy(plan.question_clauses)
        candidate.definitions = copy.deepcopy(plan.definitions)
        associations = {f.name: f.requirements for f in plan.contract.fields}
        for field in candidate.contract.fields:
            field.requirements = list(associations[field.name])
        for node in candidate.nodes:
            node.requirements = [r.id for r in candidate.requirements] if node.kind != "source" else []
            for named in node.expressions:
                named.requirements = list(associations[named.name])
        candidate_report, _ = verify_plan(candidate, schema, question)
        if candidate_report.verified or _failure_signature(candidate_report) < _failure_signature(report):
            return candidate, {n.id for n in plan.nodes} | {n.id for n in candidate.nodes}
    relative = lower_relative_means(plan, schema, question)
    if relative is not None and relative.fingerprint() != plan.fingerprint():
        return relative, {node.id for node in relative.nodes}
    
    calendar = lower_calendar_comparison(plan, schema, question)
    if calendar is not None and calendar.fingerprint() != plan.fingerprint():
        return calendar, {node.id for node in calendar.nodes}
    
    temporal = lower_recorded_period_policy(plan, schema, question)
    if temporal is not None and temporal.fingerprint() != plan.fingerprint():
        return temporal, {node.id for node in temporal.nodes}
    if any(d.constraint in {"join_cardinality", "entity_grain", "missing_preservation"} for d in report.failures):
        
        factored = factor_entity_metrics(plan, schema, question)
        if factored is not None:
            return factored, {node.id for node in factored.nodes}
    repaired = copy.deepcopy(plan)
    
    changed = stage_aggregate_calculations(repaired)
    
    changed.update(restore_resolved_metrics(repaired, schema, question))
    changed.update(stage_aggregate_calculations(repaired))
    if normalize_requirement_semantics(repaired):
        changed.update(node.id for node in repaired.nodes if node.requirements)
    _, period_context = verify_plan(repaired, schema, question)
    if any(d.constraint in {"question_values", "quantitative_coverage"} for d in report.failures):
        changed.update(repair_question_comparisons(repaired, period_context, question))
    if any(d.constraint in {"time_window", "type_compatibility"} for d in report.failures):
        changed.update(repair_calendar_predicates(repaired, period_context, question))
    for node, predicate, index, unit, repairable, _ in calendar_period_equalities(period_context):
        if not repairable:
            continue
        predicate.args[index] = Expression(kind="date", op="date_trunc", unit=unit, args=[predicate.args[index]])
        changed.add(node.id)
    changed.update(restore_declared_entity_join_grain(repaired, schema, question))
    changed.update(complete_bare_join_key(repaired, schema))
    internal_keys = set()
    
    for node in repaired.nodes:
        if node.kind == "source" and node.source:
            bound = bind_source_reference(node.source, schema)
            if bound is not None and bound != node.source:
                node.source = bound
                changed.add(node.id)
    changed.update(lift_source_projections(repaired, schema))
    changed.update(fuse_output_aggregates(repaired))
    changed.update(repair_join_key_projections(repaired, schema, question))
    
    _, initial_context = verify_plan(repaired, schema)
    
    calendar_changed = restore_calendar_group_expression(repaired, initial_context, question)
    changed.update(calendar_changed)
    if calendar_changed:
        _, initial_context = verify_plan(repaired, schema)
    
    for node, named, unit, unambiguous in raw_calendar_groups(replace(initial_context, question=question)):
        if unambiguous:
            named.expression = Expression(kind="date", op="date_trunc", unit=unit, args=[named.expression])
            changed.add(node.id)
    for node in repaired.nodes:
        # On an inner equality join, both supplied key projections denote the
        # same value. Collapse duplicate aliases only with that exact proof.
        equal = {frozenset((a.model_dump_json(), b.model_dump_json()))
                 for a, b in _join_pairs(node.predicate)} if node.kind == "join" and node.join_type == "inner" else set()
        unique = {}
        safe = True
        for named in node.expressions:
            previous = unique.get(named.name)
            if previous is None:
                unique[named.name] = named
            elif previous.expression == named.expression or frozenset((previous.expression.model_dump_json(), named.expression.model_dump_json())) in equal:
                previous.requirements = sorted(set(previous.requirements + named.requirements))
                value = named.expression
                if value.kind == "column" and any(k <= {value.name} for k in initial_context.shapes.get(value.ref, Shape()).keys):
                    previous.expression = copy.deepcopy(value)
            else:
                safe = False
                break
        if safe and len(unique) < len(node.expressions):
            node.expressions = list(unique.values())
            changed.add(node.id)
    for node in repaired.nodes:
        if node.kind != "project" or not any(e.expression.kind == "aggregate" for e in node.expressions):
            continue
        if not all(e.expression.kind in {"aggregate", "column"} for e in node.expressions):
            continue
        dimensions = [e.name for e in node.expressions if e.expression.kind == "column"]
        if dimensions and re.search(r"\b(?:overall|global|grand|entire)\b", question, re.I):
            continue
        contract_grain = node.id == repaired.output and repaired.contract.unique_grain and set(repaired.contract.grain) == set(dimensions)
        requested_grain = dimensions and all(re.search(
            r"\b(?:per|(?:in|for)\s+each|group(?:ed)?\s+by)\s+" + identifier_pattern(name) + r"(?=$|\W)", question, re.I)
            for name in dimensions)
        entity_grain = False
        if dimensions and not contract_grain and not requested_grain:
            facts = selection_facts(question, schema)
            if len(list(ranking_entities(schema, facts))) == 1:
                probe = copy.deepcopy(repaired)
                candidate = next(n for n in probe.nodes if n.id == node.id)
                candidate.kind, candidate.group_by, candidate.grain = "aggregate", list(dimensions), list(dimensions)
                probe.output = candidate.id
                _, proof = verify_plan(probe, schema)
                entity_grain = not list(verify_entity_ranking(proof, facts))
        if not dimensions or contract_grain or requested_grain or entity_grain:
            # The calculations and dimensions are already explicit. Correct
            # only the relational operator kind to satisfy the declared grain.
            node.kind = "aggregate"
            node.group_by = list(dimensions)
            node.grain = list(dimensions)
            changed.add(node.id)
    known = {n.id for n in repaired.nodes}
    for diagnostic in report.failures:
        if diagnostic.constraint == "question_operations" and diagnostic.reason == "An output row cap lacks a requested or proven bound":
            repaired.contract.max_rows = None
            changed.add(repaired.output)
        if diagnostic.constraint == "question_operations" and "row cap contradicts" in diagnostic.reason:
            node = next((n for n in repaired.nodes if n.id == diagnostic.node), None)
            if node is not None and node.limit is not None:
                node.limit = None
                changed.add(node.id)
    for node in repaired.nodes:
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        references = {e.ref for expression in expressions for e in expression.walk() if e.kind == "column" and e.ref != node.id}
        if node.kind not in {"join", "source"} and len(references) == 1 and references <= known:
            reference = next(iter(references))
            if (not node.inputs or any(dep not in known for dep in node.inputs)) and node.id not in ancestors(repaired, reference):
                node.inputs = [reference]
                changed.add(node.id)
    _, ctx = verify_plan(repaired, schema)
    # A join may incorrectly reuse its fact source to look up a requested
    # label. Bind a replacement only when all referenced columns and a complete
    # inspected relationship establish one unique authorized physical source.
    
    indexed = {n.id: n for n in repaired.nodes}
    for join in (n for n in list(repaired.nodes) if n.kind == "join"):
        for dependency in list(join.inputs):
            original = indexed[dependency]
            if original.kind != "source":
                continue  # Never bypass a filter or another analytical step.
            expressions = [e.expression for e in join.expressions] + ([join.predicate] if join.predicate else []) + [o.expression for o in join.order_by]
            names = {e.name for expression in expressions for e in expression.walk() if e.kind == "column" and e.ref == dependency}
            if not names - ctx.shapes.get(dependency, Shape()).fields.keys():
                continue
            matches = []
            candidates = []
            for reference, metadata in source_catalog(schema):
                if reference == original.source:
                    continue
                if original.source.kind == "sql" and (reference.kind != "sql" or reference.source_id != original.source.source_id):
                    continue
                for mapping in lookup_column_maps(schema, original.source, reference, names):
                    if {mapping.get(name, name) for name in names} <= (metadata.get("columns") or {}).keys():
                        candidates.append((reference, mapping))
            for reference, mapping in candidates:
                probe = copy.deepcopy(repaired)
                target = next(n for n in probe.nodes if n.id == join.id)
                replacement = next((n for n in probe.nodes if n.source == reference), None)
                if replacement is None:
                    identifier = "lookup_source"
                    while any(n.id == identifier for n in probe.nodes):
                        identifier += "_"
                    replacement = Node(id=identifier, kind="source", source=reference)
                    probe.nodes.append(replacement)
                if replacement.id in target.inputs:
                    continue
                target.inputs = [replacement.id if dep == dependency else dep for dep in target.inputs]
                for expression in [e.expression for e in target.expressions] + ([target.predicate] if target.predicate else []) + [o.expression for o in target.order_by]:
                    for column in expression.walk():
                        if column.kind == "column" and column.ref == dependency:
                            column.ref = replacement.id
                            column.name = mapping.get(column.name, column.name)
                _, proof = verify_plan(probe, schema)
                if _relationship_evidence(proof, target, _join_pairs(target.predicate)):
                    matches.append((reference, replacement.id, mapping))
            if len(matches) == 1:
                reference, identifier, mapping = matches[0]
                replacement = next((n for n in repaired.nodes if n.source == reference), None)
                if replacement is None:
                    replacement = Node(id=identifier, kind="source", source=reference)
                    repaired.nodes.append(replacement)
                    indexed[identifier] = replacement
                    changed.add(identifier)
                join.inputs = [replacement.id if dep == dependency else dep for dep in join.inputs]
                for expression in expressions:
                    for column in expression.walk():
                        if column.kind == "column" and column.ref == dependency:
                            column.ref = replacement.id
                            column.name = mapping.get(column.name, column.name)
                changed.add(join.id)
                _, ctx = verify_plan(repaired, schema)
    if any(d.constraint == "entity_grain" for d in report.failures):
        indexed = {n.id: n for n in repaired.nodes}
        targets = [(target, metadata) for _, target, metadata in ranking_entities(schema, selection_facts(question, schema))]
        targets += [entry for entry in requested_entity_sources(schema, question) if entry not in targets]
        for target, metadata in targets:
            target_nodes = {n.id for n in repaired.nodes if n.source == target}
            for node in repaired.nodes:
                if node.kind != "aggregate" or len(node.inputs) != 1 or not node.group_by:
                    continue
                group = [e for e in node.expressions if e.name in node.group_by]
                identities = [column_identity(repaired, e.expression.ref, e.expression.name)
                    if e.expression.kind == "column" else None for e in group]
                if not identities or not all(i and i[0] in target_nodes for i in identities):
                    continue  # Never overwrite an independent time/fact grain.
                if any(set(key) <= {i[1] for i in identities} for key in verified_keys(metadata)):
                    continue  # An inspected alternate key already fixes grain.
                incoming = ctx.shapes.get(node.inputs[0], Shape())
                bindings = {name: column_identity(repaired, node.inputs[0], name) for name in incoming.fields}
                for key in verified_keys(metadata):
                    def equivalent(identity, column):
                        if not identity or identity[0] not in indexed or indexed[identity[0]].kind != "source": return False
                        origin = indexed[identity[0]].source
                        if origin == target: return identity[1] == column
                        available = {value[1] for value in bindings.values() if value and value[0] == identity[0]}
                        return any(identity[1] in mapping and mapping[identity[1]] == column
                            for mapping in lookup_column_maps(schema, origin, target, available, include_identity=False))
                    choices = {column: [name for name, identity in bindings.items()
                        if equivalent(identity, column)] for column in key}
                    if not all(len(names) == 1 for names in choices.values()):
                        continue
                    if any(any(e.name == names[0] for e in node.expressions)
                           and not any(e.expression == col(node.inputs[0], names[0]) for e in node.expressions)
                           for names in choices.values()):
                        continue
                    for names in choices.values():
                        name = names[0]
                        existing = next((e.name for e in node.expressions if e.expression == col(node.inputs[0], name)), None)
                        alias = existing or name
                        if not existing:
                            node.expressions.append(NamedExpression(name=alias, expression=col(node.inputs[0], name), requirements=list(node.requirements)))
                        if alias not in node.group_by:
                            node.group_by.append(alias)
                            node.grain = list(node.group_by)
                            internal_keys.add((node.id, alias))
                            changed.add(node.id)
                    break
        _, ctx = verify_plan(repaired, schema)
        # Internal entity keys may flow through inherited sort/output fields.
        # Keep the user's original output contract via an explicit projection.
        shape = ctx.shapes.get(repaired.output, Shape())
        wanted = {f.name for f in repaired.contract.fields}
        added = {e.name for n in repaired.nodes if n.id in changed and n.kind == "aggregate" for e in n.expressions if e.name in n.group_by}
        if wanted < shape.fields.keys() and shape.fields.keys() - wanted <= added:
            identifier = "entity_output"
            while identifier in indexed:
                identifier += "_"
            repaired.nodes.append(Node(id=identifier, kind="project", inputs=[repaired.output],
                requirements=sorted({r for f in repaired.contract.fields for r in f.requirements}),
                expressions=[NamedExpression(name=f.name, expression=col(repaired.output, f.name), requirements=list(f.requirements)) for f in repaired.contract.fields]))
            repaired.output = identifier
            changed.add(identifier)
            _, ctx = verify_plan(repaired, schema)
    # A ranked entity metric may be preaggregated before its declared key join.
    # Complete only that supplied join key, never another business dimension.
    if (any(f.ranking and not f.per_group for f in selection_facts(question, schema))
            and not re.search(r"\b(?:overall|global|grand|entire)\b", question, re.I)):
        indexed = {n.id: n for n in repaired.nodes}
        for join in (n for n in repaired.nodes if n.kind == "join" and len(set(n.inputs)) == 2):
            pairs = _join_pairs(join.predicate)
            for dep, other in (join.inputs, list(reversed(join.inputs))):
                aggregate = indexed[dep]
                needed = {e.name for pair in pairs for e in pair if e.ref == dep}
                other_columns = {e.name for pair in pairs for e in pair if e.ref == other}
                if (aggregate.kind != "aggregate" or len(aggregate.inputs) != 1 or not needed
                        or not set(aggregate.group_by) <= needed
                        or not any(key <= other_columns for key in ctx.shapes.get(other, Shape()).keys)):
                    continue
                if any(indexed[ancestor].kind == "aggregate" for ancestor in ancestors(repaired, aggregate.inputs[0])):
                    continue  # A global/second-stage metric must retain its scope.
                missing = needed - ctx.shapes.get(dep, Shape()).fields.keys()
                incoming = ctx.shapes.get(aggregate.inputs[0], Shape())
                if missing and missing <= incoming.fields.keys():
                    for name in sorted(missing):
                        aggregate.expressions.append(NamedExpression(name=name,
                            expression=col(aggregate.inputs[0], name), requirements=list(aggregate.requirements)))
                    aggregate.group_by = list(dict.fromkeys(aggregate.group_by + sorted(missing)))
                    aggregate.grain = list(aggregate.group_by)
                    changed.add(dep)
                    _, ctx = verify_plan(repaired, schema)
    for join in (n for n in repaired.nodes if n.kind == "join" and n.join_type == "semi" and len(set(n.inputs)) == 2):
        right = join.inputs[1]
        if not any(e.ref == right for named in join.expressions for e in named.expression.walk() if e.kind == "column"):
            continue
        pairs = _join_pairs(join.predicate)
        columns = {e.name for pair in pairs for e in pair if e.ref == right}
        if (any(key <= columns for key in ctx.shapes.get(right, Shape()).keys)
                and _relationship_evidence(ctx, join, pairs)):
            # A unique matching right row enriches a semijoin without changing
            # the preserved left row multiset. Never apply to anti/outer joins.
            join.join_type = "inner"
            changed.add(join.id)
            _, ctx = verify_plan(repaired, schema)
    for node in repaired.topological():
        if node.kind == "join":
            needed = {e.name for consumer in repaired.nodes for expression in
                ([n.expression for n in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by])
                for e in expression.walk() if e.kind == "column" and e.ref == node.id}
            needed.update(name for consumer in repaired.nodes if consumer.inputs == [node.id] for name in consumer.group_by)
            for consumer in repaired.nodes:
                if node.id in consumer.inputs:
                    expressions = [v.expression for v in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by]
                    needed.update(e.name for expression in expressions for e in expression.walk() if e.kind == "column" and e.ref not in consumer.inputs)
            if node.id == repaired.output:
                needed.update(f.name for f in repaired.contract.fields)
                needed.update(repaired.contract.grain)
            for name in sorted(needed - {e.name for e in node.expressions}):
                owners = [dep for dep in node.inputs if dep in ctx.shapes and name in ctx.shapes[dep].fields]
                if len(owners) == 2 and node.predicate and node.predicate.op == "eq" and node.join_type in {"inner", "left", "right"}:
                    args = node.predicate.args
                    if all(e.kind == "column" and e.name == name for e in args) and {e.ref for e in args} == set(owners):
                        owners = [node.inputs[1] if node.join_type == "right" else node.inputs[0]]
                if len(owners) == 1:
                    node.expressions.append(NamedExpression(name=name, expression=col(owners[0], name), requirements=list(node.requirements)))
                    changed.add(node.id)
            if node.id in changed:
                _, ctx = verify_plan(repaired, schema)
    # Repair a clear scalar-grain mismatch without changing the model's metric.
    # This applies only to a final aggregate with metric requirements, never a
    # multi-stage per-entity business calculation or a requested dimension.
    if any(d.constraint == "question_operations" and "unrequested grouping grain" in d.reason for d in report.failures):
        output = next(n for n in repaired.nodes if n.id == repaired.output)
        if output.kind == "aggregate" and all(r.kind in {"metric", "output"} for r in repaired.requirements):
            metrics = [e for e in output.expressions if e.expression.kind == "aggregate"]
            if metrics and all(e.expression.kind in {"aggregate", "column"} for e in output.expressions):
                kept = {e.name for e in metrics}
                output.expressions, output.group_by, output.grain = metrics, [], []
                repaired.contract.fields = [f for f in repaired.contract.fields if f.name in kept]
                repaired.contract.grain, repaired.contract.unique_grain = [], False
                for requirement in repaired.requirements:
                    requirement.outputs = [name for name in requirement.outputs if name in kept]
                changed.add(output.id)
    from agent.reasoning.grouping import normalize_grouping
    _, grouping_context = verify_plan(repaired, schema)
    changed.update(normalize_grouping(repaired, grouping_context))
    for node in repaired.nodes:
        for order in node.order_by:
            value = order.expression
            if value.kind == "column" and value.ref == node.id:
                matches = [e.expression for e in node.expressions if e.name == value.name]
                if len(matches) == 1 and all(e.ref in node.inputs for e in matches[0].walk() if e.kind == "column"):
                    # A local output-alias ORDER BY is the supplied expression,
                    # not a reference to an additional analytical dependency.
                    order.expression = copy.deepcopy(matches[0])
                    changed.add(node.id)
                elif not matches and len(node.inputs) == 1 and value.name in ctx.shapes.get(node.inputs[0], Shape()).fields:
                    value.ref = node.inputs[0]
                    changed.add(node.id)
        if node.kind == "aggregate" and node.group_by and not node.grain:
            node.grain = list(node.group_by)
            changed.add(node.id)
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        for expression in expressions:
            for e in expression.walk():
                if e.kind == "column" and e.ref not in node.inputs:
                    bindings = [(dep, named.name) for dep in node.inputs for candidate in repaired.nodes if candidate.id == dep
                        for named in candidate.expressions if named.expression.kind == "column"
                        and named.expression.ref == e.ref and named.expression.name == e.name]
                    if e.ref not in known:
                        bindings.extend((dep, e.name) for dep in node.inputs if dep in ctx.shapes and e.name in ctx.shapes[dep].fields)
                    elif e.ref in ctx.shapes and e.name in ctx.shapes[e.ref].fields:
                        identity = column_identity(repaired, e.ref, e.name)
                        if identity is not None:
                            bindings.extend((dep, name) for dep in node.inputs
                                for name in ctx.shapes.get(dep, Shape()).fields
                                if column_identity(repaired, dep, name) == identity)
                    bindings = list(set(bindings))
                    if len(bindings) == 1:
                        e.ref, e.name = bindings[0]
                        changed.add(node.id)
                if e.kind == "column" and e.ref in ctx.shapes and e.name not in ctx.shapes[e.ref].fields:
                    matches = [name for name in ctx.shapes[e.ref].fields if name.casefold() == e.name.casefold()]
                    if len(matches) == 1:
                        e.name = matches[0]
                        changed.add(node.id)
    _, ctx = verify_plan(repaired, schema)
    grouped, group_keys = restore_source_entity_group(repaired, ctx, question)
    changed.update(grouped)
    internal_keys.update(group_keys)
    if grouped:
        _, ctx = verify_plan(repaired, schema)
    grouped, group_keys = restore_ranked_entity_grain(repaired, ctx, question)
    changed.update(grouped)
    internal_keys.update(group_keys)
    changed.update(normalize_group_references(repaired, schema, question))
    changed.update(forward_ancestor_columns(repaired, schema, question))
    changed.update(repair_group_node_identifiers(repaired, schema, question))
    _, ctx = verify_plan(repaired, schema)
    changed.update(restore_requested_group_contract(repaired, ctx, question))
    changed.update(restore_declared_output_columns(repaired, ctx))
    _, ctx = verify_plan(repaired, schema)
    from agent.reasoning.schema_repairs import materialize_contract_projection
    projected = materialize_contract_projection(repaired, ctx)
    changed.update(projected)
    if projected:
        _, ctx = verify_plan(repaired, schema)
    from agent.reasoning.schema_repairs import enrich_requested_output, enrich_input_labels, connect_scalar_inputs, repair_entity_means, reconnect_metric_threshold
    from agent.reasoning.grain_repairs import materialize_bound_threshold_metric
    changed.update(materialize_bound_threshold_metric(repaired, schema, ctx, report, question))
    _, ctx = verify_plan(repaired, schema)
    changed.update(reconnect_metric_threshold(repaired, schema, ctx, report, question))
    _, ctx = verify_plan(repaired, schema)
    from agent.reasoning.schema_repairs import repair_ranked_metric_formula
    changed.update(repair_ranked_metric_formula(repaired, schema, ctx, report, question))
    _, ctx = verify_plan(repaired, schema)
    from agent.reasoning.schema_repairs import preserve_entity_roster
    changed.update(preserve_entity_roster(repaired, schema, ctx, report, question))
    _, ctx = verify_plan(repaired, schema)
    changed.update(repair_entity_means(repaired, schema, ctx, question))
    _, ctx = verify_plan(repaired, schema)
    connected, scalar_fields = connect_scalar_inputs(repaired, ctx)
    changed.update(connected)
    internal_keys.update(scalar_fields)
    _, ctx = verify_plan(repaired, schema)
    changed.update(enrich_input_labels(repaired, schema, ctx))
    _, ctx = verify_plan(repaired, schema)
    entity_owners = [source for source, _ in requested_entity_sources(schema, question)]
    changed.update(enrich_requested_output(repaired, schema, ctx, metric_label_owners=entity_owners))
    _, ctx = verify_plan(repaired, schema)
    # The model may already bind a requirement to a declared output field but
    # omit the redundant annotation on its producing expression. Trace that
    # exact field through existing dataflow; do not invent any operation or
    # associate an unbound/unknown requirement with an arbitrary node.
    indexed = {n.id: n for n in repaired.nodes}
    requirements = {r.id for r in repaired.requirements}
    for field in repaired.contract.fields:
        refs = set(field.requirements) & requirements
        node_id, name, visited = repaired.output, field.name, set()
        while refs and node_id in indexed and (node_id, name) not in visited:
            visited.add((node_id, name))
            node = indexed[node_id]
            if name not in ctx.shapes.get(node_id, Shape()).fields:
                break
            if refs - set(node.requirements):
                node.requirements = sorted(set(node.requirements) | refs)
                changed.add(node.id)
            named = next((e for e in node.expressions if e.name == name), None)
            if named is not None:
                if refs - set(named.requirements):
                    named.requirements = sorted(set(named.requirements) | refs)
                    changed.add(node.id)
                if named.expression.kind != "column":
                    break
                node_id, name = named.expression.ref, named.expression.name
            elif not node.expressions and len(node.inputs) == 1:
                node_id = node.inputs[0]
            else:
                break
    output_shape = ctx.shapes.get(repaired.output)
    if output_shape:
        for field in repaired.contract.fields:
            actual = output_shape.fields.get(field.name)
            if field.dtype == "unknown" and actual and actual.dtype != "unknown":
                field.dtype = actual.dtype
                changed.add(repaired.output)
            if not field.nullable and actual and actual.nullable and not re.search(
                    r"\b(non[- ]?null|not null|exclude missing|without missing)\b", question, re.I):
                field.nullable = True
                changed.add(repaired.output)
    from agent.reasoning.schema_repairs import repair_count_threshold
    changed.update(repair_count_threshold(repaired, schema, ctx, question))
    from agent.reasoning.schema_repairs import (
    repair_group_selection,
    restore_partitioned_ranking_stage,
)
    _, ctx = verify_plan(repaired, schema)
    selected, rank_fields = repair_group_selection(repaired, ctx, question, schema)
    changed.update(selected)
    internal_keys.update(rank_fields)
    selected, rank_fields = restore_partitioned_ranking_stage(repaired, ctx, question, schema)
    changed.update(selected)
    internal_keys.update(rank_fields)
    _, ctx = verify_plan(repaired, schema)
    changed.update(restore_lookup_ranking(repaired, ctx, question))
    facts = [f for f in selection_facts(question, schema) if f.ranking and not f.per_group]
    metric_names = aggregate_output_names(repaired)
    ordering = final_order(repaired)
    if len(facts) == 1 and ordering and not any(n.limit for n in repaired.nodes):
        first = ordering[0].expression
        identity = column_identity(repaired, first.ref, first.name) if first.kind == "column" else None
        producer = next((n for n in repaired.nodes if identity and n.id == identity[0]), None)
        metric = next((e for e in producer.expressions if e.name == identity[1]), None) if producer else None
        if metric and metric.expression.kind == "aggregate" and ordering[0].descending == facts[0].descending:
            # Apply selection after any downstream filters/projections. Moving
            # it into an earlier sort could select before a requested filter.
            output = next(n for n in repaired.nodes if n.id == repaired.output)
            output.limit = facts[0].count
            repaired.contract.max_rows = facts[0].count
            changed.add(output.id)
    if len(facts) == 1 and len(metric_names) == 1 and not final_order(repaired) and not any(n.limit for n in repaired.nodes):
        fact = facts[0]
        if 1 <= fact.count <= 2**63 - 1:
            identifier = "ranked_output"
            serial = 0
            while any(n.id == identifier for n in repaired.nodes):
                serial += 1
                identifier = f"ranked_output_{serial}"
            prior = repaired.output
            repaired.nodes.append(Node(id=identifier, kind="sort", inputs=[prior],
                requirements=[r.id for r in repaired.requirements], limit=fact.count,
                order_by=[Order(expression=col(prior, metric_names[0]), descending=fact.descending is not False)]))
            repaired.output = identifier
            repaired.contract.max_rows = fact.count
            changed.add(identifier)
    _, ctx = verify_plan(repaired, schema)
    declared_grain = set(repaired.contract.grain)
    output = next(node for node in repaired.nodes if node.id == repaired.output)
    shape = ctx.shapes.get(repaired.output, Shape())
    if (output.kind in {"project", "output", "derive"} and len(output.inputs) == 1
            and output.duplicates == "preserve" and declared_grain - shape.fields.keys()):
        incoming = ctx.shapes.get(output.inputs[0], Shape())
        missing = declared_grain - shape.fields.keys()
        if declared_grain <= incoming.fields.keys() and any(key <= declared_grain for key in incoming.keys):
            indexed = {node.id: node for node in repaired.nodes}
            origins = [column_identity(repaired, output.inputs[0], name) for name in missing]
            if all(origin and indexed[origin[0]].kind == "source" for origin in origins):
                associations = sorted({r for field in repaired.contract.fields for r in field.requirements})
                output.expressions.extend(NamedExpression(name=name, expression=col(output.inputs[0], name),
                    requirements=associations) for name in sorted(missing))
                changed.add(output.id)
                _, ctx = verify_plan(repaired, schema)
                shape = ctx.shapes.get(repaired.output, Shape())
    if (declared_grain
            and declared_grain <= shape.fields.keys() and any(key <= declared_grain for key in shape.keys)):
        from agent.reasoning.analytical_ir import OutputField
        indexed = {node.id: node for node in repaired.nodes}
        present = {field.name for field in repaired.contract.fields}
        associations = sorted({r for field in repaired.contract.fields for r in field.requirements})
        for name in repaired.contract.grain:
            origin = column_identity(repaired, repaired.output, name)
            info = shape.fields[name]
            if name not in present and origin and indexed[origin[0]].kind == "source" and info.dtype != "unknown":
                # Complete an explicitly declared, proved output identity. Do
                # not erase uniqueness or guess a replacement grouping grain.
                repaired.contract.fields.append(OutputField(name=name, dtype=info.dtype,
                    nullable=info.nullable, requirements=associations))
                changed.add(repaired.output)
    from agent.reasoning.question_operations import preserved_winner_order
    if (any(f.count == 1 and not f.per_group for f in selection_facts(question, schema))
            and repaired.contract.max_rows is None and preserved_winner_order(ctx)):
        repaired.contract.max_rows = 1  # Proven result bound, not an extra LIMIT.
        changed.add(repaired.output)
    wanted = {f.name for f in repaired.contract.fields}
    extra = shape.fields.keys() - wanted
    orders = [o.expression for o in final_order(repaired)]
    ordered_values = {column_identity(repaired, e.ref, e.name) for e in orders if e.kind == "column"}
    internal_values = {column_identity(repaired, node, name) for node, name in internal_keys}
    # A complete, nonnullable entity key may stay internal when the contract
    # displays a label from that same inspected entity. No metric is removed.
    indexed = {n.id: n for n in repaired.nodes}
    identities = {name: column_identity(repaired, repaired.output, name) for name in shape.fields}
    owners = [indexed[value[0]].source for name, value in identities.items() if name in wanted
              and value and indexed[value[0]].kind == "source" and shape.fields[name].dtype == "string"]
    for key in shape.keys:
        if not key <= extra or any(shape.fields[name].nullable or not identities[name] for name in key):
            continue
        origins = {identities[name][0] for name in key}
        if len(origins) != 1:
            continue
        origin = indexed[next(iter(origins))]
        if origin.kind != "source":
            continue
        columns = {identities[name][1] for name in key}
        for owner in owners:
            metadata, _ = ctx.source_metadata(owner)
            mappings = [{}] if origin.source == owner else lookup_column_maps(schema, origin.source, owner, columns, include_identity=False)
            if any(set(entity_key) == {mapping.get(c, c) for c in columns}
                   for mapping in mappings for entity_key in verified_keys(metadata or {})):
                internal_values.update(identities[name] for name in key)
    explicitly_requested = {name for requirement in repaired.requirements for name in requirement.outputs}
    if (extra and wanted <= shape.fields.keys() and not extra.intersection(explicitly_requested)
            and all(column_identity(repaired, repaired.output, name) in ordered_values | internal_values for name in extra)):
        # The contract may intentionally show only entity labels. Keep the
        # ranking metric inside the graph; the compiler retains hidden ordering.
        identifier = "contract_output"
        while any(n.id == identifier for n in repaired.nodes):
            identifier += "_"
        repaired.nodes.append(Node(id=identifier, kind="project", inputs=[repaired.output],
            requirements=sorted({r for f in repaired.contract.fields for r in f.requirements}),
            expressions=[NamedExpression(name=f.name, expression=col(repaired.output, f.name), requirements=list(f.requirements)) for f in repaired.contract.fields]))
        repaired.output = identifier
        changed.add(identifier)
    return (repaired, affected_nodes(repaired, changed)) if changed else (None, set())


class ToTController:
    def search(self, initial, schema, budget, *, question="", history=None, alternative=None):
        from agent.verification.question_constraints import metric_resolution_schema
        semantic_outcomes = metric_resolution_schema(question, schema).get("metric_resolution_outcomes", [])
        semantic_blocked = any(outcome["outcome"] == "AMBIGUOUS" or
            outcome["outcome"] == "RESOLVED_INFERRED" and not outcome["execution_authorized"]
            for outcome in semantic_outcomes)
        queue = [(0, 0, initial, None, [])]
        seen, records = set(), []
        proposed = set()
        self.records = records
        self.last_plan = initial
        trace_path = None
        import os
        if os.getenv("ATLAS_DEBUG_ERRORS") == "1":
            from pathlib import Path
            from uuid import uuid4
            from config import DB_PATH
            trace_path = Path(DB_PATH).parent / "analysis_diagnostics" / (uuid4().hex + ".json")
        serial, repairs, branches = 0, 0, 0
        telemetry = budget.repair_metrics
        for counter in ("deterministic_repair_attempts", "deterministic_repair_candidates", "model_assisted_repair_attempts",
                        "successful_repairs", "progressing_repairs", "rejected_repairs", "final_verification_failures",
                        "deterministic_noop_attempts", "failed_deterministic_repairs", "failed_model_repairs"):
            telemetry.setdefault(counter, 0)
        def persist():
            if trace_path is None:
                return
            import json
            try:
                trace_path.parent.mkdir(parents=True, exist_ok=True)
                if not trace_path.exists() and len(list(trace_path.parent.glob("*.json"))) >= max(1, int(os.getenv("ATLAS_DIAGNOSTIC_MAX_FILES", "256"))):
                    return
                temporary = trace_path.with_suffix(".tmp")
                encoded = json.dumps({"request_id": budget.request_id, "candidates": records,
                    "repair_metrics": telemetry}, ensure_ascii=False, allow_nan=False)
                if len(encoded.encode("utf8")) > max(1024, int(os.getenv("ATLAS_DIAGNOSTIC_MAX_BYTES", "2097152"))):
                    return
                temporary.write_text(encoded, encoding="utf8")
                temporary.replace(trace_path)
            except (OSError, ValueError, TypeError) as exc:
                logging.getLogger("atlas.performance").warning("candidate_evidence_unavailable error_type=%s", type(exc).__name__)

        def record_rejection(candidate, report, parent, history, reason):
            telemetry["rejected_repairs"] += 1
            records.append({"fingerprint": candidate.fingerprint(), "parent": parent, "verified": False,
                "operations": candidate.model_dump(mode="json", exclude_defaults=True),
                "failures": [d.model_dump(mode="json") for d in report.failures], "repair_history": history,
                "estimated_operation_cost": len(candidate.nodes), "model_call_cost": budget.reasoning_calls, "failure_reason": reason})
            persist()
        last_plan, last_report = initial, None
        while queue:
            budget.check()
            _, _, plan, parent, repair_history = heapq.heappop(queue)
            key = plan.fingerprint()
            if key in seen:
                continue
            seen.add(key)
            proposed.add(candidate_fingerprint(plan))
            self.last_plan = plan
            with budget.stage("analytical_verification"):
                report, _ = verify_plan(plan, schema, question, history)
            last_plan, last_report = plan, report
            record = {"fingerprint": key, "parent": parent, "verified": report.verified,
                      "operations": plan.model_dump(mode="json", exclude_defaults=True),
                      "failures": [d.model_dump(mode="json") for d in report.failures],
                      "repair_history": repair_history, "estimated_operation_cost": len(plan.nodes),
                      "model_call_cost": budget.reasoning_calls}
            records.append(record)
            persist()
            if report.verified:
                persist()
                return SearchResult(plan, report, records, repairs, branches)
            if repairs < budget.max_repairs:
                telemetry["deterministic_repair_attempts"] += 1
                with budget.stage("candidate_repair"):
                    repaired, affected = deterministic_repair(copy.deepcopy(plan), report, schema, question)
                if repaired and repaired.fingerprint() not in seen:
                    repairs += 1
                    telemetry["deterministic_repair_candidates"] += 1
                    with budget.stage("analytical_verification"):
                        repaired_report, _ = verify_plan(repaired, schema, question, history)
                    errors, prior = _failure_signature(repaired_report), _failure_signature(report)
                    trail = repair_history + [{"kind": "deterministic_constraints", "affected": sorted(affected)}]
                    if repaired_report.verified or errors < prior:
                        telemetry["successful_repairs" if repaired_report.verified else "progressing_repairs"] += 1
                        serial += 1
                        heapq.heappush(queue, (len(errors), serial, repaired, key, trail))
                        continue
                    record_rejection(repaired, repaired_report, key, trail,
                        "NEW_VERIFICATION_FAILURE" if errors - prior else "DETERMINISTIC_NO_PROGRESS")
                    telemetry["failed_deterministic_repairs"] += 1
                else:
                    telemetry["deterministic_noop_attempts"] += 1
            # Missing evidence cannot be invented, but independent structural
            # failures still deserve a bounded, fully reverified repair.
            evidence_gaps = [d for d in report.failures if d.category == "USER_AMBIGUITY" or (
                d.category == "SCHEMA_RESOLUTION_FAILURE" and d.status == Status.UNRESOLVED
                and d.deterministic_repair_possible is False)]
            structural = [d for d in report.failures if d not in evidence_gaps and d.status == Status.INVALID
                and d.deterministic_repair_possible is not False and d.constraint not in {"business_definition", "defined_metric"}]
            if (evidence_gaps or semantic_blocked) and not structural:
                record["repair_skipped"] = "SEMANTIC_AMBIGUITY_OR_POLICY_DENIED" if semantic_blocked else "SEMANTIC_EVIDENCE_MISSING"
                persist()
                continue
            if alternative and repairs < budget.max_repairs and budget.reasoning_calls < budget.max_reasoning_calls and len(queue) < budget.max_active_candidates:
                if evidence_gaps and not budget.can_start_model(repair=True):
                    record["repair_skipped"] = "INSUFFICIENT_PLANNING_BUDGET"
                    persist()
                    continue  # Retain proved evidence gaps rather than replace them with a deadline.
                budget.ensure_model_capacity(repair=True)
                repairs += 1
                telemetry["model_assisted_repair_attempts"] += 1
                branches += 1
                persist()
                try:
                    candidate = alternative(copy.deepcopy(plan), report.failures)
                    from agent.reasoning.planning_wire import materialize_columns
                    candidate = materialize_columns(candidate, schema, question, history)
                except Exception:
                    telemetry["rejected_repairs"] += 1
                    telemetry["failed_model_repairs"] += 1
                    telemetry["final_verification_failures"] += 1
                    persist()
                    raise
                identity = candidate_fingerprint(candidate)
                if candidate.fingerprint() not in seen and identity not in proposed:
                    proposed.add(identity)
                    serial += 1
                    with budget.stage("analytical_verification"):
                        candidate_report, _ = verify_plan(candidate, schema, question, history)
                    from agent.verification.constraint_registry import Diagnostic
                    requirements = {(r.kind, r.text, tuple(sorted(r.source_clause_ids)), tuple(sorted(r.outputs))) for r in candidate.requirements}
                    if any((r.kind, r.text, tuple(sorted(r.source_clause_ids)), tuple(sorted(r.outputs))) not in requirements for r in initial.requirements):
                        candidate_report.diagnostics.append(Diagnostic(constraint="requirement_coverage", status=Status.INVALID,
                            reason="Repair changed or removed an original analytical requirement",
                            repair="Preserve every original requirement and its clause/output associations"))
                    failures = _failure_signature(candidate_report)
                    trail = repair_history + [{"kind": "model_assisted"}]
                    if not candidate_report.verified and failures - _failure_signature(report):
                        telemetry["failed_model_repairs"] += 1
                        record_rejection(candidate, candidate_report, key, trail, "NEW_VERIFICATION_FAILURE")
                        continue
                    if not candidate_report.verified and not failures < _failure_signature(report):
                        telemetry["failed_model_repairs"] += 1
                        record_rejection(candidate, candidate_report, key, trail, "NO_VERIFICATION_PROGRESS")
                        logging.getLogger("atlas.performance").info("candidate_rejected request_id=%s reason=no_verification_progress", budget.request_id)
                        continue
                    telemetry["successful_repairs" if candidate_report.verified else "progressing_repairs"] += 1
                    heapq.heappush(queue, (len(candidate_report.failures), serial, candidate, key, trail))
                else:
                    telemetry["failed_model_repairs"] += 1
                    record_rejection(candidate, report, key, repair_history + [{"kind": "model_assisted"}], "NO_VERIFICATION_PROGRESS")
        telemetry["final_verification_failures"] += 1
        persist()
        return SearchResult(last_plan, last_report, records, repairs, branches)
