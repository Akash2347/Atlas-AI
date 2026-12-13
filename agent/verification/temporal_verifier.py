"""Deterministic recorded-period and row-number selection proofs."""
from agent.reasoning.analytical_ir import col, Expression as E, literal
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.verification.constraint_registry import Diagnostic, Status


def _necessary(expression):
    if expression.op == "and":
        return [term for arg in expression.args for term in _necessary(arg)]
    if expression.op == "or":
        groups = [_necessary(arg) for arg in expression.args]
        common = set.intersection(*(set(e.model_dump_json() for e in group) for group in groups)) if groups else set()
        return [e for e in groups[0] if e.model_dump_json() in common] if groups else []
    return [expression]


def selected_window_keys(ctx, node, fields):
    if node.kind not in {"filter", "compare"} or len(node.inputs) != 1 or not node.predicate:
        return []
    indexed = {n.id: n for n in ctx.plan.nodes}
    found = []
    for term in _necessary(node.predicate):
        if len(term.args) != 2:
            continue
        value, number = term.args
        op = term.op
        if value.kind == "literal":
            value, number = number, value
            op = {"ge": "le", "gt": "lt"}.get(op, op)
        if (value.kind != "column" or number.kind != "literal" or type(number.value) is not int
                or not ((op in {"eq", "le"} and number.value == 1) or op == "lt" and number.value == 2)):
            continue
        identity = column_identity(ctx.plan, value.ref, value.name)
        producer = indexed.get(identity[0]) if identity else None
        named = next((e for e in producer.expressions if e.name == identity[1]), None) if producer else None
        if not named or named.expression.kind != "window" or named.expression.op != "row_number":
            continue
        current = node.inputs[0]
        while current != producer.id:
            operation = indexed[current]
            if len(operation.inputs) != 1 or operation.kind not in {"filter", "compare", "project", "output", "derive", "sort", "limit"}:
                break
            current = operation.inputs[0]
        if current != producer.id:
            continue
        aliases = []
        for partition in named.expression.partition_by:
            if partition.kind != "column": break
            origin = column_identity(ctx.plan, partition.ref, partition.name)
            matching = [name for name in fields if column_identity(ctx.plan, node.id, name) == origin]
            if not matching: break
            aliases.append(sorted(matching)[0])
        else:
            found.append(frozenset(aliases))
    return found


def selected_constant_keys(ctx, node, fields, input_keys):
    """Fixing part of a certified unique key preserves its remaining grain."""
    if node.kind not in {"filter", "compare"} or len(node.inputs) != 1 or not node.predicate: return []
    constants = set()
    for term in _necessary(node.predicate):
        if term.op != "eq" or len(term.args) != 2: continue
        a, b = term.args
        if a.kind == "literal": a, b = b, a
        if a.kind == "column" and a.ref == node.inputs[0] and b.kind == "literal" and b.value is not None:
            constants.add(column_identity(ctx.plan, a.ref, a.name))
    result = []
    for key in input_keys:
        remaining = []
        for name in key:
            identity = column_identity(ctx.plan, node.inputs[0], name)
            if identity in constants: continue
            aliases = [name for name in fields if column_identity(ctx.plan, node.id, name) == identity]
            if not aliases: break
            remaining.append(sorted(aliases)[0])
        else:
            result.append(frozenset(remaining))
    return result


def _origin(ctx, value):
    if value.kind != "column": return None
    identity = column_identity(ctx.plan, value.ref, value.name)
    node = next((n for n in ctx.plan.nodes if identity and n.id == identity[0]), None)
    return (node.source, identity[1]) if node and node.kind == "source" else None


def temporal_metric_period_fields(ctx, binding):
    from agent.reasoning.temporal_policy import recorded_period_policy, period_layout
    policy = recorded_period_policy(ctx.plan, ctx.schema, ctx.question)
    if not policy:
        from agent.reasoning.calendar_comparison import calendar_change
        policy = calendar_change(ctx.schema, ctx.question)
    if not policy or policy.metric != binding:
        return set()
    layout = period_layout(ctx.schema, ctx.question, policy)
    if not layout: return set()
    return {(node.id, named.name) for node in ctx.plan.nodes if node.kind == "aggregate"
            for named in node.expressions if named.name in node.group_by
            and named.expression.kind == "date" and named.expression.op == "date_trunc"
            and named.expression.unit == policy.unit and len(named.expression.args) == 1
            and _origin(ctx, named.expression.args[0]) == (binding.source, layout.date_column)}


def _value(plan, expression):
    if expression.kind == "column":
        return "column", column_identity(plan, expression.ref, expression.name)
    if expression.kind == "literal":
        from agent.verification.question_constraints import _token
        return "literal", _token(expression.value)
    args = [_value(plan, arg) for arg in expression.args]
    if expression.op in {"add", "mul"}: args.sort(key=repr)
    return expression.kind, expression.op, expression.unit, tuple(args)


def _atoms(plan, expression, *, necessary=True, negate=False):
    if expression.op == "not": return _atoms(plan, expression.args[0], necessary=necessary, negate=not negate)
    if expression.op in {"and", "or"}:
        groups = [_atoms(plan, arg, necessary=necessary, negate=negate) for arg in expression.args]
        intersection = necessary and ((expression.op == "or") != negate)
        return set.intersection(*groups) if intersection and groups else set.union(set(), *groups)
    if expression.op not in {"lt", "le", "gt", "ge", "eq", "ne"} or len(expression.args) != 2:
        return set()
    op = expression.op
    if negate: op = {"lt": "ge", "le": "gt", "gt": "le", "ge": "lt", "eq": "ne", "ne": "eq"}[op]
    left, right = [_value(plan, arg) for arg in expression.args]
    if op in {"gt", "ge"}: op, left, right = {"gt": "lt", "ge": "le"}[op], right, left
    if op in {"eq", "ne"} and repr(left) > repr(right): left, right = right, left
    return {(op, left, right)}


def verify_recorded_period_policy(ctx):
    from agent.reasoning.temporal_policy import recorded_period_policy, period_layout, period_ordinal
    from agent.verification.question_constraints import _predicate_facts
    policy = recorded_period_policy(ctx.plan, ctx.schema, ctx.question)
    if not policy:
        import re
        if re.search(r"\b(?:declining|decreasing|increasing|falling|rising)\b", ctx.question, re.I) and re.search(r"\bover time\b", ctx.question, re.I):
            yield Diagnostic(constraint="time_window", status=Status.UNRESOLVED,
                reason="The temporal change needs an established, supported recorded-period comparison definition",
                repair="Establish the metric, period grain and comparison window; do not substitute an all-time score")
        return
    layout = period_layout(ctx.schema, ctx.question, policy)
    if not layout:
        yield Diagnostic(constraint="time_window", status=Status.UNRESOLVED,
            reason="The recorded-period definition needs one established event-date field and complete entity relationship",
            evidence=["Definition: " + policy.definition], repair="Establish the applicable date field and entity relationship from current metadata")
        return
    periods = temporal_metric_period_fields(ctx, policy.metric)
    guaranteed, _ = _predicate_facts(ctx, atoms=lambda expression, necessary=True: _atoms(ctx.plan, expression, necessary=necessary))
    def required(expression): return _atoms(ctx.plan, expression) <= guaranteed
    def partitioned(value):
        keys = []
        for expression in value.partition_by:
            origin = _origin(ctx, expression)
            if not origin: return False
            source, name = origin
            if source == policy.metric.source and name in layout.mapping: keys.append(layout.mapping[name])
            elif source == layout.entity and name in layout.entity_keys: keys.append(name)
            else: return False
        return len(keys) == len(layout.entity_keys) and set(keys) == set(layout.entity_keys)
    reachable = ancestors(ctx.plan, ctx.plan.output)
    for node in ctx.plan.nodes:
        if node.id not in reachable: continue
        for named in node.expressions:
            lag = named.expression
            if lag.kind != "window" or lag.op != "lag" or len(lag.args) != 1 or not partitioned(lag) or not lag.order_by:
                continue
            metric_id = column_identity(ctx.plan, lag.args[0].ref, lag.args[0].name) if lag.args[0].kind == "column" else None
            for aggregate, period in periods:
                if not metric_id or metric_id[0] != aggregate:
                    continue
                order = lag.order_by[0]
                if order.descending or order.expression.kind != "column" or column_identity(ctx.plan, order.expression.ref, order.expression.name) != (aggregate, period):
                    continue
                indexed = {n.id: n for n in ctx.plan.nodes}
                aggregation = indexed[aggregate]
                metric = next((e.expression for e in aggregation.expressions if e.name == metric_id[1]), None)
                if not metric or metric.kind != "aggregate" or metric.op != policy.metric.operator or metric.distinct != policy.metric.distinct or len(metric.args) != 1 or _origin(ctx, metric.args[0]) != (policy.metric.source, policy.metric.column):
                    continue
                # The declared metric's history cannot be silently restricted
                # before period aggregation. Undated records have no recorded
                # calendar period; other scopes need their own explicit proof.
                clean_scope = True
                for source_id in ancestors(ctx.plan, aggregation.inputs[0]):
                    operation = indexed[source_id]
                    if (operation.kind not in {"source", "filter", "project", "output", "join"}
                            or operation.limit is not None or operation.duplicates != "preserve"
                            or any(e.kind in {"aggregate", "window"} for named in operation.expressions for e in named.expression.walk())):
                        clean_scope = False
                        break
                    if operation.predicate and operation.kind != "join":
                        p = operation.predicate
                        if p.op != "is_not_null" or len(p.args) != 1 or _origin(ctx, p.args[0]) != (policy.metric.source, layout.date_column):
                            clean_scope = False
                            break
                    if operation.kind == "join":
                        def equality_only(value):
                            return bool(value and (value.op == "eq" and len(value.args) == 2 and all(a.kind == "column" for a in value.args)
                                or value.op == "and" and value.args and all(equality_only(a) for a in value.args)))
                        if not equality_only(operation.predicate): clean_scope = False
                if not clean_scope:
                    continue
                rownums = [e for e in node.expressions if e.expression.kind == "window" and e.expression.op == "row_number"
                           and partitioned(e.expression) and e.expression.order_by
                           and e.expression.order_by[0].descending
                           and e.expression.order_by[0].expression.kind == "column"
                           and column_identity(ctx.plan, e.expression.order_by[0].expression.ref, e.expression.order_by[0].expression.name) == (aggregate, period)]
                if not any(required(E(kind="binary", op=op, args=[col(node.id, e.name), literal(bound)]))
                           for e in rownums for op, bound in (("eq", 1), ("le", 1), ("lt", 2))):
                    continue
                if not required(E(kind="binary", op=policy.comparison, args=[col(*metric_id), col(node.id, named.name)])):
                    continue
                if policy.adjacent:
                    previous_dates = [e for e in node.expressions if e.expression.kind == "window" and e.expression.op == "lag"
                        and len(e.expression.args) == 1 and e.expression.args[0].kind == "column"
                        and column_identity(ctx.plan, e.expression.args[0].ref, e.expression.args[0].name) == (aggregate, period)
                        and e.expression.partition_by == lag.partition_by and e.expression.order_by == lag.order_by]
                    if not any(required(E(kind="binary", op="eq", args=[period_ordinal(col(aggregate, period), policy.unit),
                        E(kind="binary", op="add", args=[period_ordinal(col(node.id, e.name), policy.unit), literal(1)])])) for e in previous_dates):
                        continue
                return
    yield Diagnostic(constraint="time_window", status=Status.INVALID,
        reason="The verified recorded-period comparison is absent from the executable graph",
        evidence=["Definition: " + policy.definition, "Required period: calendar " + policy.unit],
        repair="Aggregate the bound metric by entity and calendar period; compare its dated per-entity LAG, select the latest recorded period, and preserve any required calendar adjacency")
