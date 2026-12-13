"""Complexity classification derived from a typed operation graph, not keywords."""
def classify_plan(plan):
    sources = {(n.source.kind, n.source.source_id, n.source.table) for n in plan.nodes if n.source}
    joins = [n for n in plan.nodes if n.kind == "join"]
    return {"kind": "multi_table" if len(sources) > 1 else "single_table", "source_count": len(sources),
            "join_count": len(joins), "operation_count": len(plan.nodes),
            "quality_policy": "verified constraints first; deterministic local repair before bounded model alternatives"}
