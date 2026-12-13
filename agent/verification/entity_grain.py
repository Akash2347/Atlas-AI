"""Prove entity-ranking grain using physical keys and complete relationships."""
from functools import lru_cache
import re

from agent.reasoning.graph_builder import column_identity
from agent.verification.constraint_registry import Diagnostic, Status


def ranking_entities(schema, facts):
    """Resolve only a unique, explicitly named physical entity source."""
    from agent.reasoning.deterministic_planner import source_aliases, words
    from agent.reasoning.requirements import source_catalog
    def stems(tokens):
        return tuple(t[:-1] if len(t) > 3 and t.endswith("s") else t for t in tokens)
    for fact in facts:
        if not fact.ranking or not fact.dimension_text:
            continue
        requested = stems(words(fact.dimension_text))
        matches = []
        for source, metadata in source_catalog(schema):
            lengths = [len(alias) for a in source_aliases(source, metadata)
                       if (alias := stems(a)) and any(requested[i:i + len(alias)] == alias for i in range(len(requested)))]
            if lengths:
                matches.append((max(lengths), source, metadata))
        if not matches:
            continue  # A label alone cannot establish a business entity.
        longest = max(m[0] for m in matches)
        selected = [m for m in matches if m[0] == longest]
        if len(selected) != 1:
            continue  # Existing source/ambiguity checks handle uncertain scope.
        _, target, metadata = selected[0]
        yield fact, target, metadata


def requested_entity_sources(schema, question):
    """Only exact schema aliases in explicit row/per-entity request syntax."""
    from agent.reasoning.deterministic_planner import source_aliases, words
    from agent.reasoning.requirements import source_catalog
    def stems(text):
        return tuple(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words(text))
    phrases = []
    subject = re.match(r"\s*(?:find|show|list|identify)\s+(?:me\s+)?(?:the\s+)?(?:all\s+)?(.+?)(?=\s+(?:in|at|with|whose|that|having|where)\b|[?.]|$)", question, re.I)
    if subject: phrases.append(stems(subject[1]))
    for match in re.finditer(r"\b(?:for\s+each|per)\s+(.+?)(?=\s+(?:with|whose|that|having|where|by)\b|[?.;,]|$)", question, re.I):
        phrases.append(stems(match[1]))
    selected = []
    for phrase in phrases:
        matches = [(source, metadata) for source, metadata in source_catalog(schema)
                   if phrase in {stems(" ".join(alias)) for alias in source_aliases(source, metadata)}]
        if len(matches) == 1 and matches[0] not in selected:
            selected.append(matches[0])
    if not selected:
        from agent.reasoning.question_operations import selection_facts
        for _, source, metadata in ranking_entities(schema, selection_facts(question, schema)):
            if (source, metadata) not in selected:
                selected.append((source, metadata))
    if not selected:
        selected.extend(metadata_entity_sources(schema, question))
    return selected


def metadata_entity_sources(schema, question):
    """Resolve explicitly named entities from declared per-entity definitions.

    A differently requested breakdown or record-level question takes precedence.
    A schema alias alone never establishes a business aggregation grain.
    """
    from agent.reasoning.deterministic_planner import source_aliases, words
    from agent.reasoning.requirements import source_catalog
    from agent.verification.question_constraints import requested_calendar_grain
    from agent.reasoning.question_operations import selection_facts
    # An explicit comparison of calendar-period totals can roll up ordinary
    # sums. A metadata default must not add an unrequested entity breakdown.
    # Explicit per-entity syntax has already been handled by the caller. Keep
    # nonadditive/distinct definitions at their declared grain.
    periods = re.findall(r"\b(this|current|previous|last)\s+(day|week|month|quarter|year)s?\b", question, re.I)
    current = {unit.casefold() for relation, unit in periods if relation.casefold() in {"this", "current"}}
    prior = {unit.casefold() for relation, unit in periods if relation.casefold() in {"previous", "last"}}
    if current & prior and re.match(r"\s*compare\b", question, re.I):
        from agent.verification.question_constraints import aggregate_definition_bindings
        from agent.verification.constraint_registry import AggregateBinding
        bindings = [b for b, _ in aggregate_definition_bindings(question, schema)]
        if bindings and all(isinstance(b, AggregateBinding) and b.operator == "sum" and not b.distinct for b in bindings):
            return []
    if (re.search(r"\b(?:records?|rows?|entries|raw|individual|by|within|across)\b|\bin\s+each\b", question, re.I)
            or requested_calendar_grain(question)
            or any(fact.ranking for fact in selection_facts(question, schema))):
        # Explicit ranking subjects determine grain through ranking_entities.
        # A metric's entity name must not override a requested dimension.
        return []
    def stems(text):
        return tuple(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words(text))
    requested = stems(question)
    declarations = [stems(match[1]) for text in (schema.get("verified_definitions") or {}).values()
                    for match in re.finditer(r"\b(?:per|for\s+each)\s+([^.;,]+)", text, re.I)]
    candidates = []
    for source, metadata in source_catalog(schema):
        aliases = {stems(" ".join(a)) for a in source_aliases(source, metadata)}
        named = any(a and any(requested[i:i + len(a)] == a for i in range(len(requested))) for a in aliases)
        declared = any(a and d[:len(a)] == a and (len(d) == len(a) or d[len(a)] not in {"and", "by", "within", "per"})
                       for a in aliases for d in declarations)
        if named and declared:
            candidates.append((source, metadata))
    return candidates if len(candidates) == 1 else []


def entity_mean_targets(schema, question):
    """Recognize an explicit average/mean of named entity-level measures."""
    from agent.reasoning.deterministic_planner import source_aliases, words
    def stems(tokens):
        return tuple(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in tokens)
    tokens = stems(words(question))
    targets = []
    for source, metadata in requested_entity_sources(schema, question):
        aliases = {stems(alias) for alias in source_aliases(source, metadata)}
        for index, token in enumerate(tokens):
            if token not in {"average", "mean"}: continue
            tail = tokens[index + 1:]
            while tail and tail[0] in {"of", "the", "per", "each"}: tail = tail[1:]
            if any(tail[:len(alias)] == alias for alias in aliases):
                targets.append((source, metadata))
                break
    return targets


def verify_entity_ranking(ctx, facts):
    yield from verify_entity_grain(ctx, [(source, metadata) for _, source, metadata in ranking_entities(ctx.schema, facts)])


def requires_entity_domain(ctx):
    """Shared policy for verifying and repairing an unconditional entity report."""
    from agent.reasoning.question_operations import selection_facts
    declared_report = (metadata_entity_sources(ctx.schema, ctx.question)
        and re.match(r"\s*(?:show|list|compare|calculate)\b", ctx.question, re.I)
        and any(n.kind == "aggregate" for n in ctx.plan.nodes))
    conditional_with = (re.search(r"\bwith\b", ctx.question, re.I)
                        and not re.match(r"\s*compare\b", ctx.question, re.I))
    return bool((re.search(r"\b(?:for\s+each|per)\b", ctx.question, re.I) or declared_report)
                and not conditional_with
                and not re.search(r"\b(?:where|having|whose|that|excluding|except|only|above|below|greater|less|more)\b|[<>]", ctx.question, re.I)
                and not selection_facts(ctx.question, ctx.schema))


def verify_requested_domain(ctx, sources=None):
    """An unfiltered each-entity report must preserve the inspected entity roster."""
    from agent.verification.plan_verifier import _join_pairs
    from agent.reasoning.graph_builder import exactly_one_row
    from agent.reasoning.deterministic_planner import verified_keys
    if sources is None and not requires_entity_domain(ctx):
        return
    indexed = {n.id: n for n in ctx.plan.nodes}
    def physical(value):
        identity = column_identity(ctx.plan, value.ref, value.name)
        source = indexed.get(identity[0]) if identity else None
        return (source.source, identity[1]) if source and source.kind == "source" else None
    def nonnullable(value):
        shape = ctx.shapes.get(value.ref)
        info = shape.fields.get(value.name) if shape else None
        return bool(info and info.nullable is False)
    def equalities(value):
        return bool(value and (value.op == "eq" and len(value.args) == 2 and all(e.kind == "column" for e in value.args)
            or value.op == "and" and all(equalities(arg) for arg in value.args)))
    for target, metadata in sources if sources is not None else requested_entity_sources(ctx.schema, ctx.question):
        @lru_cache(None)
        def covers(identifier):
            node = indexed[identifier]
            if node.limit is not None or node.duplicates != "preserve": return False
            if node.kind == "source": return node.source == target
            if node.kind != "join":
                return node.predicate is None and len(node.inputs) == 1 and covers(node.inputs[0])
            if len(node.inputs) != 2 or node.predicate is None: return False
            left, right = node.inputs
            if node.join_type == "left": return covers(left)
            if node.join_type == "right": return covers(right)
            if node.join_type == "full": return covers(left) or covers(right)
            if node.join_type != "inner": return False
            if node.predicate.kind == "literal" and node.predicate.value is True:
                return covers(left) and exactly_one_row(ctx.plan, right) or covers(right) and exactly_one_row(ctx.plan, left)
            if not equalities(node.predicate): return False
            pairs = _join_pairs(node.predicate)
            if covers(left) and covers(right):
                fields = set()
                for a, b in pairs:
                    pa, pb = physical(a), physical(b)
                    if not pa or pa != pb or pa[0] != target or not all(nonnullable(e) for e in (a, b)):
                        return False
                    fields.add(pa[1])
                return any(set(key) <= fields for key in verified_keys(metadata))
            # A nonnullable FK to a complete, unfiltered unique lookup is total.
            for side, other in ((left, right), (right, left)):
                if not covers(side): continue
                lookup = indexed[other]
                while lookup.kind in {"project", "output", "sort"} and len(lookup.inputs) == 1 and lookup.limit is None and lookup.predicate is None and lookup.duplicates == "preserve":
                    lookup = indexed[lookup.inputs[0]]
                if lookup.kind != "source" or not lookup.source or target.kind != "sql" or lookup.source.kind != "sql" or lookup.source.source_id != target.source_id:
                    continue
                columns, safe = set(), True
                for a, b in pairs:
                    if a.ref != side: a, b = b, a
                    pa, pb = physical(a), physical(b)
                    if a.ref != side or b.ref != other or not pa or not pb or pa[0] != target or pb[0] != lookup.source or not nonnullable(a):
                        safe = False; break
                    columns.add((pa[1], pb[1]))
                db = ctx.schema["sql"]["databases"][target.source_id]
                lookup_metadata, _ = ctx.source_metadata(lookup.source)
                if safe and any(r["from_table"] == target.table and r["to_table"] == lookup.source.table
                    and set(zip(r.get("from_columns") or [], r.get("to_columns") or [])) == columns
                    and any(set(key) <= {b for _, b in columns} for key in verified_keys(lookup_metadata or {}))
                    for r in db.get("relationships", [])):
                    return True
            return False
        if not covers(ctx.plan.output):
            yield Diagnostic(constraint="missing_preservation", status=Status.INVALID, node=ctx.plan.output,
                reason="The each-entity report does not preserve the full inspected entity domain",
                evidence=[f"Required entity source: {target.table}"],
                repair="Anchor the report on the requested entity source and preserve its rows through optional measure joins; do not omit entities without matching facts")


def verify_entity_grain(ctx, sources, *, additional_group_fields=()):
    from agent.reasoning.deterministic_planner import verified_keys
    from agent.verification.plan_verifier import _join_pairs
    indexed = {n.id: n for n in ctx.plan.nodes}
    for target, metadata in sources:
        keys = [set(k) for k in verified_keys(metadata)]
        if not keys:
            yield Diagnostic(constraint="entity_grain", status=Status.UNRESOLVED,
                reason="The requested ranking entity has no inspected unique key",
                evidence=[f"Source: {target.table}"], repair="Inspect or provide verified entity-key metadata before ranking entities")
            continue

        address = lambda source: (source.kind, source.source_id, source.table)
        target_address = address(target)
        # Only complete FK/verified relationships may map another source's key
        # to this entity. Similar column names are never relationship evidence.
        relations = []
        for dbid, db in ((ctx.schema.get("sql") or {}).get("databases") or {}).items():
            for rel in db.get("relationships") or []:
                if ("sql", str(dbid), rel.get("to_table")) == target_address:
                    relations.append((("sql", str(dbid), rel.get("from_table")),
                        dict(zip(rel.get("from_columns") or [], rel.get("to_columns") or []))))
        for rel in ctx.schema.get("verified_relationships", []):
            for left, right in ((rel["left"], rel["right"]), (rel["right"], rel["left"])):
                if address(type(target).model_validate(right["source"])) == target_address:
                    relations.append((address(type(target).model_validate(left["source"])),
                        dict(zip(left["columns"], right["columns"]))))

        def physical(node_id, name):
            identity = column_identity(ctx.plan, node_id, name)
            node = indexed.get(identity[0]) if identity else None
            return (address(node.source), identity[1]) if node and node.kind == "source" else None

        def entity_columns(node_id, names, *, exact=False):
            columns, valid = set(), True
            by_source = {}
            for name in names:
                if (node_id, name) in additional_group_fields:
                    continue
                origin = physical(node_id, name)
                if origin:
                    by_source.setdefault(origin[0], set()).add(origin[1])
                else:
                    valid = False
            for source, fields in by_source.items():
                if source == target_address:
                    columns.update(fields)
                    continue
                mappings = [mapping for origin, mapping in relations if origin == source and set(mapping) <= fields]
                accepted = [mapping for mapping in mappings if any(k <= set(mapping.values()) for k in keys)]
                if not accepted:
                    valid = False
                    continue
                columns.update(c for mapping in accepted for c in mapping.values())
                if not any(fields <= set(mapping) for mapping in accepted):
                    valid = False  # Extra fact-level dimensions split the entity.
            return (valid or not exact) and any(key <= columns for key in keys)

        @lru_cache(None)
        def has_entity_grain(node_id):
            node = indexed[node_id]
            shape = ctx.shapes.get(node_id)
            if node.kind == "source":
                return bool(shape and any(entity_columns(node_id, key) for key in shape.keys))
            if node.kind == "aggregate":
                return bool(node.group_by and entity_columns(node_id, node.group_by, exact=True))
            if shape and any(entity_columns(node_id, key, exact=True) for key in shape.keys):
                return True
            if node.kind == "join":
                if len(node.inputs) != 2:
                    return False
                left, right = node.inputs
                if node.join_type in {"semi", "anti"}:
                    return has_entity_grain(left)
                pairs = _join_pairs(node.predicate)
                join_columns = {dep: {e.name for pair in pairs for e in pair if e.ref == dep} for dep in node.inputs}
                unique = {dep: any(k <= join_columns[dep] for k in ctx.shapes[dep].keys) for dep in node.inputs}
                return ((node.join_type in {"inner", "left"} and unique[right] and has_entity_grain(left))
                    or (node.join_type in {"inner", "right"} and unique[left] and has_entity_grain(right)))
            return len(node.inputs) == 1 and has_entity_grain(node.inputs[0])

        if not has_entity_grain(ctx.plan.output):
            yield Diagnostic(constraint="entity_grain", status=Status.INVALID,
                reason="The requested entity result is not at one row per inspected entity key",
                evidence=[f"Requested source: {target.table}; verified keys: {keys}"],
                repair="Aggregate the requested metric by a complete entity key, preserve that grain through joins, then rank; do not rank a global metric or repeated fact rows")
        shape = ctx.shapes.get(ctx.plan.output)
        labels = [physical(ctx.plan.output, name) for name in shape.fields] if shape else []
        identifies = any(origin and origin[0] == target_address for origin in labels)
        # A composite FK identifies an entity collectively; no individual
        # component is required to identify it on its own.
        identifies |= bool(shape and entity_columns(ctx.plan.output, shape.fields.keys()))
        if not identifies:
            yield Diagnostic(constraint="entity_grain", status=Status.INVALID,
                reason="The entity output does not identify the requested entities",
                repair="Project a discovered entity identifier or label through verified relationships")
