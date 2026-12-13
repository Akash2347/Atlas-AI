"""Schema-backed alias binding shared by graph construction and repair."""
from agent.reasoning.analytical_ir import col, NamedExpression
from agent.reasoning.graph_builder import ancestors, column_identity


def field_bindings(plan, ctx, references, token):
    """Return all exposed bindings; multiple bindings are never a guess."""
    from agent.reasoning.schema_repairs import canonical_column_name
    direct = [(ref, name) for ref in references
              if (name := canonical_column_name(token, ctx.shapes[ref].fields)) is not None]
    if direct:
        return direct
    reachable = set().union(*(ancestors(plan, ref) for ref in references))
    identities = set()
    for ref in reachable:
        prefix = ref + "."
        name = canonical_column_name(token[len(prefix):] if token.startswith(prefix) else token, ctx.shapes[ref].fields)
        if name is not None:
            identity = column_identity(plan, ref, name)
            if identity is not None:
                identities.add(identity)
    return [(ref, name) for ref in references for name in ctx.shapes[ref].fields
            if column_identity(plan, ref, name) in identities]


def projected_aliases(plan, ctx, node, token):
    """Bind output aliases first, then exact passthrough value identities."""
    from agent.reasoning.schema_repairs import canonical_column_name
    names = [named.name for named in node.expressions]
    alias = canonical_column_name(token, names)
    if alias is not None:
        return [alias] if names.count(alias) == 1 else []
    bindings = field_bindings(plan, ctx, node.inputs, token)
    identities = {column_identity(plan, ref, name) for ref, name in bindings} - {None}
    # Unqualified names shared by distinct inputs cannot select a projection.
    if len(identities) != 1:
        return []
    return [named.name for named in node.expressions if named.expression.kind == "column"
            and named.expression.ref in node.inputs
            and column_identity(plan, named.expression.ref, named.expression.name) in identities]


def normalize_grouping(plan, ctx, *, mutable=None):
    """Repair only uniquely grounded groups/grains, never infer a calculation."""
    from agent.reasoning.schema_repairs import canonical_column_name
    changed = set()
    for node in plan.topological():
        if mutable is not None and node.id not in mutable:
            continue
        if len(node.inputs) != 1:
            continue
        if node.kind == "aggregate":
            mapping, additions = {}, []
            for token in dict.fromkeys(node.group_by + node.grain):
                matches = projected_aliases(plan, ctx, node, token)
                if len(matches) == 1:
                    mapping[token] = matches[0]
                    continue
                # Only group_by demands a missing projection; grain alone
                # cannot introduce an additional analytical dimension.
                if matches or token not in node.group_by:
                    continue
                bindings = field_bindings(plan, ctx, node.inputs, token)
                if len(bindings) != 1:
                    continue
                ref, name = bindings[0]
                qualified = any(token.startswith(origin + ".") for origin in ancestors(plan, ref))
                alias = name if qualified else token
                identity = column_identity(plan, ref, name)
                equivalent = [named for named in node.expressions if named.expression.kind == "column"
                    and column_identity(plan, named.expression.ref, named.expression.name) == identity]
                if equivalent or any(named.name == alias for named in node.expressions):
                    continue  # Multiple aliases or a conflicting expression need model repair.
                if not any(named.name == alias for named in additions):
                    additions.append(NamedExpression(name=alias, expression=col(ref, name), requirements=list(node.requirements)))
                mapping[token] = alias
            groups = [mapping.get(name, name) for name in node.group_by]
            projected_names = {e.name for e in node.expressions + additions}
            for token in node.grain:
                alias = mapping.get(token)
                if alias and alias not in groups and alias in projected_names:
                    groups.append(alias)
            output_node = next((n for n in plan.nodes if n.id == plan.output), None)
            if (node.id == getattr(output_node, "id", None) and plan.contract.grain
                    and all(name in projected_names for name in groups)):
                for token in plan.contract.grain:
                    matches = projected_aliases(plan, ctx, node, token)
                    if len(matches) == 1 and matches[0] not in groups and matches[0] in projected_names:
                        groups.append(matches[0])
            groups = list(dict.fromkeys(groups))
            grain = [mapping.get(name, name) for name in node.grain] if node.grain else list(groups)
            if additions or groups != node.group_by or grain != node.grain:
                node.expressions.extend(additions)
                node.group_by, node.grain = groups, grain
                changed.add(node.id)
        elif node.grain:
            grain = []
            for token in node.grain:
                matches = projected_aliases(plan, ctx, node, token) if node.expressions else []
                if not node.expressions:
                    name = canonical_column_name(token, ctx.shapes[node.id].fields)
                    matches = [name] if name is not None else []
                grain.append(matches[0] if len(matches) == 1 else token)
            if grain != node.grain:
                node.grain = grain
                changed.add(node.id)
    output = next(node for node in plan.nodes if node.id == plan.output)
    if mutable is None or output.id in mutable:
        grain = []
        for token in plan.contract.grain:
            name = canonical_column_name(token, ctx.shapes[output.id].fields)
            matches = [name] if name is not None else projected_aliases(plan, ctx, output, token)
            grain.append(matches[0] if len(matches) == 1 else token)
        if grain != plan.contract.grain:
            plan.contract.grain = grain
            changed.add(output.id)
    return changed
