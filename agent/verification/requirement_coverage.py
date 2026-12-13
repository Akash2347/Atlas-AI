"""Executable requirement witnesses and local output-failure evidence."""
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.verification.constraint_registry import Diagnostic, Status


def missing_field_diagnostic(ctx, name, *, constraint="output_contract", requirement=None):
    indexed = {n.id: n for n in ctx.plan.nodes}
    node = indexed[ctx.plan.output]
    while len(node.inputs) == 1 and not node.expressions and node.kind in {"sort", "limit", "filter", "compare", "output"}:
        node = indexed[node.inputs[0]]
    inputs = {dep: sorted(ctx.shapes[dep].fields) for dep in node.inputs}
    return Diagnostic(constraint=constraint, status=Status.INVALID, node=node.id, requirement=requirement,
        reason="Required output field is unavailable: " + name,
        evidence=["Required field: " + name, "Final output: " + ctx.plan.output,
                  "Available final fields: " + repr(sorted(ctx.shapes[ctx.plan.output].fields)),
                  "Blocking operation: " + node.id + " (" + node.kind + ")",
                  "Immediate input columns: " + repr(inputs), "Declared grouping: " + repr(node.group_by)],
        repair="Restore the explicitly required field through valid immediate inputs and aliases. If aggregation destroyed it, repair the declared grouping/projection stage; never join raw rows back to a global metric or invent a field")


def witnesses(ctx, requirement, outputs):
    """Check operation semantics independently of redundant requirement tags."""
    indexed = {n.id: n for n in ctx.plan.nodes}
    reachable = ancestors(ctx.plan, ctx.plan.output)
    value_nodes, visited = set(), set()

    def trace(key, name):
        if (key, name) in visited or name not in ctx.shapes[key].fields:
            return
        visited.add((key, name))
        node = indexed[key]
        value_nodes.add(key)
        named = next((e for e in node.expressions if e.name == name), None)
        if named:
            for value in named.expression.walk():
                if value.kind == "column" and value.ref in node.inputs:
                    trace(value.ref, value.name)
        elif len(node.inputs) == 1 and not node.expressions:
            trace(node.inputs[0], name)

    for name in outputs:
        trace(ctx.plan.output, name)
    associated = {n.id for n in ctx.plan.nodes if requirement.id in n.requirements
                  or any(requirement.id in e.requirements for e in n.expressions)} & reachable
    operations = [indexed[key] for key in (value_nodes if outputs else reachable)]
    kind = requirement.kind
    if kind == "time":
        # Temporal intent includes ordering, grouping and calculations as well
        # as predicates. Exact requested boundaries are checked independently.
        def dated(expression):
            return any(value.kind == "date" or value.kind == "column" and value.ref in ctx.shapes
                and ctx.shapes[value.ref].fields.get(value.name)
                and ctx.shapes[value.ref].fields[value.name].dtype in {"date", "datetime", "time"}
                for value in expression.walk())
        return any(dated(value) for n in operations for value in
            ([n.predicate] if n.predicate else []) + [o.expression for o in n.order_by]
            + [e.expression for e in n.expressions]) or any(
                ctx.shapes[ctx.plan.output].fields[name].dtype in {"date", "datetime", "time"} for name in outputs)
    if kind in {"filter", "comparison"}:
        from agent.compilation.operator_registry import COMPARISONS
        return any(n.kind in {"filter", "compare"} and n.predicate and any(
            value.op in COMPARISONS and any(a.kind == "column" for arg in value.args for a in arg.walk())
            for value in n.predicate.walk()) for n in operations)
    if kind == "ranking":
        from agent.reasoning.question_operations import final_order
        return bool(final_order(ctx.plan)) or any(value.kind == "window" and value.op in {"rank", "dense_rank", "row_number"}
            for n in operations for e in n.expressions for value in e.expression.walk())
    if kind in {"metric", "dimension", "calculation"}:
        values = []
        for key, name in visited:
            node = indexed[key]
            named = next((e for e in node.expressions if e.name == name), None)
            if named:
                values.append((node, named))
        if not outputs:
            values = [(n, e) for n in operations if n.id in associated for e in n.expressions]
        if kind == "dimension":
            def dimension(name):
                origin = column_identity(ctx.plan, ctx.plan.output, name)
                node = indexed.get(origin[0]) if origin else None
                if node and node.kind == "source":
                    return name in ctx.shapes[ctx.plan.output].fields
                named = next((e for e in node.expressions if e.name == origin[1]), None) if node else None
                return bool(named and named.expression.kind != "literal" and not any(e.kind in {"aggregate", "window"} for e in named.expression.walk())
                            and (named.name in getattr(node, "group_by", []) or node.kind != "aggregate")
                            and name in ctx.shapes[ctx.plan.output].fields)
            return all(dimension(name) for name in outputs) if outputs else any(
                e.name in getattr(n, "group_by", []) and not any(v.kind in {"aggregate", "window"} for v in e.expression.walk())
                for n, e in values)
        if kind == "calculation":
            return any(e.expression.kind not in {"column", "literal"} for n, e in values)
        # A metric can be a raw numeric measure, an aggregate or a derived value;
        # its formula/grain is separately checked against question/schema evidence.
        return any(ctx.shapes[key].fields[name].dtype in {"integer", "number"}
                   and (indexed[key].kind == "source" or any(e.name == name and e.expression.kind != "literal" for e in indexed[key].expressions))
                   for key, name in visited) if outputs else any(e.expression.kind != "literal" for n, e in values)
    return bool(value_nodes or associated)
