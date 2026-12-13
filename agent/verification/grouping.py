"""Aggregation invariants and certified grouping keys; no repair occurs here."""


def verify_grouping(ctx, node, fields):
    if set(node.grain) != set(node.group_by) or len(set(node.group_by)) != len(node.group_by):
        ctx.error("grain_consistency", node, "Aggregation grain must equal grouping output aliases",
            repair="Use each projected dimension alias once in both group_by and grain; node identifiers are not grouping fields")
    for output in node.expressions:
        aggregate = any(e.kind == "aggregate" for e in output.expression.walk())
        if output.name in node.group_by and any(e.kind in {"aggregate", "window"} for e in output.expression.walk()):
            ctx.error("grain_consistency", node, "Grouping expression cannot contain aggregates or windows")
        if output.name not in node.group_by and not aggregate:
            ctx.error("grain_consistency", node, "Nonaggregated output is absent from grouping")
        if aggregate and output.expression.kind != "aggregate":
            ctx.error("grain_consistency", node, "Derived aggregate expressions require a separate derive node")
    if not set(node.group_by) <= fields.keys():
        ctx.error("grain_consistency", node, "Unknown grouping output",
            evidence=["Unknown grouping aliases: " + ", ".join(sorted(set(node.group_by) - fields.keys())),
                      "Projected aliases: " + ", ".join(sorted(fields))],
            repair="Project the required inspected entity/dimension fields and use their output aliases in group_by; do not group by a node ID")
    for order in node.order_by:
        if sum(order.expression == output.expression for output in node.expressions) != 1:
            ctx.error("grain_consistency", node, "Aggregate ordering must match a projected grouping or aggregate expression")
    invalid = any(d.node == node.id for diagnostics in ctx.errors.values() for d in diagnostics)
    return [] if invalid else [frozenset(node.group_by)]


def projected_keys(node, reference, shape, grain=()):
    """Propagate complete keys through exact, unambiguous column projections."""
    aliases = {}
    for named in node.expressions:
        value = named.expression
        if value.kind == "column" and value.ref == reference and value.name in shape.fields:
            aliases.setdefault(value.name, []).append(named.name)
    # One representative per key avoids exponential combinations of duplicate
    # projections; prefer aliases used by the grain being proved.
    mapping = {name: next((alias for alias in names if alias in grain), names[-1]) for name, names in aliases.items()}
    return [frozenset(mapping[name] for name in key) for key in shape.keys if key <= mapping.keys()]
