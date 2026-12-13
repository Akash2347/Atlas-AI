"""Metadata-proved label enrichment, separate from business interpretation."""
from copy import deepcopy
from dataclasses import replace
from datetime import date
from itertools import product
import re


def _metric_label(name):
    from agent.verification.question_constraints import _words
    return frozenset(_words(name)) - {"total", "sum", "mean", "average", "avg"}


def canonical_column_name(name, fields):
    """Resolve only unique spelling/case/separator variants of one identity."""
    if name in fields:
        return name
    tokens = lambda text: tuple(re.findall(r"[^\W_]+", text.casefold()))
    matches = [field for field in fields if tokens(field) == tokens(name)]
    return matches[0] if len(matches) == 1 else None


def lookup_column_maps(schema, source, target, required, *, include_identity=True):
    relations = []
    if source.kind == target.kind == "sql" and source.source_id == target.source_id:
        db = schema["sql"]["databases"][source.source_id]
        for relationship in db.get("relationships") or []:
            left = (relationship["from_table"], relationship.get("from_columns") or [])
            right = (relationship["to_table"], relationship.get("to_columns") or [])
            for origin, destination in ((left, right), (right, left)):
                if origin[0] == source.table and destination[0] == target.table:
                    relations.append((origin[1], destination[1]))
    address = lambda ref: (ref.kind, ref.source_id, ref.table)
    for relationship in schema.get("verified_relationships", []):
        for left, right in ((relationship["left"], relationship["right"]), (relationship["right"], relationship["left"])):
            if (tuple(left["source"][key] for key in ("kind", "source_id", "table")) == address(source)
                    and tuple(right["source"][key] for key in ("kind", "source_id", "table")) == address(target)):
                relations.append((left["columns"], right["columns"]))
    mappings = [{}] if include_identity else []
    for left, right in relations:
        if left and len(left) == len(right) and set(left) <= required:
            mapping = {a: b for a, b in zip(left, right) if not include_identity or a != b}
            if mapping not in mappings:
                mappings.append(mapping)
    return mappings


def enrich_requested_output(plan, schema, ctx, *, owners=None, metric_label_owners=None):
    """Recover missing contract labels via one complete unique-key relationship.

    LEFT enrichment preserves the existing row multiset and NULLs. No formula,
    aggregation, filter, relationship or requested output is guessed.
    """
    from agent.reasoning.analytical_ir import Node, NamedExpression, Expression, col
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.reasoning.graph_builder import column_identity
    from agent.reasoning.question_operations import final_order, preserved_winner_order
    from agent.runtime.execution_budget import active_budget
    from agent.verification.plan_verifier import verify_plan, _relationship_evidence, _join_pairs, type_family
    from agent.verification.result_verifier import complete_row_limit
    left = plan.output
    shape = ctx.shapes[left]
    missing = {f.name for f in plan.contract.fields} - shape.fields.keys()
    if not missing:
        return set()
    indexed = {n.id: n for n in plan.nodes}
    origins = []
    for name in shape.fields:
        identity = column_identity(plan, left, name)
        source = indexed.get(identity[0]) if identity else None
        if source and source.kind == "source":
            origins.append((name, source.source, identity[1]))
    candidates = []
    requirements = {r.id: r for r in plan.requirements}
    metric_labels = {f.name for f in plan.contract.fields if f.name in missing
                     and any(requirements[r].kind == "metric" for r in f.requirements if r in requirements)}
    if any(requirements[r].kind == "calculation" or requirements[r].kind == "metric"
           and (owners is None and not metric_label_owners or f.dtype not in {"string", "unknown"}) for f in plan.contract.fields
           if f.name in missing for r in f.requirements if r in requirements):
        return set()  # Missing calculations cannot become guessed stored values.
    # A metric requirement may also cover its displayed entity label. An
    # explicit, inspected string-column reference from enrich_input_labels
    # establishes that label independently of the requirement's classification.
    for owner, metadata in source_catalog(schema):
        if owners is not None and owner not in owners:
            continue
        if metric_labels and owners is None and owner not in metric_label_owners:
            continue
        if not missing <= (metadata.get("columns") or {}).keys():
            continue
        keys = verified_keys(metadata)
        identifiers = {column for key in keys for column in key}
        def label(name):
            info = metadata["columns"][name]
            return type_family(info.get("type") if isinstance(info, dict) else info) == "string" or name in identifiers
        if not all(label(name) for name in missing):
            continue
        options = {}
        for name, origin, column in origins:
            if origin.kind == "sql" and (owner.kind != "sql" or owner.source_id != origin.source_id):
                continue
            available = {c for _, source, c in origins if source == origin}
            for mapping in lookup_column_maps(schema, origin, owner, available):
                options.setdefault(mapping.get(column, column), set()).add(name)
        for key in keys:
            if all(options.get(column) for column in key):
                for fields in product(*(sorted(options[column]) for column in key)):
                    item = (owner, tuple(zip(fields, key)))
                    if item not in candidates:
                        candidates.append(item)
    budget = active_budget.get()
    if not candidates or len(candidates) > (budget.max_active_candidates if budget else 3):
        return set()  # An incomplete search cannot establish unique ownership.
    matches = []
    for owner, bindings in candidates:
        if budget:
            budget.check()
        probe = deepcopy(plan)
        source = next((n for n in probe.nodes if n.source == owner), None)
        if source is None:
            identifier = "output_source"
            while any(n.id == identifier for n in probe.nodes): identifier += "_"
            source = Node(id=identifier, kind="source", source=owner)
            probe.nodes.append(source)
        predicate = None
        for field, key in bindings:
            equality = Expression(kind="binary", op="eq", args=[col(left, field), col(source.id, key)])
            predicate = equality if predicate is None else Expression(kind="binary", op="and", args=[predicate, equality])
        identifier = "enriched_output"
        while any(n.id == identifier for n in probe.nodes): identifier += "_"
        join = Node(id=identifier, kind="join", inputs=[left, source.id], join_type="left", predicate=predicate,
            requirements=sorted({r for f in plan.contract.fields for r in f.requirements}),
            expressions=[NamedExpression(name=f.name, expression=col(left if f.name in shape.fields else source.id, f.name), requirements=list(f.requirements)) for f in plan.contract.fields])
        # Retain visible ordering through the unique lookup. A hidden metric is
        # acceptable only for an already proven single-row winner.
        orderable = True
        for order in final_order(plan):
            rewritten = order.model_copy(deep=True)
            for value in rewritten.expression.walk():
                if value.kind != "column": continue
                identity = column_identity(plan, value.ref, value.name)
                fields = [name for name in shape.fields if column_identity(plan, left, name) == identity]
                if not fields:
                    orderable = False
                    break
                value.ref, value.name = left, value.name if value.name in fields else sorted(fields)[0]
            join.order_by.append(rewritten)
        if not orderable:
            if not preserved_winner_order(ctx): continue
            join.order_by = []
        probe.nodes.append(join)
        probe.output = join.id
        _, proof = verify_plan(probe, schema)
        if _relationship_evidence(proof, join, _join_pairs(join.predicate)):
            if (owner, bindings) not in [m[:2] for m in matches]:
                matches.append((owner, bindings, source, join))
    if len(matches) != 1:
        return set()
    _, _, source, join = matches[0]
    changed = {join.id}
    if source.id not in indexed:
        plan.nodes.append(source)
        changed.add(source.id)
    maximum = complete_row_limit(plan)
    plan.nodes.append(join)
    plan.output = join.id
    if maximum is not None and plan.contract.max_rows is None:
        plan.contract.max_rows = maximum  # Verified bound; does not add a LIMIT.
    return changed


def lift_source_projections(plan, schema):
    """Represent supplied column declarations as explicit bag projections.

    Carry raw fields explicitly referenced by consumers. DISTINCT paths are
    excluded because widening their input columns can change multiplicity.
    """
    from agent.reasoning.analytical_ir import Node, NamedExpression, col
    if any(n.duplicates != "preserve" for n in plan.nodes):
        return set()
    changed = set()
    for source in list(plan.nodes):
        if (source.kind != "source" or not source.expressions or source.inputs or source.predicate
                or source.group_by or source.limit or source.order_by or source.nulls != "preserve" or source.missing != "preserve"):
            continue
        metadata = (schema.get("sql", {}).get("databases", {}).get(source.source.source_id, {}).get("tables", {}).get(source.source.table, {})
                    if source.source.kind == "sql" else schema.get("excel", {}).get(source.source.source_id, {}))
        columns = metadata.get("columns", {})
        if not all(e.expression.kind == "column" and e.expression.ref == source.id and e.expression.name in columns for e in source.expressions):
            continue
        if len({e.name for e in source.expressions}) != len(source.expressions):
            continue
        references = []
        for consumer in plan.nodes:
            if consumer.id == source.id: continue
            values = [e.expression for e in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by]
            references.extend((consumer, value) for expression in values for value in expression.walk()
                              if value.kind == "column" and value.ref == source.id)
        expressions = deepcopy(source.expressions)
        declared = {e.name for e in expressions}
        for name in sorted({value.name for _, value in references} - declared):
            if name in columns:
                expressions.append(NamedExpression(name=name, expression=col(source.id, name)))
        identifier = "source_projection_" + source.id
        while any(n.id == identifier for n in plan.nodes): identifier += "_"
        projected = Node(id=identifier, kind="project", inputs=[source.id], expressions=expressions, requirements=list(source.requirements))
        for consumer in plan.nodes:
            if consumer.id != source.id:
                consumer.inputs = [identifier if dep == source.id else dep for dep in consumer.inputs]
        for consumer, value in references:
            value.ref = identifier
            changed.add(consumer.id)
        source.expressions = []
        plan.nodes.append(projected)
        if plan.output == source.id: plan.output = identifier
        changed.update({source.id, identifier})
    return changed


def restore_declared_output_columns(plan, ctx, *, mutable=None):
    """Carry declared output/input fields through unary bag-projection tails."""
    from agent.reasoning.analytical_ir import NamedExpression, col
    indexed = {n.id: n for n in plan.nodes}
    changed = set()
    requested = [(plan.output, field.name, field.requirements) for field in plan.contract.fields]
    for consumer in plan.nodes:
        values = [e.expression for e in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by]
        requested.extend((value.ref, value.name, consumer.requirements) for expression in values for value in expression.walk()
                         if value.kind == "column" and value.ref in indexed)
    for current, name, requirements in requested:
        tail = []
        while name not in ctx.shapes[current].fields:
            node = indexed[current]
            if mutable is not None and node.id not in mutable:
                break
            if node.kind not in {"project", "output", "sort", "filter", "limit"} or len(node.inputs) != 1 or node.duplicates != "preserve":
                break
            tail.append(node)
            current = node.inputs[0]
        else:
            if ctx.shapes[current].fields[name].dtype == "unknown":
                continue
            for node in reversed(tail):
                if node.expressions and not any(e.name == name for e in node.expressions):
                    node.expressions.append(NamedExpression(name=name, expression=col(node.inputs[0], name), requirements=list(requirements)))
                    changed.add(node.id)
    return changed


def materialize_contract_projection(plan, ctx):
    """Project only available, uniquely bound output identities in contract order."""
    from agent.reasoning.analytical_ir import Node, NamedExpression, col
    fields = ctx.shapes[plan.output].fields
    bindings = {}
    for field in plan.contract.fields:
        binding = canonical_column_name(field.name, fields)
        if binding is None:
            return set()
        bindings[field.name] = binding
    if len(bindings) != len(plan.contract.fields):
        return set()  # Duplicate contract aliases must fail verification.
    extra = fields.keys() - set(bindings.values())
    if extra.intersection(name for requirement in plan.requirements for name in requirement.outputs):
        return set()  # Do not drop another explicitly required output.
    if not extra and all(name == binding for name, binding in bindings.items()):
        return set()
    if len(plan.nodes) >= 96:
        return set()  # Verification reports the unfulfilled contract at capacity.
    identifier = "contract_output"
    while any(n.id == identifier for n in plan.nodes): identifier += "_"
    plan.nodes.append(Node(id=identifier, kind="project", inputs=[plan.output],
        requirements=sorted({req for field in plan.contract.fields for req in field.requirements}),
        expressions=[NamedExpression(name=field.name, expression=col(plan.output, bindings[field.name]),
            requirements=list(field.requirements)) for field in plan.contract.fields]))
    plan.output = identifier
    for requirement in plan.requirements:
        declared = {field.name for field in plan.contract.fields if requirement.id in field.requirements}
        renamed = {}
        for name in requirement.outputs:
            aliases = [alias for alias, binding in bindings.items() if binding == name and alias in declared]
            if name not in bindings and len(aliases) == 1:
                renamed[name] = aliases[0]
        requirement.outputs = [renamed.get(name, name) for name in requirement.outputs]
    return {identifier}


def repair_join_key_projections(plan, schema, question):
    """Correct a join predicate mistakenly emitted as a named entity key.

    This is limited to INNER equality joins and schema-certified entity key
    components. An explicitly Boolean output keeps its original meaning.
    """
    from agent.reasoning.graph_builder import column_identity
    from agent.reasoning.question_operations import selection_facts
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.verification.entity_grain import ranking_entities, requested_entity_sources
    from agent.verification.plan_verifier import _join_pairs
    targets = [(source, metadata) for _, source, metadata in ranking_entities(schema, selection_facts(question, schema))]
    targets += [entry for entry in requested_entity_sources(schema, question) if entry not in targets]
    if len(targets) != 1:
        return set()
    target, metadata = targets[0]
    keys = {column for key in verified_keys(metadata) for column in key}
    indexed = {n.id: n for n in plan.nodes}
    booleans = {field.name for field in plan.contract.fields if field.dtype == "boolean"}
    changed = set()
    for node in plan.nodes:
        if node.kind != "join" or node.join_type != "inner":
            continue
        pairs = {frozenset((left.model_dump_json(), right.model_dump_json())) for left, right in _join_pairs(node.predicate)}
        for named in node.expressions:
            value = named.expression
            if (value.kind != "binary" or value.op != "eq" or len(value.args) != 2 or named.name in booleans
                    or not all(a.kind == "column" for a in value.args)
                    or named.name not in {a.name for a in value.args}
                    or frozenset(a.model_dump_json() for a in value.args) not in pairs):
                continue
            candidates = []
            for operand in value.args:
                identity = column_identity(plan, operand.ref, operand.name)
                origin = indexed.get(identity[0]) if identity else None
                if origin and origin.source == target and identity[1] in keys:
                    candidates.append(operand)
            if candidates:
                named.expression = deepcopy(sorted(candidates, key=lambda c: (c.ref, c.name))[0])
                changed.add(node.id)
    return changed


def restore_requested_group_contract(plan, ctx, question):
    """Expose an already projected grouping label explicitly requested by name."""
    from agent.reasoning.analytical_ir import OutputField
    from agent.reasoning.deterministic_planner import identifier_pattern
    from agent.reasoning.graph_builder import column_identity
    declared = {field.name for field in plan.contract.fields}
    output = ctx.shapes[plan.output]
    changed = set()
    for node in plan.nodes:
        if node.kind != "aggregate":
            continue
        for named in node.expressions:
            if named.name not in node.group_by or named.name in declared or named.expression.kind != "column":
                continue
            identity = column_identity(plan, node.id, named.name)
            if (named.name not in output.fields or output.fields[named.name].dtype == "unknown"
                    or column_identity(plan, plan.output, named.name) != identity):
                continue
            names = {named.name, named.expression.name}
            if not any(re.search(r"\b(?:per|(?:in|for)\s+(?:each|every)|group(?:ed)?\s+by)\s+"
                                 + identifier_pattern(name) + r"(?=$|\W)", question, re.I) for name in names):
                continue
            info = output.fields[named.name]
            plan.contract.fields.append(OutputField(name=named.name, dtype=info.dtype, nullable=info.nullable,
                                                     requirements=list(named.requirements or node.requirements)))
            declared.add(named.name)
            changed.add(plan.output)
    return changed


def normalize_grouping_dependencies(plan, ctx, *, sources=None, mutable=None):
    """Remove dependency tokens only when all explicit grouping aliases remain."""
    from agent.reasoning.graph_builder import ancestors
    changed = set()
    for node in plan.nodes:
        if mutable is not None and node.id not in mutable:
            continue
        if node.kind != "aggregate" or len(node.inputs) != 1:
            continue
        fields = ctx.shapes[node.inputs[0]].fields
        aliases = {e.name for e in node.expressions}
        dependencies = ancestors(plan, node.inputs[0])
        upstream = [n for n in plan.nodes if n.id in dependencies]
        available = {name for key in dependencies for name in ctx.shapes[key].fields}
        if sources:
            dependencies.update(key for key, source in sources.items()
                                if any(n.source and source == n.source.model_dump(mode="json") for n in upstream))
        accidental = set(node.group_by).intersection(dependencies) - aliases - fields.keys() - available
        dimensions = {e.name for e in node.expressions if not any(v.kind == "aggregate" for v in e.expression.walk())}
        remaining = [name for name in node.group_by if name not in accidental]
        if accidental and remaining and set(remaining) == dimensions:
            node.group_by = remaining
            node.grain = [name for name in node.grain if name not in accidental]
            changed.add(node.id)
    return changed


def normalize_group_references(plan, schema, question=""):
    """Translate explicit qualified grouping references to typed projections.

    A missing input field can only be carried from one inspected ancestor;
    DISTINCT and ambiguous bindings cannot be widened safely.
    """
    from agent.reasoning.analytical_ir import NamedExpression, col
    from agent.reasoning.graph_builder import ancestors
    from agent.reasoning.deterministic_planner import identifier_pattern
    from agent.reasoning.question_operations import ranked_dimensions
    from agent.verification.plan_verifier import verify_plan
    _, ctx = verify_plan(plan, schema)
    indexed = {n.id: n for n in plan.nodes}
    changed = normalize_grouping_dependencies(plan, ctx)
    for node in plan.nodes:
        if node.kind != "aggregate" or len(node.inputs) != 1:
            continue
        aliases = {e.name for e in node.expressions}
        reachable = ancestors(plan, node.inputs[0])
        if any(indexed[identifier].duplicates != "preserve" for identifier in reachable):
            continue
        for _, source, name, _ in ranked_dimensions(question, schema):
            if name not in node.group_by or name in aliases:
                continue
            owners = [ref for ref in reachable if indexed[ref].source == source]
            if len(owners) == 1:
                node.expressions.append(NamedExpression(name=name, expression=col(owners[0], name), requirements=list(node.requirements)))
                aliases.add(name)
                changed.add(node.id)
        if (node.group_by and set(node.group_by) <= reachable and not set(node.group_by) <= aliases
                and node.grain and len(set(node.grain)) == len(node.grain)
                and set(node.grain) <= {field.name for field in plan.contract.fields}):
            bindings = {}
            for name in node.grain:
                if not re.search(identifier_pattern(name), question, re.I):
                    break
                candidates = {ref for ref in node.group_by if name in ctx.shapes[ref].fields
                              and ctx.shapes[ref].fields[name].dtype != "unknown"}
                existing = next((e for e in node.expressions if e.name == name), None)
                if len(candidates) != 1 or existing and (existing.expression.kind != "column"
                        or existing.expression.ref not in candidates or existing.expression.name != name):
                    break
                bindings[name] = next(iter(candidates))
            else:
                for name, ref in bindings.items():
                    if name not in aliases:
                        node.expressions.append(NamedExpression(name=name, expression=col(ref, name), requirements=list(node.requirements)))
                        aliases.add(name)
                node.group_by = list(node.grain)
                changed.add(node.id)
        for token in list(node.group_by):
            if token in aliases or "." not in token:
                continue
            reference, name = token.split(".", 1)
            if reference not in reachable or name in aliases or not name:
                continue
            shape = ctx.shapes[reference]
            origin = reference if name in shape.fields and shape.fields[name].dtype != "unknown" else None
            if origin is None and reference == node.inputs[0]:
                candidates = [identifier for identifier in reachable if indexed[identifier].kind == "source"
                    and name in ctx.shapes[identifier].fields and ctx.shapes[identifier].fields[name].dtype != "unknown"]
                if len(candidates) == 1:
                    origin = candidates[0]
            if origin is None:
                continue
            node.expressions.append(NamedExpression(name=name, expression=col(origin, name), requirements=list(node.requirements)))
            node.group_by = [name if value == token else value for value in node.group_by]
            node.grain = [name if value == token else value for value in node.grain]
            aliases.add(name)
            changed.add(node.id)
    return changed


def repair_group_node_identifiers(plan, schema, question):
    """Resolve entity-node grouping to inspected keys, or remove a redundant token."""
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.entity_grain import ranking_entities, verify_entity_grain
    from agent.verification.plan_verifier import verify_plan
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.reasoning.analytical_ir import NamedExpression, col
    from agent.reasoning.graph_builder import ancestors, column_identity
    targets = [(s, m) for _, s, m in ranking_entities(schema, selection_facts(question, schema))]
    if len(targets) != 1:
        return set()
    changed = set()
    indexed = {node.id: node for node in plan.nodes}
    _, context = verify_plan(plan, schema)
    for node in plan.nodes:
        if node.kind != "aggregate": continue
        aliases = {e.name for e in node.expressions}
        # A source-node token names the requested entity, not a SQL grouping
        # column. Lower it only through a complete inspected key already present
        # at the immediate input; never fetch a similarly named sibling field.
        source_tokens = [name for name in node.group_by if name not in aliases
                         and name in indexed and indexed[name].source == targets[0][0]]
        if len(source_tokens) == 1 and len(node.inputs) == 1:
            origin = source_tokens[0]
            incoming = context.shapes[node.inputs[0]]
            if origin in ancestors(plan, node.inputs[0]):
                for key in verified_keys(targets[0][1]):
                    bindings = {column: [name for name, info in incoming.fields.items()
                        if not info.nullable and column_identity(plan, node.inputs[0], name) == (origin, column)] for column in key}
                    if not all(len(names) == 1 for names in bindings.values()):
                        continue
                    names = [bindings[column][0] for column in key]
                    if any(name in aliases and not any(e.name == name and e.expression == col(node.inputs[0], name)
                                                      for e in node.expressions) for name in names):
                        continue
                    probe = deepcopy(plan)
                    candidate = next(n for n in probe.nodes if n.id == node.id)
                    candidate.expressions.extend(NamedExpression(name=name, expression=col(node.inputs[0], name),
                        requirements=list(node.requirements)) for name in names if name not in aliases)
                    candidate.group_by = [alias for name in node.group_by for alias in (names if name == origin else [name])]
                    candidate.grain = list(candidate.group_by)
                    _, proof = verify_plan(probe, schema)
                    if not list(verify_entity_grain(replace(proof, plan=probe.model_copy(update={"output": node.id})), targets)):
                        node.expressions, node.group_by, node.grain = candidate.expressions, candidate.group_by, candidate.grain
                        changed.add(node.id)
                        break
        aliases = {e.name for e in node.expressions}
        accidental = set(node.group_by).intersection(node.inputs) - aliases
        remaining = [name for name in node.group_by if name not in accidental]
        dimensions = {e.name for e in node.expressions if e.expression.kind == "column"}
        if not accidental or not remaining or set(remaining) != dimensions:
            continue
        probe = deepcopy(plan)
        candidate = next(n for n in probe.nodes if n.id == node.id)
        candidate.group_by = remaining
        candidate.grain = [name for name in candidate.grain if name not in accidental]
        _, proof = verify_plan(probe, schema)
        if not list(verify_entity_grain(replace(proof, plan=probe.model_copy(update={"output": node.id})), targets)):
            node.group_by, node.grain = candidate.group_by, candidate.grain
            changed.add(node.id)
    return changed


def complete_bare_join_key(plan, schema):
    """Complete a bare key predicate only from one inspected direct SQL FK.

    Existing boolean predicates, alternate relationships and non-source logical
    inputs retain their full verification/repair path.
    """
    from agent.reasoning.analytical_ir import Expression, col
    indexed = {n.id: n for n in plan.nodes}
    changed = set()
    for join in plan.nodes:
        value = join.predicate
        if join.kind != "join" or len(join.inputs) != 2 or value is None or value.kind != "column" or value.ref not in join.inputs:
            continue
        left, right = (indexed[identifier] for identifier in join.inputs)
        if (left.kind != "source" or right.kind != "source" or left.source.kind != "sql"
                or right.source.kind != "sql" or left.source.source_id != right.source.source_id):
            continue
        database = schema.get("sql", {}).get("databases", {}).get(left.source.source_id, {})
        predicates = {}
        for relation in database.get("relationships", []):
            for origin, target in ((left, right), (right, left)):
                if relation["from_table"] != origin.source.table or relation["to_table"] != target.source.table:
                    continue
                columns, keys = relation.get("from_columns", []), relation.get("to_columns", [])
                if not columns or len(columns) != len(keys):
                    continue
                pairs = list(zip(columns, keys))
                if not any((value.ref, value.name) in {(origin.id, column), (target.id, key)} for column, key in pairs):
                    continue
                predicate = None
                for column, key in pairs:
                    equality = Expression(kind="binary", op="eq", args=[col(origin.id, column), col(target.id, key)])
                    predicate = equality if predicate is None else Expression(kind="binary", op="and", args=[predicate, equality])
                predicates.setdefault(predicate.model_dump_json(), predicate)
        if len(predicates) == 1:
            join.predicate = next(iter(predicates.values()))
            changed.add(join.id)
    # Aggregated fragments have no physical source declaration. Their complete
    # unique keys and identical field lineage can establish the equality too.
    from agent.verification.plan_verifier import verify_plan, _relationship_evidence, _join_pairs
    _, context = verify_plan(plan, schema)
    for join in plan.nodes:
        value = join.predicate
        if (join.kind != "join" or len(join.inputs) != 2 or value is None or value.kind != "column"
                or value.ref not in join.inputs or value.name not in context.shapes[value.ref].fields):
            continue
        predicates = {}
        for origin, target in (join.inputs, list(reversed(join.inputs))):
            for key in context.shapes[origin].keys:
                if not key: continue
                pairs = []
                for name in sorted(key):
                    provenance = context.shapes[origin].fields[name].provenance
                    matches = [other for other, info in context.shapes[target].fields.items()
                               if provenance and info.provenance == provenance]
                    if len(matches) != 1: break
                    pairs.append((col(origin, name), col(target, matches[0])))
                else:
                    if not any(value == field for pair in pairs for field in pair): continue
                    predicate = None
                    for a, b in pairs:
                        equality = Expression(kind="binary", op="eq", args=[a, b])
                        predicate = equality if predicate is None else Expression(kind="binary", op="and", args=[predicate, equality])
                    if _relationship_evidence(context, join, _join_pairs(predicate)):
                        identity = tuple(sorted(tuple(sorted((a.model_dump_json(), b.model_dump_json()))) for a, b in pairs))
                        predicates[identity] = predicate
        if len(predicates) == 1:
            join.predicate = next(iter(predicates.values()))
            changed.add(join.id)
    return changed


def repair_question_comparisons(plan, ctx, question):
    """Ground an existing numeric comparison in its explicitly named field."""
    from agent.verification.question_constraints import _numeric_facts, _token
    from agent.reasoning.deterministic_planner import identifier_pattern
    from agent.reasoning.requirements import source_catalog
    changed = set()
    for match, operator, token in _numeric_facts(question):
        prefix, bindings = question[:match.start()], []
        for source, metadata in source_catalog(ctx.schema):
            for name in metadata.get("columns", {}):
                for field in re.finditer(identifier_pattern(name), prefix, re.I):
                    if re.fullmatch(r"\s*(?:(?:is|are|was|were)\s*)?", prefix[field.end():], re.I):
                        bindings.append((field.end(), len(field[0]), (source.kind, source.source_id, source.table, name)))
        if not bindings: continue
        position = max((end, length) for end, length, _ in bindings)
        origins = {origin for end, length, origin in bindings if (end, length) == position}
        if len(origins) != 1: continue
        origin, = origins
        for node in plan.nodes:
            if node.kind not in {"filter", "compare"} or node.predicate is None: continue
            if any(value.op in {"or", "not"} for value in node.predicate.walk()): continue
            for value in node.predicate.walk():
                if value.op not in {"gt", "ge", "lt", "le", "eq", "ne"} or len(value.args) != 2: continue
                columns = [arg for arg in value.args if arg.kind == "column"]
                constants = [arg for arg in value.args if arg.kind == "literal"]
                if len(columns) != 1 or len(constants) != 1 or _token(constants[0].value) != token: continue
                column, constant = columns[0], constants[0]
                shape = ctx.shapes.get(column.ref)
                info = shape.fields.get(column.name) if shape else None
                if not info or info.dtype not in {"number", "integer"} or info.provenance != {origin}: continue
                if value.op != operator or value.args[0] != column:
                    value.op, value.args = operator, [column, constant]
                    changed.add(node.id)
    return changed


def repair_calendar_predicates(plan, ctx, question):
    """Restore a stated whole-year predicate on one uniquely inspected date."""
    from agent.reasoning.quantitative_semantics import quantitative_context
    from agent.reasoning.deterministic_planner import identifier_pattern
    from agent.reasoning.analytical_ir import Expression as E, col, literal
    facts = quantitative_context(question, ctx.schema)["temporal"]
    if len(facts) != 1 or facts[0]["issue"] or facts[0]["kind"] != "calendar_period" or facts[0]["unit"] != "year":
        return set()
    fact = facts[0]
    start, end = date.fromisoformat(fact["start"]), date.fromisoformat(fact["end"])
    if (start.month, start.day, end.month, end.day) != (1, 1, 1, 1) or end.year != start.year + 1:
        return set()
    candidates = {(node.source.kind, node.source.source_id, node.source.table, name)
        for node in plan.nodes if node.source for name, info in ctx.shapes[node.id].fields.items()
        if info.dtype in {"date", "datetime"}}
    named = {origin for origin in candidates if re.search(identifier_pattern(origin[-1]), question, re.I)}
    candidates = named or candidates
    if len(candidates) != 1: return set()
    origin, = candidates
    changed = set()
    def terms(value):
        return [term for arg in value.args for term in terms(arg)] if value.op == "and" else [value]
    for node in plan.nodes:
        if node.kind not in {"filter", "compare"} or len(node.inputs) != 1 or node.predicate is None:
            continue
        if any(value.op == "or" for value in node.predicate.walk()): continue
        available = [name for name, info in ctx.shapes[node.inputs[0]].fields.items()
                     if info.dtype in {"date", "datetime"} and info.provenance == {origin}]
        if len(available) != 1: continue
        temporal, other = [], []
        for term in terms(node.predicate):
            fields = [value for value in term.walk() if value.kind == "column"]
            origins = [ctx.shapes[value.ref].fields.get(value.name) for value in fields if value.ref in ctx.shapes]
            if fields and len(origins) == len(fields) and all(info and info.provenance == {origin} for info in origins):
                temporal.append(term)
            else: other.append(term)
        if not temporal: continue
        predicate = E(kind="binary", op="eq", args=[E(kind="date", op="date_part", unit="year",
            args=[col(node.inputs[0], available[0])]), literal(start.year)])
        for term in other:
            predicate = E(kind="binary", op="and", args=[term, predicate])
        if predicate != node.predicate:
            node.predicate = predicate
            changed.add(node.id)
    return changed


def materialize_compound_metric(plan, schema, question, resolutions):
    """Place an evidence-bound row formula before an existing aggregate grain."""
    from agent.reasoning.analytical_ir import Expression, NamedExpression, Node, col
    from agent.reasoning.graph_builder import column_identity
    from agent.verification.plan_verifier import verify_plan
    indexed = {node.id: node for node in plan.nodes}
    _, context = verify_plan(plan, schema, question)
    changed = set()

    def metric_match(name, metric):
        return _metric_label(name) == _metric_label(metric["requested_metric"])

    def bind(value, incoming, bindings):
        if value.kind == "column":
            source = bindings.get(value.ref)
            if source is None:
                return None
            address = (source["kind"], source["source_id"], source["table"])
            matches = []
            for name in context.shapes[incoming].fields:
                identity = column_identity(plan, incoming, name)
                if identity is None or identity[1] != value.name:
                    continue
                origin = indexed.get(identity[0])
                if origin and origin.source and (origin.source.kind, origin.source.source_id, origin.source.table) == address:
                    matches.append(name)
            return col(incoming, matches[0]) if len(matches) == 1 else None
        if value.kind == "literal":
            return value.model_copy(deep=True)
        args = [bind(arg, incoming, bindings) for arg in value.args]
        if any(arg is None for arg in args):
            return None
        result = value.model_copy(deep=True)
        result.args = args
        return result

    for consumer in list(plan.topological()):
        if consumer.kind not in {"derive", "project", "output"} or len(consumer.inputs) != 1:
            continue
        aggregate = indexed[consumer.inputs[0]]
        if aggregate.kind != "aggregate" or len(aggregate.inputs) != 1:
            continue
        incoming = aggregate.inputs[0]
        for named in consumer.expressions:
            metric = next((item for item in resolutions if metric_match(named.name, item)), None)
            if metric is None:
                continue
            expected = Expression.model_validate(metric["expression"])
            if expected.kind != "aggregate" or len(expected.args) != 1 or not any(
                    value.op in {"add", "sub", "mul", "div"} for value in expected.args[0].walk()):
                continue
            row_expression = bind(expected.args[0], incoming, metric["source_bindings"])
            if row_expression is None:
                continue
            rebindable = True
            for existing in aggregate.expressions:
                for value in existing.expression.walk():
                    if value.kind != "column":
                        continue
                    if value.ref == incoming and value.name in context.shapes[incoming].fields:
                        continue
                    identity = column_identity(plan, value.ref, value.name)
                    matches = [name for name in context.shapes[incoming].fields
                               if column_identity(plan, incoming, name) == identity]
                    if len(matches) != 1:
                        rebindable = False
                        break
                if not rebindable:
                    break
            if not rebindable:
                continue
            row_alias = "__metric_row_" + metric["id"][-12:]
            value_alias = "__metric_value_" + metric["id"][-12:]
            if row_alias in context.shapes[incoming].fields:
                continue
            derive_id = "metric_rows_" + metric["id"][-12:]
            while derive_id in indexed:
                derive_id += "_"
            passthrough = [NamedExpression(name=name, expression=col(incoming, name))
                           for name in context.shapes[incoming].fields]
            derive = Node(id=derive_id, kind="derive", inputs=[incoming], expressions=passthrough + [
                NamedExpression(name=row_alias, expression=row_expression)])
            position = plan.nodes.index(aggregate)
            plan.nodes.insert(position, derive)
            indexed = {node.id: node for node in plan.nodes}
            for existing in aggregate.expressions:
                for value in existing.expression.walk():
                    if value.kind != "column":
                        continue
                    if value.ref == incoming and value.name in context.shapes[incoming].fields:
                        value.ref = derive_id
                        continue
                    identity = column_identity(plan, incoming, value.name)
                    if identity is None:
                        identity = column_identity(plan, value.ref, value.name)
                    matches = [name for name in context.shapes[incoming].fields
                               if column_identity(plan, incoming, name) == identity]
                    if len(matches) == 1:
                        value.ref, value.name = derive_id, matches[0]
            aggregate.inputs = [derive_id]
            aggregate.expressions.append(NamedExpression(name=value_alias,
                expression=Expression(kind="aggregate", op=expected.op, distinct=expected.distinct,
                                       args=[col(derive_id, row_alias)]),
                requirements=list(named.requirements)))
            named.expression = col(aggregate.id, value_alias)
            changed.update({derive_id, aggregate.id, consumer.id})
            context = verify_plan(plan, schema, question)[1]
    return changed


def restore_resolved_metrics(plan, schema, question):
    """Reconstruct only evidence-bound expressions with existing immediate inputs."""
    from agent.verification.question_constraints import metric_resolution_schema, metric_expression_identity, _words
    from agent.verification.plan_verifier import verify_plan
    from agent.reasoning.analytical_ir import Expression, col
    from agent.reasoning.graph_builder import column_identity, ancestors
    resolution_schema = metric_resolution_schema(question, schema)
    resolutions = resolution_schema.get("metric_resolutions", [])
    if not resolutions: return set()
    changed = forward_ancestor_columns(plan, resolution_schema, question)
    changed.update(materialize_compound_metric(plan, resolution_schema, question, resolutions))
    _, context = verify_plan(plan, schema, question)
    indexed = {node.id: node for node in plan.nodes}
    def bind(expression, metric, node):
        aggregate_owners = set()
        reachable = set().union(*(ancestors(plan, dep) for dep in node.inputs))
        def rewrite(value):
            if value.kind != "literal" and not (node.kind == "aggregate" and value.kind == "aggregate"):
                expected = metric_expression_identity(plan, value, metric["source_bindings"], computed=context.metric_equivalences)
                exposed = [(dep, name) for dep in node.inputs for name in context.shapes[dep].fields
                    if metric_expression_identity(plan, col(dep, name), computed=context.metric_equivalences) == expected]
                if not exposed and value.kind == "aggregate":
                    # Recover a real aggregate output dropped by a projection;
                    # the existing lineage repair carries it to the consumer.
                    exposed = [(dep, named.name) for dep in reachable if indexed[dep].kind == "aggregate"
                        for named in indexed[dep].expressions
                        if metric_expression_identity(plan, col(dep, named.name), computed=context.metric_equivalences) == expected
                        and any(dep in ancestors(plan, immediate) and all(
                            indexed[key].kind in {"project", "derive", "output", "filter", "sort", "limit"}
                            and indexed[key].duplicates == "preserve" and len(indexed[key].inputs) == 1
                            for key in ancestors(plan, immediate) - ancestors(plan, dep)) for immediate in node.inputs)]
                if len(exposed) == 1:
                    dep, name = exposed[0]
                    if value.kind == "aggregate":
                        identity = column_identity(plan, dep, name)
                        producer = indexed.get(identity[0]) if identity else None
                        if producer is None or producer.kind != "aggregate": return None
                        # Reuse aggregates at one established grain; do not
                        # combine independently aggregated populations by name.
                        current = dep
                        while current != producer.id:
                            step = indexed[current]
                            if (len(step.inputs) != 1 or step.duplicates != "preserve"
                                    or step.kind not in {"project", "derive", "output", "filter", "sort", "limit"}): return None
                            current = step.inputs[0]
                        aggregate_owners.add(producer.id)
                    return col(dep, name)
            if value.kind != "column":
                if value.kind == "aggregate" and node.kind != "aggregate": return None
                result = value.model_copy(deep=True)
                args = [rewrite(arg) for arg in value.args]
                if any(arg is None for arg in args): return None
                result.args = args
                return result
            source = metric["source_bindings"][value.ref]
            origin = (source["kind"], source["source_id"], source["table"], value.name)
            bindings = []
            for dependency in node.inputs:
                for name, info in context.shapes[dependency].fields.items():
                    identity = column_identity(plan, dependency, name)
                    physical = indexed.get(identity[0]) if identity else None
                    if info.provenance == {origin} and physical and physical.source:
                        bindings.append((dependency, name))
            if not bindings:
                # Existing lineage repair may carry inspected operands through
                # lossless projections; it still stops at grain/DISTINCT barriers.
                bindings = [(key, value.name) for key in reachable if indexed[key].source
                    and indexed[key].source.model_dump(mode="json") == source
                    and value.name in context.shapes[key].fields]
            return col(*bindings[0]) if len(bindings) == 1 else None
        result = rewrite(expression)
        return result if len(aggregate_owners) <= 1 else None
    def compound_at_grain(expression, metric, node):
        if node.kind != "aggregate" or expression.kind == "aggregate" or not any(value.kind == "aggregate" for value in expression.walk()):
            return False
        label = re.escape(" ".join(_words(metric["requested_metric"])))
        return not re.search(r"\b(?:sum|total|avg|average|mean|min|minimum|max|maximum|count)\s+(?:of\s+)?" + label + r"\b",
                             " ".join(_words(question)), re.I)
    for node in plan.topological():
        for named in node.expressions:
            candidates = []
            for metric in resolutions:
                if _metric_label(metric["requested_metric"]) != _metric_label(named.name): continue
                expression = Expression.model_validate(metric["expression"])
                if metric_expression_identity(plan, named.expression, computed=context.metric_equivalences) == metric_expression_identity(
                        plan, expression, metric["source_bindings"], computed=context.metric_equivalences): continue
                if expression.kind == "aggregate" and node.kind in {"project", "derive"} and len(expression.args) == 1:
                    produced = bind(expression, metric, node)
                    if produced is not None:
                        candidates.append(produced)
                        continue
                    expression = expression.args[0]
                    if any(value.kind in {"aggregate", "window"} for value in expression.walk()): continue
                elif (expression.kind == "aggregate") != (node.kind == "aggregate") and not compound_at_grain(expression, metric, node): continue
                if metric_expression_identity(plan, named.expression, computed=context.metric_equivalences) == metric_expression_identity(
                        plan, expression, metric["source_bindings"], computed=context.metric_equivalences): continue
                expression = bind(expression, metric, node)
                if expression is not None: candidates.append(expression)
            # An arbitrary output alias may wrap a requested derived metric
            # incorrectly addressed as a source column. Match the operand too.
            value = named.expression
            operand = value.args[0] if value.kind == "aggregate" and len(value.args) == 1 else value
            if (operand.kind == "column" and operand.ref in indexed and indexed[operand.ref].source
                    and operand.name not in context.shapes[operand.ref].fields and not any(
                        indexed[key].kind != "source" and any(e.name == operand.name for e in indexed[key].expressions)
                        and operand.name in context.shapes[key].fields and context.shapes[key].fields[operand.name].dtype != "unknown"
                        for dep in node.inputs for key in ancestors(plan, dep))):
                for metric in resolutions:
                    if _metric_label(metric["requested_metric"]) != _metric_label(operand.name): continue
                    expression = Expression.model_validate(metric["expression"])
                    if value.kind == "aggregate" and not compound_at_grain(expression, metric, node) and (expression.kind != "aggregate"
                            or value.op != expression.op or value.distinct != expression.distinct): continue
                    if value.kind != "aggregate" and expression.kind == "aggregate": continue
                    expression = bind(expression, metric, node)
                    if expression is not None: candidates.append(expression)
            unique = {value.model_dump_json(): value for value in candidates}
            if len(unique) == 1:
                expression = next(iter(unique.values()))
                if expression != named.expression:
                    named.expression = expression
                    changed.add(node.id)
        if node.id in changed:
            _, context = verify_plan(plan, schema, question)
    if changed:
        changed.update(forward_ancestor_columns(plan, schema, question))
    return changed


def missing_physical_references(plan, schema, question="", *, nodes=None, context=None):
    """Source expansion requires a physical gap, not an existing computed alias."""
    from agent.verification.plan_verifier import verify_plan
    from agent.verification.question_constraints import metric_resolution_evidence, _words
    from agent.reasoning.graph_builder import ancestors
    if context is None: _, context = verify_plan(plan, schema, question)
    indexed = {node.id: node for node in plan.nodes}
    metrics = {_metric_label(metric["requested_metric"]) for metric in metric_resolution_evidence(question, schema)}
    missing = set()
    for node in plan.nodes:
        if nodes is not None and node.id not in nodes: continue
        reachable = set().union(*(ancestors(plan, dep) for dep in node.inputs))
        values = [v.expression for v in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        for expression in values:
            for value in expression.walk():
                origin = indexed.get(value.ref) if value.kind == "column" else None
                if not origin or not origin.source or value.name in context.shapes[origin.id].fields: continue
                if _metric_label(value.name) in metrics: continue
                if any(value.name in context.shapes[dep].fields for dep in node.inputs): continue
                if any(indexed[key].kind != "source" and any(e.name == value.name for e in indexed[key].expressions)
                    and value.name in context.shapes[key].fields and context.shapes[key].fields[value.name].dtype != "unknown"
                    for key in reachable): continue
                missing.add((origin.id, value.name))
    return missing


def forward_ancestor_columns(plan, schema=None, question=""):
    """Carry an explicitly referenced column through lossless projections.

    Stop at aggregation, DISTINCT or an ambiguous dependency; never substitute
    a similarly named field from another source or add another relationship.
    """
    from agent.reasoning.analytical_ir import NamedExpression, Expression, col
    from agent.reasoning.graph_builder import ancestors, column_identity
    indexed = {n.id: n for n in plan.nodes}
    if schema is not None:
        from agent.verification.plan_verifier import verify_plan
        _, context = verify_plan(plan, schema, question)
    from agent.verification.question_constraints import metric_resolution_evidence, metric_expression_identity, _words
    metrics = metric_resolution_evidence(question, schema) if schema is not None and question else []
    changed = set()
    def carry(current, origin, name):
        if current == origin:
            return name
        node = indexed[current]
        if node.duplicates != "preserve" or node.kind not in {"join", "project", "derive", "output", "filter", "sort", "limit"}:
            return None
        paths = [dep for dep in node.inputs if origin in ancestors(plan, dep)]
        if node.kind == "join" and node.join_type in {"semi", "anti"}:
            paths = [dep for dep in paths if dep == node.inputs[0]]
        if len(paths) != 1:
            return None
        dep = paths[0]
        upstream = carry(dep, origin, name)
        if upstream is None:
            return None
        identity = column_identity(plan, origin, name)
        if identity is None:
            return None
        matches = [e.name for e in node.expressions if e.expression.kind == "column"
                   and column_identity(plan, e.expression.ref, e.expression.name) == identity]
        if len(matches) == 1:
            return matches[0]
        if not node.expressions and node.kind != "join":
            return upstream
        if any(e.name == name for e in node.expressions):
            return None
        node.expressions.append(NamedExpression(name=name, expression=col(dep, upstream)))
        changed.add(node.id)
        return name
    for node in plan.topological():
        if node.kind == "sort" and len(node.inputs) == 1:
            dependency = node.inputs[0]
            for order in node.order_by:
                if order.expression.kind == "column": continue
                matches = []
                for named in indexed[dependency].expressions:
                    rebased = named.expression.model_copy(deep=True)
                    for value in rebased.walk():
                        if value.kind == "column": value.ref = dependency
                    if order.expression in (named.expression, rebased): matches.append(named.name)
                if len(matches) == 1:
                    order.expression = col(dependency, matches[0])
                    changed.add(node.id)
        expressions = [e.expression for e in list(node.expressions)] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        for expression in expressions:
            for value in expression.walk():
                if value.kind != "column" or value.ref not in indexed:
                    continue
                if value.ref in node.inputs:
                    if schema is None or value.name in context.shapes[value.ref].fields: continue
                    # A projection dropped a real upstream value. Restore only
                    # one proved identity, never a name from another branch.
                    origins = [key for key in ancestors(plan, value.ref) if key != value.ref
                        and value.name in context.shapes[key].fields]
                    identities = {column_identity(plan, key, value.name) for key in origins}
                    if len(identities) == 1 and None not in identities:
                        origin, name = next(iter(identities))
                        carried = carry(value.ref, origin, name)
                        if carried is not None:
                            value.name = carried
                            changed.add(node.id)
                    continue
                paths = [dep for dep in node.inputs if value.ref in ancestors(plan, dep)]
                if len(paths) != 1:
                    continue
                incoming = paths[0]
                missing_source_field = (schema is not None and indexed[value.ref].kind == "source"
                                        and value.name not in context.shapes[value.ref].fields)
                name = None if missing_source_field else carry(incoming, value.ref, value.name)
                if name is None and missing_source_field:
                    # A computed alias belongs to its producing ancestor, never a physical source.
                    # Only an existing, uniquely exposed alias can correct this stale address.
                    owners = [origin for origin in ancestors(plan, incoming)
                              if indexed[origin].kind != "source" and any(e.name == value.name for e in indexed[origin].expressions)]
                    if len(owners) == 1 and value.ref in ancestors(plan, owners[0]):
                        name = carry(incoming, owners[0], value.name)
                    if name is None and metrics:
                        # Logical metric names may differ from the producer's
                        # internal alias. Reuse one exact evidence-bound value.
                        matches = set()
                        for metric in metrics:
                            if _metric_label(metric["requested_metric"]) != _metric_label(value.name): continue
                            expected = metric_expression_identity(plan, Expression.model_validate(metric["expression"]),
                                metric["source_bindings"], computed=context.metric_equivalences)
                            for origin in ancestors(plan, incoming):
                                for alias in context.shapes[origin].fields:
                                    if metric_expression_identity(plan, col(origin, alias), computed=context.metric_equivalences) == expected:
                                        identity = column_identity(plan, origin, alias)
                                        if identity is not None: matches.add(identity)
                        if len(matches) == 1:
                            origin, alias = next(iter(matches))
                            name = carry(incoming, origin, alias)
                if name is not None:
                    value.ref, value.name = incoming, name
                    changed.add(node.id)
    if schema is not None and question:
        node = indexed[plan.output]
        while not node.order_by and len(node.inputs) == 1 and node.kind not in {"aggregate", "join"}:
            node = indexed[node.inputs[0]]
        match = re.search(r"\b(?:sort(?:ed)?|order(?:ed)?)\s+by\s+(.+?)[?.!]*$", question, re.I)
        if match and node.kind == "sort" and len(node.inputs) == 1:
            from agent.reasoning.deterministic_planner import parse_order
            requested = parse_order(match[1].strip(), context.shapes[node.inputs[0]].fields, node.inputs[0])
            if requested and requested != node.order_by[:len(requested)]:
                node.order_by = requested
                changed.add(node.id)
    return changed


def enrich_input_labels(plan, schema, ctx):
    """Restore an explicit ancestor label at a unary consumer via a proved lookup."""
    from agent.reasoning.analytical_ir import OutputContract, NamedExpression, col
    from agent.reasoning.graph_builder import ancestors, column_identity
    from agent.verification.plan_verifier import verify_plan
    from agent.runtime.execution_budget import active_budget
    indexed = {n.id: n for n in plan.nodes}
    changed = set()
    budget = active_budget.get()
    repairs = 0
    for node in list(plan.topological()):
        if repairs >= (budget.max_repairs if budget else 3):
            break
        if len(node.inputs) != 1:
            continue
        incoming = node.inputs[0]
        shape = ctx.shapes[incoming]
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        columns = [e for expression in expressions for e in expression.walk() if e.kind == "column"]
        needed, owners = set(), []
        for value in columns:
            if value.name in shape.fields or value.ref not in ancestors(plan, incoming):
                continue
            identity = column_identity(plan, value.ref, value.name)
            source = indexed.get(identity[0]) if identity else None
            original = ctx.shapes.get(value.ref)
            info = original.fields.get(value.name) if original else None
            if source and source.kind == "source" and info and info.dtype == "string":
                needed.add(value.name)
                if source.source not in owners: owners.append(source.source)
        if not needed or len(owners) != 1:
            continue
        requested = {f.name: f for f in plan.contract.fields}
        if not needed <= requested.keys():
            continue
        probe = deepcopy(plan)
        probe.output = incoming
        probe.contract = OutputContract(fields=[deepcopy(requested[name]) for name in sorted(needed)])
        _, proof = verify_plan(probe, schema)
        additions = enrich_requested_output(probe, schema, proof, owners=owners)
        if not additions:
            continue
        joined = next(n for n in probe.nodes if n.id == probe.output)
        projected = {e.name for e in joined.expressions}
        joined.expressions[:0] = [NamedExpression(name=name, expression=col(incoming, name))
            for name in shape.fields if name not in projected]
        plan.nodes.extend(n for n in probe.nodes if n.id not in indexed)
        indexed = {n.id: n for n in plan.nodes}
        node.inputs = [probe.output]
        for value in columns:
            if value.ref == incoming or value.name in needed and value.ref in ancestors(plan, incoming):
                value.ref = probe.output
        changed.update(additions | {node.id})
        repairs += 1
        _, ctx = verify_plan(plan, schema)
    return changed


def connect_scalar_inputs(plan, ctx):
    """Connect an explicitly referenced existing scalar without changing rows."""
    from agent.reasoning.analytical_ir import Node, NamedExpression, literal, col
    from agent.reasoning.graph_builder import ancestors, exactly_one_row
    from agent.runtime.execution_budget import active_budget
    budget = active_budget.get()
    changed, internal = set(), set()
    indexed = {n.id: n for n in plan.nodes}
    for node in list(plan.topological()):
        if len(node.inputs) != 1 or node.kind in {"source", "join"}:
            continue
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        scalar = indexed[node.inputs[0]]
        missing = {e.name for expression in expressions for e in expression.walk()
            if e.kind == "column" and e.ref == scalar.id and e.name not in ctx.shapes[scalar.id].fields}
        if (node.kind in {"filter", "compare"} and missing and scalar.kind == "aggregate"
                and len(scalar.inputs) == 1 and exactly_one_row(plan, scalar.id)
                and missing <= ctx.shapes[scalar.inputs[0]].fields.keys()
                and all(e.ref in {scalar.id, scalar.inputs[0]} for expression in expressions
                    for e in expression.walk() if e.kind == "column")
                and any(e.kind == "column" and e.ref == scalar.id and e.name in ctx.shapes[scalar.id].fields
                    for expression in expressions for e in expression.walk())):
            # Recover the declared population alongside its scalar reference;
            # the existing broadcast constructor below proves the new join.
            node.inputs = list(scalar.inputs)
            for expression in expressions:
                for value in expression.walk():
                    if value.kind == "column" and value.ref == scalar.id and value.name in missing:
                        value.ref = node.inputs[0]
        external = {e.ref for expression in expressions for e in expression.walk() if e.kind == "column" and e.ref not in node.inputs}
        if len(external) != 1:
            continue
        scalar = next(iter(external))
        if scalar not in indexed or not exactly_one_row(plan, scalar) or node.id in ancestors(plan, scalar):
            continue
        if budget: budget.check()
        left = node.inputs[0]
        requested = {e.name for expression in expressions for e in expression.walk() if e.kind == "column" and e.ref == scalar}
        if not requested <= ctx.shapes[scalar].fields.keys():
            continue
        identifier = "scalar_input"
        while any(n.id == identifier for n in plan.nodes): identifier += "_"
        names, additions = set(ctx.shapes[left].fields), {}
        for field in sorted(requested):
            alias = field
            while alias in names: alias = "scalar_" + alias
            additions[field] = alias
            names.add(alias)
        broadcast = Node(id=identifier, kind="join", join_type="inner", inputs=[left, scalar], predicate=literal(True),
            requirements=list(node.requirements), expressions=[NamedExpression(name=name, expression=col(left, name)) for name in ctx.shapes[left].fields]
            + [NamedExpression(name=alias, expression=col(scalar, field), requirements=list(node.requirements)) for field, alias in additions.items()])
        for expression in expressions:
            for value in expression.walk():
                if value.kind == "column" and value.ref == scalar:
                    value.ref, value.name = identifier, additions[value.name]
                elif value.kind == "column" and value.ref == left:
                    value.ref = identifier
        node.inputs = [identifier]
        plan.nodes.append(broadcast)
        changed.update((node.id, identifier))
        internal.update((identifier, alias) for alias in additions.values())
        if len(internal) >= (budget.max_repairs if budget else 3):
            break
    return changed, internal


def repair_ranked_metric_formula(plan, schema, ctx, report, question):
    """A ranking uses the verified entity metric, not a raw-row extremum."""
    from agent.reasoning.graph_builder import column_identity
    from agent.reasoning.question_operations import selection_facts
    from agent.verification.entity_grain import ranking_entities, verify_entity_grain
    entities = [(source, metadata) for _, source, metadata in ranking_entities(schema, selection_facts(question, schema))]
    if len(entities) != 1:
        return set()
    indexed = {n.id: n for n in plan.nodes}
    candidates = []
    for diagnostic in report.failures:
        binding = diagnostic.aggregate_binding
        if binding is None:
            continue
        for node in plan.nodes:
            if node.kind != "aggregate" or list(verify_entity_grain(replace(ctx, plan=plan.model_copy(update={"output": node.id})), entities)):
                continue
            for named in node.expressions:
                value = named.expression
                if value.kind != "aggregate" or len(value.args) != 1 or value.args[0].kind != "column":
                    continue
                operand = value.args[0]
                identity = column_identity(plan, operand.ref, operand.name)
                source = indexed.get(identity[0]) if identity else None
                shape = ctx.shapes.get(operand.ref)
                info = shape.fields.get(operand.name) if shape else None
                if (source and source.source == binding.source and identity[1] == binding.column and info and not info.multiplied
                        and (value.op != binding.operator or value.distinct != binding.distinct)):
                    candidates.append((node, named, binding))
    if len(candidates) != 1:
        return set()
    node, named, binding = candidates[0]
    value = named.expression
    changed = {node.id}
    old_name = named.name
    # Do not leave a computational label such as max_* on a verified AVG.
    if value.op != binding.operator and re.match(re.escape(value.op) + r"(?:_|$)", old_name, re.I):
        new_name = binding.operator + old_name[len(value.op):]
        target = (node.id, old_name)
        carrying = [n for n in plan.nodes if old_name in ctx.shapes[n.id].fields
                    and column_identity(plan, n.id, old_name) == target]
        if any(new_name in ctx.shapes[n.id].fields for n in carrying):
            return set()
        references, aliases = [], []
        for consumer in plan.nodes:
            expressions = [e.expression for e in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by]
            for expression in expressions:
                for ref in expression.walk():
                    if ref.kind == "column" and ref.name == old_name and column_identity(plan, ref.ref, ref.name) == target:
                        references.append((consumer, ref))
            aliases.extend((consumer, e) for e in consumer.expressions if e.name == old_name
                           and (consumer.id == node.id or e.expression.kind == "column"
                                and column_identity(plan, e.expression.ref, e.expression.name) == target))
        output_renamed = any(n.id == plan.output for n in carrying)
        for consumer, ref in references:
            ref.name = new_name
            changed.add(consumer.id)
        for consumer, alias in aliases:
            alias.name = new_name
            consumer.group_by = [new_name if name == old_name else name for name in consumer.group_by]
            consumer.grain = [new_name if name == old_name else name for name in consumer.grain]
            changed.add(consumer.id)
        if output_renamed:
            for field in plan.contract.fields:
                if field.name == old_name: field.name = new_name
            plan.contract.grain = [new_name if name == old_name else name for name in plan.contract.grain]
            for requirement in plan.requirements:
                requirement.outputs = [new_name if name == old_name else name for name in requirement.outputs]
    value.op, value.distinct = binding.operator, binding.distinct
    return changed


def reconnect_metric_threshold(plan, schema, ctx, report, question):
    """Reconnect a proposed aggregate before its entity-level threshold.

    Only a verified formula and complete inspected entity key justify moving
    the existing operation. Fact-level predicates/outputs are never discarded.
    """
    from agent.reasoning.analytical_ir import NamedExpression, col
    from agent.reasoning.graph_builder import ancestors, column_identity
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.verification.entity_grain import requested_entity_sources
    bindings = {d.aggregate_binding.model_dump_json(): d.aggregate_binding
                for d in report.failures if d.aggregate_binding is not None}
    entities = requested_entity_sources(schema, question)
    if len(bindings) != 1 or len(entities) != 1:
        return set()
    binding = next(iter(bindings.values()))
    entity, metadata = entities[0]
    indexed = {n.id: n for n in plan.nodes}
    reachable = ancestors(plan, plan.output)
    def physical(ref, name):
        identity = column_identity(plan, ref, name)
        source = indexed.get(identity[0]) if identity else None
        return (source.source, identity[1]) if source and source.kind == "source" else None
    candidates = []
    for node in plan.nodes:
        if (node.id in reachable or node.kind != "aggregate" or len(node.inputs) != 1
                or node.group_by or len(node.expressions) != 1 or node.predicate or node.limit or node.order_by):
            continue
        value = node.expressions[0].expression
        if (value.kind != "aggregate" or value.op != binding.operator or value.distinct != binding.distinct
                or len(value.args) != 1 or value.args[0].kind != "column"):
            continue
        operand = value.args[0]
        if physical(operand.ref, operand.name) != (binding.source, binding.column):
            continue
        threshold = indexed[node.inputs[0]]
        predicate = threshold.predicate
        if (threshold.id not in reachable or threshold.kind != "filter" or len(threshold.inputs) != 1
                or threshold.expressions or threshold.limit or threshold.order_by
                or predicate is None or predicate.op not in {"gt", "ge", "lt", "le", "eq"}
                or len(predicate.args) != 2):
            continue
        columns = [v for v in predicate.args if v.kind == "column"]
        literals = [v for v in predicate.args if v.kind == "literal" and type(v.value) in {int, float}]
        if len(columns) != 1 or len(literals) != 1:
            continue
        before = threshold.inputs[0]
        if columns[0].ref != before or physical(before, columns[0].name) != (binding.source, binding.column):
            continue
        shape = ctx.shapes.get(before)
        if shape is None or shape.fields[columns[0].name].multiplied:
            continue
        # Filters on the metric upstream would still bias the declared formula.
        if any(n.predicate and any(v.kind == "column" and physical(v.ref, v.name) == (binding.source, binding.column)
               for v in n.predicate.walk()) for n in plan.nodes if n.id in ancestors(plan, before) and n.kind != "join"):
            continue
        dimensions, key_options = [], {}
        for name in shape.fields:
            identity = physical(before, name)
            if identity is None:
                continue
            origin, column = identity
            if origin == entity:
                dimensions.append(name)
            available = {physical(before, field)[1] for field in shape.fields
                         if physical(before, field) and physical(before, field)[0] == origin}
            for mapping in lookup_column_maps(schema, origin, entity, available, include_identity=False):
                target = column if origin == entity else mapping.get(column)
                if target:
                    key_options.setdefault(target, set()).add(name)
            if origin == entity:
                key_options.setdefault(column, set()).add(name)
        keys = [key for key in verified_keys(metadata) if all(len(key_options.get(k, ())) == 1 for k in key)]
        if not keys:
            continue
        dimensions = sorted(set(dimensions) | {next(iter(key_options[k])) for k in keys[0]})
        if node.expressions[0].name in dimensions:
            continue
        # Only row-preserving column projections may consume the threshold.
        tail = reachable - ancestors(plan, threshold.id)
        if any(indexed[n].kind not in {"project", "output"} or len(indexed[n].inputs) != 1
               or indexed[n].predicate or indexed[n].limit or indexed[n].order_by
               or any(e.expression.kind != "column" or e.expression.name not in dimensions
                      for e in indexed[n].expressions) for n in tail):
            continue
        candidates.append((node, threshold, before, dimensions, columns[0]))
    if len(candidates) != 1:
        return set()
    aggregate, threshold, before, dimensions, condition = candidates[0]
    aggregate.inputs = [before]
    aggregate.expressions[0].expression.args[0] = col(before, condition.name)
    aggregate.expressions = [NamedExpression(name=name, expression=col(before, name)) for name in dimensions] + aggregate.expressions
    aggregate.group_by = list(dimensions)
    aggregate.grain = list(dimensions)
    threshold.inputs = [aggregate.id]
    condition.ref, condition.name = aggregate.id, aggregate.expressions[-1].name
    return {aggregate.id, threshold.id}


def preserve_entity_roster(plan, schema, ctx, report, question):
    """LEFT-anchor an unfiltered each-entity aggregate on its inspected roster."""
    from agent.reasoning.analytical_ir import Node, NamedExpression, Expression, col
    from agent.reasoning.graph_builder import ancestors, column_identity
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.verification.entity_grain import requested_entity_sources
    if not any(d.constraint == "missing_preservation" and "full inspected entity domain" in d.reason for d in report.failures):
        return set()
    targets = requested_entity_sources(schema, question)
    indexed = {n.id: n for n in plan.nodes}
    aggregate = indexed[plan.output]
    if len(targets) != 1 or aggregate.kind != "aggregate" or not aggregate.group_by or aggregate.limit or aggregate.order_by:
        return set()
    if any(indexed[n].kind not in {"source", "join", "aggregate"} or indexed[n].limit or indexed[n].order_by
           for n in ancestors(plan, aggregate.id)):
        return set()
    if not all(e.expression.kind == "column" or e.expression.kind == "aggregate" and e.expression.op in {"sum", "avg", "min", "max"}
               for e in aggregate.expressions):
        return set()  # Missing counts/calculations require their own null contract.
    target, metadata = targets[0]
    mappings = []
    for key in verified_keys(metadata):
        options = {}
        for name in aggregate.group_by:
            identity = column_identity(plan, aggregate.id, name)
            origin = indexed.get(identity[0]) if identity else None
            if not origin or origin.kind != "source":
                continue
            available = {physical[1] for field in aggregate.group_by
                         if (physical := column_identity(plan, aggregate.id, field)) and physical[0] == origin.id}
            for mapping in lookup_column_maps(schema, origin.source, target, available,
                                              include_identity=origin.source == target):
                destination = mapping.get(identity[1], identity[1])
                if destination in key:
                    options.setdefault(destination, set()).add(name)
        if all(len(options.get(column, ())) == 1 for column in key):
            bindings = [(next(iter(options[column])), column) for column in key]
            if any(frozenset(name for name, _ in bindings) == actual for actual in ctx.shapes[aggregate.id].keys):
                mappings.append(bindings)
    if not mappings:
        return set()
    bindings = mappings[0]
    if set(aggregate.group_by) != {name for name, _ in bindings}:
        return set()  # Additional dimensions could require a different roster.
    source = next((n for n in plan.nodes if n.source == target), None)
    if source is None:
        identifier = "entity_roster"
        while identifier in indexed: identifier += "_"
        source = Node(id=identifier, kind="source", source=target)
        plan.nodes.append(source)
    identifier = "complete_entity_output"
    while identifier in indexed: identifier += "_"
    predicate = None
    for name, key in bindings:
        equality = Expression(kind="binary", op="eq", args=[col(source.id, key), col(aggregate.id, name)])
        predicate = equality if predicate is None else Expression(kind="binary", op="and", args=[predicate, equality])
    keys = dict(bindings)
    plan.nodes.append(Node(id=identifier, kind="join", inputs=[source.id, aggregate.id], join_type="left", predicate=predicate,
        requirements=list(aggregate.requirements), expressions=[NamedExpression(name=e.name,
            expression=col(source.id, keys[e.name]) if e.name in keys else col(aggregate.id, e.name), requirements=list(e.requirements))
            for e in aggregate.expressions]))
    plan.output = identifier
    return {identifier, source.id}


def repair_entity_means(plan, schema, ctx, question):
    """A declared mean of entity totals needs a per-entity input series."""
    from agent.reasoning.analytical_ir import NamedExpression, col
    from agent.reasoning.graph_builder import column_identity, ancestors
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.verification.entity_grain import entity_mean_targets, verify_entity_grain
    targets = entity_mean_targets(schema, question)
    indexed = {n.id: n for n in plan.nodes}
    changed = set()
    for mean in plan.nodes:
        if mean.kind != "aggregate" or mean.group_by or len(mean.inputs) != 1 or len(targets) != 1:
            continue
        producer = indexed[mean.inputs[0]]
        if producer.kind != "aggregate" and len(mean.expressions) == 1:
            value = mean.expressions[0].expression
            if value.kind == "aggregate" and value.op == "avg" and len(value.args) == 1 and value.args[0].kind == "column":
                raw = column_identity(plan, value.args[0].ref, value.args[0].name)
                candidates = []
                for series in plan.nodes:
                    path = ancestors(plan, series.id) | ancestors(plan, producer.id)
                    if series.kind != "aggregate" or not series.group_by or mean.id in path:
                        continue
                    if any(indexed[n].kind in {"filter", "compare", "limit"} or indexed[n].limit is not None
                           or indexed[n].predicate is not None and indexed[n].kind != "join"
                           or indexed[n].duplicates != "preserve" for n in path):
                        continue
                    if raw is None or any(indexed[n].kind == "source" and n != raw[0]
                                          and indexed[n].source != targets[0][0] for n in path):
                        continue
                    if list(verify_entity_grain(replace(ctx, plan=plan.model_copy(update={"output": series.id})), targets)):
                        continue
                    for named in series.expressions:
                        metric = named.expression
                        if metric.kind == "aggregate" and metric.op == "sum" and re.search(r"\b(?:total|sum)\b", question, re.I) and len(metric.args) == 1:
                            operand = metric.args[0]
                            if operand.kind == "column" and raw and column_identity(plan, operand.ref, operand.name) == raw:
                                candidates.append((series.id, named.name))
                if len(candidates) == 1:
                    identifier, name = candidates[0]
                    mean.inputs = [identifier]
                    value.args = [col(identifier, name)]
                    changed.add(mean.id)
            continue
        if producer.kind != "aggregate" or producer.group_by or len(producer.inputs) != 1:
            continue
        used = [e.expression for e in mean.expressions if e.expression.kind == "aggregate" and e.expression.op == "avg"]
        if not used or not all(len(e.args) == 1 and e.args[0].kind == "column" and e.args[0].ref == producer.id for e in used):
            continue
        metrics = {e.name: e.expression for e in producer.expressions}
        if not all(e.args[0].name in metrics and metrics[e.args[0].name].kind == "aggregate"
                   and metrics[e.args[0].name].op in {"sum", "avg", "min", "max"} for e in used):
            continue  # COUNT's missing-entity zero semantics need a roster.
        owner, metadata = targets[0]
        incoming = ctx.shapes[producer.inputs[0]]
        physical = {}
        for field in incoming.fields:
            identity = column_identity(plan, producer.inputs[0], field)
            origin = indexed.get(identity[0]) if identity else None
            if origin and origin.kind == "source": physical[field] = (origin.source, identity[1])
        candidates = []
        for key in verified_keys(metadata):
            options = {column: set() for column in key}
            for field, (origin, column) in physical.items():
                if incoming.fields[field].nullable: continue
                if origin == owner and column in options: options[column].add(field)
                required = {value for source, value in physical.values() if source == origin}
                for mapping in lookup_column_maps(schema, origin, owner, required, include_identity=False):
                    if column in mapping and mapping[column] in options: options[mapping[column]].add(field)
            if all(len(fields) == 1 for fields in options.values()):
                candidates.append(tuple(next(iter(options[column])) for column in key))
        if len(candidates) != 1:
            continue
        for field in candidates[0]:
            alias = field
            while alias in metrics: alias = "entity_" + alias
            producer.expressions.append(NamedExpression(name=alias, expression=col(producer.inputs[0], field), requirements=list(producer.requirements)))
            producer.group_by.append(alias)
        producer.grain = list(producer.group_by)
        changed.add(producer.id)
    return changed


def repair_count_threshold(plan, schema, ctx, question):
    """Bind an explicit count-of-source comparison to one existing row count."""
    from agent.reasoning.analytical_ir import Node, Expression, col, literal
    from agent.reasoning.graph_builder import ancestors, column_identity
    from agent.reasoning.deterministic_planner import source_aliases, words
    from agent.verification.question_constraints import _numeric_facts, _predicate_facts
    facts = list(_numeric_facts(question))
    if len(facts) != 1 or re.search(r"\bor\b", question, re.I):
        return set()
    match, operator, token = facts[0]
    reachable = ancestors(plan, plan.output)
    if any(n.limit is not None for n in plan.nodes if n.id in reachable):
        return set()  # Choosing before/after a ranking needs a separate proof.
    tail = words(question[match.end():])
    indexed = {n.id: n for n in plan.nodes}
    candidates = []
    for node in plan.nodes:
        if node.id not in reachable or node.kind != "aggregate":
            continue
        for named in node.expressions:
            value = named.expression
            if value.kind != "aggregate" or value.op != "count" or value.distinct or len(value.args) != 1:
                continue
            operand = value.args[0]
            identity = column_identity(plan, operand.ref, operand.name) if operand.kind == "column" else None
            source = indexed.get(identity[0]) if identity else None
            info = ctx.shapes.get(operand.ref).fields.get(operand.name) if operand.ref in ctx.shapes else None
            if not source or source.kind != "source" or not info or info.nullable:
                continue
            metadata, _ = ctx.source_metadata(source.source)
            if any(tail[:len(alias)] == alias for alias in source_aliases(source.source, metadata or {})):
                candidates.append((node.id, named.name))
    if len(candidates) != 1:
        return set()
    metric = candidates[0]
    guaranteed, present = _predicate_facts(replace(ctx, question=question))
    if (operator, token, metric) in guaranteed:
        return set()
    if any(identity == metric for _, _, identity in present):
        return set()  # Conflicting or conditional predicates need their own repair.
    current, consumer = plan.output, None
    while True:
        names = [name for name in ctx.shapes[current].fields if column_identity(plan, current, name) == metric]
        if len(names) == 1:
            break
        node = indexed[current]
        if len(node.inputs) != 1 or node.kind not in {"project", "output", "filter", "compare", "sort"}:
            return set()
        current, consumer = node.inputs[0], node
    identifier = "count_condition"
    while identifier in indexed:
        identifier += "_"
    value = float(match[3]) if "." in match[3] else int(match[3])
    selected = Node(id=identifier, kind="filter", inputs=[current], requirements=list(indexed[metric[0]].requirements),
        predicate=Expression(kind="binary", op=operator, args=[col(current, names[0]), literal(value)]))
    plan.nodes.append(selected)
    if consumer is None:
        plan.output = identifier
    else:
        consumer.inputs = [identifier]
        for expression in [e.expression for e in consumer.expressions] + ([consumer.predicate] if consumer.predicate else []) + [o.expression for o in consumer.order_by]:
            for value in expression.walk():
                if value.kind == "column" and value.ref == current:
                    value.ref = identifier
    return {identifier} | ({consumer.id} if consumer else set())


def repair_group_selection(plan, ctx, question, schema):
    """Replace a misplaced global selection with a proved partitioned top-N."""
    from agent.reasoning.question_operations import selection_facts, final_order, partition_fields
    from agent.reasoning.analytical_ir import Node, NamedExpression, Expression, Order, col, literal
    from agent.reasoning.graph_builder import ancestors, column_identity
    facts = selection_facts(question, schema)
    if len(facts) != 1 or not facts[0].ranking or not facts[0].per_group:
        return set(), set()
    fact = facts[0]
    reachable = ancestors(plan, plan.output)
    if any(e.kind == "window" for n in plan.nodes if n.id in reachable for named in n.expressions for e in named.expression.walk()):
        return set(), set()
    indexed = {n.id: n for n in plan.nodes}
    tail, current = [], indexed[plan.output]
    while current.kind in {"sort", "project", "output", "limit"} and len(current.inputs) == 1:
        tail.append(current)
        current = indexed[current.inputs[0]]
    if not tail or any(n.duplicates != "preserve" or n.predicate is not None for n in tail):
        return set(), set()
    cut = tail[-1]
    partitions = partition_fields(ctx, cut.id, question)
    keys = [key for key in ctx.shapes[cut.id].keys if key and key <= ctx.shapes[cut.id].fields.keys()
            and all(not ctx.shapes[cut.id].fields[name].nullable for name in key)]
    ordering = final_order(plan)
    if not partitions or not keys or not ordering or plan.contract.max_rows not in {None, fact.count}:
        return set(), set()
    if any(n.limit is not None and (n not in tail or n.limit != fact.count) for n in plan.nodes if n.id in reachable):
        return set(), set()
    orders = []
    for term in ordering:
        if term.expression.kind != "column":
            return set(), set()
        identity = column_identity(plan, term.expression.ref, term.expression.name)
        matches = [name for name in ctx.shapes[cut.id].fields if column_identity(plan, cut.id, name) == identity]
        if len(matches) != 1:
            return set(), set()
        orders.append(term.model_copy(update={"expression": col(cut.id, matches[0])}))
    key = min(keys, key=lambda fields: (len(fields), sorted(fields)))
    added = sorted(key - {term.expression.name for term in orders})
    orders += [Order(expression=col(cut.id, name)) for name in added]
    identifier = "partitioned_selection"
    while identifier in indexed or identifier + "_filter" in indexed:
        identifier += "_"
    rank = "selection_position"
    while rank in ctx.shapes[cut.id].fields:
        rank += "_"
    annotations = sorted({r for node in tail for r in node.requirements})
    window = Node(id=identifier, kind="derive", inputs=[cut.id], requirements=annotations,
        expressions=[NamedExpression(name=name, expression=col(cut.id, name)) for name in ctx.shapes[cut.id].fields]
            + [NamedExpression(name=rank, expression=Expression(kind="window", op="row_number", partition_by=[col(cut.id, name) for name in partitions], order_by=orders))])
    selected = Node(id=identifier + "_filter", kind="filter", inputs=[window.id], requirements=annotations,
        predicate=Expression(kind="binary", op="le", args=[col(window.id, rank), literal(fact.count)]))
    plan.nodes += [window, selected]
    changed = {window.id, selected.id}
    for node in tail:
        if node.limit is not None:
            node.limit = None
            if node.kind == "limit": node.kind = "output"
            changed.add(node.id)
    if len(tail) == 1:
        plan.output = selected.id
    else:
        consumer = tail[-2]
        consumer.inputs = [selected.id]
        for expression in [e.expression for e in consumer.expressions] + [o.expression for o in consumer.order_by]:
            for value in expression.walk():
                if value.kind == "column" and value.ref == cut.id: value.ref = selected.id
        changed.add(consumer.id)
    plan.contract.max_rows = None
    return changed, {(window.id, rank)}

def restore_partitioned_ranking_stage(plan, ctx, question, schema):
    from agent.reasoning.question_operations import selection_facts
    from agent.reasoning.analytical_ir import Node, NamedExpression, Expression, Order, col
    from agent.reasoning.deterministic_planner import words

    facts = selection_facts(question, schema)
    if len(facts) != 1 or not facts[0].ranking or not facts[0].per_group:
        return set(), set()
    fact = facts[0]
    indexed = {n.id: n for n in plan.nodes}
    final = indexed[plan.output]
    if final.kind != "aggregate" or len(final.inputs) != 1 or not final.group_by:
        return set(), set()
    named = {e.name: e.expression for e in final.expressions}
    stray = [n for n, e in named.items() if n not in final.group_by and e.kind == "column"]
    if not stray or any(e.kind not in {"column", "aggregate"} for e in named.values()):
        return set(), set()

    skipped, sort_keys = [], []          # a sort feeding an aggregate carries no meaning
    upstream = indexed[final.inputs[0]]
    while upstream.kind == "sort" and len(upstream.inputs) == 1 and upstream.limit is None and upstream.predicate is None:
        skipped.append(upstream.id)
        sort_keys += upstream.order_by
        upstream = indexed[upstream.inputs[0]]
    base = upstream.id
    fields = ctx.shapes[base].fields

    def physical(expression):
        return expression.name if expression.kind == "column" and expression.name in fields else None

    numeric = {"integer", "number"}
    if any(physical(named[n]) is None for n in final.group_by):
        return set(), set()
    measure = next((physical(k.expression) for k in sort_keys
                    if physical(k.expression) and fields[physical(k.expression)].dtype in numeric), None)
    entities = [n for n in stray if physical(named[n]) and fields[physical(named[n])].dtype not in numeric]
    if measure is None or len(entities) != 1:
        return set(), set()              # ambiguous entity or measure: clarify instead of guessing

    taken = {n.id for n in plan.nodes} | set(named)
    def fresh(stem):
        name = stem
        while name in taken:
            name += "_"
        taken.add(name)
        return name

    dims = list(final.group_by) + entities
    measure_alias = next((n for n in stray if physical(named[n]) == measure), None) or fresh(measure)
    stage_id = fresh("ranking_base")
    reqs = list(final.requirements)
    stage = Node(id=stage_id, kind="aggregate", inputs=[base], requirements=reqs,
        group_by=list(dims), grain=list(dims),
        expressions=[NamedExpression(name=n, expression=col(base, physical(named[n])), requirements=reqs) for n in dims]
            + [NamedExpression(name=measure_alias, requirements=reqs,
                expression=Expression(kind="aggregate", op="sum", args=[col(base, measure)]))])

    keep = dims + [measure_alias]
    final.kind, final.inputs, final.group_by, final.grain = "output", [stage_id], [], []
    final.expressions = [NamedExpression(name=n, expression=col(stage_id, n), requirements=reqs) for n in keep]
    final.order_by = [Order(expression=col(stage_id, measure_alias), descending=fact.descending)]
    plan.nodes = [n for n in plan.nodes if n.id not in skipped] + [stage]
    plan.contract.fields = [f for f in plan.contract.fields if f.name in keep]
    for requirement in plan.requirements:
        requirement.outputs = [o for o in requirement.outputs if o in keep]
    return {final.id, stage_id}, {(stage_id, n) for n in dims}
