"""Live-schema relevance selection with relationship-preserving capacity fallback."""
from copy import deepcopy
import re


def select_planning_schema(question, schema, *, history=None, required_sources=(), compact=False):
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.deterministic_planner import source_aliases, words
    if history and not compact:
        return schema  # Callers supply relevant history; retain its full scope.
    from agent.planner import QueryPlanner
    if history and QueryPlanner._is_contextual_followup(question):
        question += " " + " ".join(str(m.get("content", "")) for m in history if m.get("role") == "user")
    from agent.reasoning.calendar_comparison import calendar_operation_scope
    operation = calendar_operation_scope(schema, question)
    if operation and not required_sources:
        policy, layout = operation
        return _select_sources(schema, {(source.kind, source.source_id, source.table) for source in (policy.metric.source, layout.entity)})
    if re.search(r"\b(all|every|across|both|other|sources|databases|spreadsheets|files|sheets|join|combine)\b", question, re.I) and (
            not compact or re.search(r"\b(?:all|every)\s+(?:available\s+)?(?:sources|databases|spreadsheets|files|sheets|tables)\b", question, re.I)):
        return schema
    def stem(tokens):
        return tuple(token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens)
    catalog, tokens = source_catalog(schema), stem(words(question))
    matched, alias_owners = set(), {}
    for source, metadata in catalog:
        key = (source.kind, source.source_id, source.table)
        for alias in source_aliases(source, metadata):
            alias = stem(alias)
            if any(tokens[i:i + len(alias)] == alias for i in range(len(tokens) - len(alias) + 1)):
                alias_owners.setdefault(alias, set()).add(key)
                matched.add(key)
    if not matched or compact:
        for source, metadata in catalog:
            for column in metadata.get("columns", {}):
                alias = stem(words(column))
                if alias and any(tokens[i:i + len(alias)] == alias for i in range(len(tokens) - len(alias) + 1)):
                    matched.add((source.kind, source.source_id, source.table))
    matched.update((source.kind, source.source_id, source.table) for source in required_sources)
    if not matched:
        return schema
    edges = []
    for dbid, db in ((schema.get("sql") or {}).get("databases") or {}).items():
        edges += [(('sql', dbid, r['from_table']), ('sql', dbid, r['to_table'])) for r in db.get("relationships", [])]
    for relation in schema.get("verified_relationships", []):
        ends = [relation[end]["source"] for end in ("left", "right")]
        edges.append(tuple((e["kind"], e["source_id"], e["table"]) for e in ends))
    if compact:
        # Retain every shortest bridge between candidates, including tied paths.
        # Missing dependency evidence expands this scope on the next proposal.
        from collections import deque
        adjacency = {}
        for left, right in edges:
            adjacency.setdefault(left, set()).add(right)
            adjacency.setdefault(right, set()).add(left)
        def distances(start):
            found, queue = {start: 0}, deque([start])
            while queue:
                current = queue.popleft()
                for neighbor in adjacency.get(current, ()):
                    if neighbor not in found:
                        found[neighbor] = found[current] + 1
                        queue.append(neighbor)
            return found
        seeds = sorted(matched)
        paths = {seed: distances(seed) for seed in seeds}
        for index, start in enumerate(seeds):
            for end in seeds[index + 1:]:
                length = paths[start].get(end)
                if length is not None:
                    matched.update(node for node, depth in paths[start].items()
                                   if depth + paths[end].get(node, float("inf")) == length)
        return _select_sources(schema, matched)
    changed = True
    while changed:
        changed = False
        for left, right in edges:
            if (left in matched or right in matched) and not {left, right} <= matched:
                matched.update((left, right)); changed = True
    return _select_sources(schema, matched)


def _select_sources(schema, matched):
    selected = deepcopy(schema)
    for dbid in list((selected.get("sql") or {}).get("databases", {})):
        db = selected["sql"]["databases"][dbid]
        db["tables"] = {name: table for name, table in db.get("tables", {}).items() if ("sql", dbid, name) in matched}
        db["relationships"] = [r for r in db.get("relationships", []) if r["from_table"] in db["tables"] and r["to_table"] in db["tables"]]
        if not db["tables"]:
            del selected["sql"]["databases"][dbid]
    selected["excel"] = {name: table for name, table in selected.get("excel", {}).items() if ("excel", name, name) in matched}
    if "verified_relationships" in selected:
        selected["verified_relationships"] = [relation for relation in selected["verified_relationships"]
            if all(tuple(relation[end]["source"][key] for key in ("kind", "source_id", "table")) in matched for end in ("left", "right"))]
    # Keep all verified definitions. Removing an apparently unrelated definition
    # could change a business calculation without any schema identifier overlap.
    return selected
