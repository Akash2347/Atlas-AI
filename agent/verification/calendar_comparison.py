"""Prove the compared bound measures use the requested calendar scopes."""
from dataclasses import replace

from agent.reasoning.analytical_ir import col, Expression as E, literal
from agent.reasoning.calendar_comparison import calendar_change
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.reasoning.relative_means import _physical
from agent.reasoning.temporal_policy import period_layout
from agent.verification.constraint_registry import Diagnostic, Status


def _calendar_window(ctx, policy, layout, guaranteed):
    """A dated LAG remains a supported alternative to independent branches."""
    from agent.verification.temporal_verifier import _atoms
    from agent.verification.entity_grain import verify_entity_grain
    indexed = {n.id: n for n in ctx.plan.nodes}
    def required(e): return _atoms(ctx.plan, e) <= guaranteed
    for window in ctx.plan.nodes:
        for named in window.expressions:
            lag = named.expression
            if lag.kind != "window" or lag.op != "lag" or len(lag.args) != 1 or lag.args[0].kind != "column": continue
            identity = column_identity(ctx.plan, lag.args[0].ref, lag.args[0].name)
            aggregate = indexed.get(identity[0]) if identity else None
            if not aggregate or aggregate.kind != "aggregate" or len(aggregate.inputs) != 1: continue
            metric = next((e.expression for e in aggregate.expressions if e.name == identity[1]), None)
            if (not metric or metric.kind != "aggregate" or metric.op != policy.metric.operator or metric.distinct != policy.metric.distinct
                    or len(metric.args) != 1 or _physical(ctx.plan, metric.args[0]) != (policy.metric.source, policy.metric.column)): continue
            history = [indexed[n] for n in ancestors(ctx.plan, aggregate.inputs[0])]
            if any(n.kind not in {"source", "filter", "project", "output"} or n.limit is not None or n.duplicates != "preserve"
                   or n.source and n.source != policy.metric.source
                   or n.predicate and not (n.predicate.op == "is_not_null" and len(n.predicate.args) == 1
                       and _physical(ctx.plan, n.predicate.args[0]) == (policy.metric.source, layout.date_column)) for n in history): continue
            periods = [e.name for e in aggregate.expressions if e.name in aggregate.group_by and e.expression.kind == "date"
                and e.expression.op == "date_trunc" and e.expression.unit == policy.unit and len(e.expression.args) == 1
                and _physical(ctx.plan, e.expression.args[0]) == (policy.metric.source, layout.date_column)]
            keys = [e.name for e in aggregate.expressions if e.name in aggregate.group_by and _physical(ctx.plan, e.expression)
                    in [(policy.metric.source, key) for key in layout.fact_keys]]
            if len(keys) != len(layout.fact_keys) or len(periods) != 1: continue
            period = periods[0]
            if (list(verify_entity_grain(replace(ctx, plan=ctx.plan.model_copy(update={"output": aggregate.id})), [(layout.entity, layout.entity_metadata)],
                    additional_group_fields={(aggregate.id, period)}))
                    or any(e.kind != "column" for e in lag.partition_by)
                    or {column_identity(ctx.plan, e.ref, e.name) for e in lag.partition_by} != {column_identity(ctx.plan, aggregate.id, key) for key in keys}
                    or len(lag.order_by) != 1 or lag.order_by[0].descending or lag.order_by[0].expression.kind != "column"
                    or column_identity(ctx.plan, lag.order_by[0].expression.ref, lag.order_by[0].expression.name) != (aggregate.id, period)): continue
            dates = [e for e in window.expressions if e.expression.kind == "window" and e.expression.op == "lag" and len(e.expression.args) == 1
                and e.expression.args[0].kind == "column" and column_identity(ctx.plan, e.expression.args[0].ref, e.expression.args[0].name) == (aggregate.id, period)
                and e.expression.partition_by == lag.partition_by and e.expression.order_by == lag.order_by]
            if (required(E(kind="binary", op=policy.comparison, args=[col(*identity), col(window.id, named.name)]))
                    and required(E(kind="binary", op="eq", args=[col(aggregate.id, period), literal(policy.current.isoformat())]))
                    and any(required(E(kind="binary", op="eq", args=[col(window.id, e.name), literal(policy.previous.isoformat())])) for e in dates)):
                return True
    return False


def verify_calendar_comparison(ctx):
    from agent.verification.question_constraints import _predicate_facts
    from agent.verification.temporal_verifier import _atoms
    from agent.verification.entity_grain import verify_entity_grain
    policy = calendar_change(ctx.schema, ctx.question)
    if not policy: return
    layout = period_layout(ctx.schema, ctx.question, policy)
    if not layout:
        yield Diagnostic(constraint="time_window", status=Status.UNRESOLVED,
            reason="The calendar comparison lacks one verified entity, relationship or dated measure source",
            repair="Resolve the dated metric and complete entity relationship before comparing periods")
        return
    indexed = {n.id: n for n in ctx.plan.nodes}
    def atoms(expression, necessary=True): return _atoms(ctx.plan, expression, necessary=necessary)
    guaranteed, _ = _predicate_facts(ctx, atoms=atoms)
    matches = {"current": [], "previous": []}
    for node in ctx.plan.nodes:
        if node.kind != "aggregate" or len(node.inputs) != 1 or not node.group_by: continue
        if list(verify_entity_grain(replace(ctx, plan=ctx.plan.model_copy(update={"output": node.id})), [(layout.entity, layout.entity_metadata)])): continue
        scope = ancestors(ctx.plan, node.inputs[0])
        if any(indexed[n].kind not in {"source", "filter", "project", "output"} or indexed[n].limit is not None
               or indexed[n].duplicates != "preserve" for n in scope): continue
        sources = [indexed[n] for n in scope if indexed[n].kind == "source"]
        if len(sources) != 1 or sources[0].source != policy.metric.source: continue
        predicates = [indexed[n].predicate for n in scope if indexed[n].predicate]
        if len(predicates) != 1: continue
        actual = predicates[0]
        source_id = sources[0].id
        for role, start, stop in (("current", policy.current, policy.following), ("previous", policy.previous, policy.current)):
            equal = E(kind="binary", op="eq", args=[E(kind="date", op="date_trunc", unit=policy.unit, args=[col(source_id, layout.date_column)]), literal(start.isoformat())])
            interval = E(kind="binary", op="and", args=[E(kind="binary", op="ge", args=[col(source_id, layout.date_column), literal(start.isoformat())]),
                E(kind="binary", op="lt", args=[col(source_id, layout.date_column), literal(stop.isoformat())])])
            if _atoms(ctx.plan, actual) not in (_atoms(ctx.plan, equal), _atoms(ctx.plan, interval)): continue
            # Reject an OR-hidden or additionally narrowed population even
            # when the necessary date atoms coincide with a valid interval.
            if any(e.op in {"or", "not"} for e in actual.walk()): continue
            for named in node.expressions:
                e = named.expression
                if (e.kind == "aggregate" and e.op == policy.metric.operator and e.distinct == policy.metric.distinct
                        and len(e.args) == 1 and _physical(ctx.plan, e.args[0]) == (policy.metric.source, policy.metric.column)):
                    matches[role].append((node.id, named.name))
    for current in matches["current"]:
        for previous in matches["previous"]:
            expected = E(kind="binary", op=policy.comparison, args=[col(*current), col(*previous)])
            if _atoms(ctx.plan, expected) <= guaranteed: return
    if _calendar_window(ctx, policy, layout, guaranteed): return
    yield Diagnostic(constraint="time_window", status=Status.INVALID,
        reason="The bound metric is not compared between the current and previous calendar periods",
        evidence=["Metric definition: " + policy.metric.definition, "Current period: " + policy.current.isoformat(), "Previous period: " + policy.previous.isoformat()],
        repair="Build independent complete-period entity metrics on the same dated source, join on complete entity keys, then apply the requested comparison")
