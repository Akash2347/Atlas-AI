"""Result contracts, checked before exposing result rows."""
from datetime import date, datetime, time
from decimal import Decimal


class ResultVerificationError(ValueError):
    pass


def proven_row_bound(plan):
    """An upper bound established by operations, never a model assertion."""
    indexed, current, seen, bound = {n.id: n for n in plan.nodes}, plan.output, set(), None
    while current in indexed and current not in seen:
        seen.add(current)
        node = indexed[current]
        if node.limit is not None:
            bound = min(bound, node.limit) if bound is not None else node.limit
        if node.kind == "aggregate" and not node.group_by:
            return min(bound, 1) if bound is not None else 1
        if node.kind == "join" or len(node.inputs) != 1:
            break
        current = node.inputs[0]
    return bound


def complete_row_limit(plan):
    """A real analytical limit survives unary row-preserving/narrowing nodes."""
    limits = [plan.contract.max_rows] if plan.contract.max_rows is not None else []
    indexed, current, visited = {n.id: n for n in plan.nodes}, plan.output, set()
    while current in indexed and current not in visited:
        visited.add(current)
        node = indexed[current]
        if node.limit is not None:
            limits.append(node.limit)
        if len(node.inputs) != 1 or node.kind in {"join", "aggregate"}:
            break
        current = node.inputs[0]
    return min(limits) if limits else None


def verify_result(plan, result):
    rows = result.get("rows")
    if not isinstance(rows, list) or result.get("row_count") != len(rows):
        raise ResultVerificationError("Execution returned an invalid result envelope")
    contract = plan.contract
    complete_count = result.get("total_row_count", len(rows))
    limit = complete_row_limit(plan)
    if not result.get("_partial_batch") and (complete_count < contract.min_rows or (limit is not None and complete_count > limit)):
        raise ResultVerificationError("Output row count violates its contract")
    fields = {f.name: f for f in contract.fields}
    indexed = {n.id: n for n in plan.nodes}
    def is_count(node_id, name):
        node = indexed[node_id]
        expression = next((e.expression for e in node.expressions if e.name == name), None)
        if expression is None and len(node.inputs) == 1:
            return is_count(node.inputs[0], name)
        if expression and expression.kind == "column":
            return is_count(expression.ref, expression.name)
        return bool(expression and expression.kind == "aggregate" and expression.op in {"count", "count_distinct"})
    counts = {name for name in fields if is_count(plan.output, name)}
    # Empty results must still report projected fields.
    if not rows and set(result.get("columns", [])) != fields.keys():
        raise ResultVerificationError("Empty result has no verified output metadata")
    for row in rows:
        if set(row) != fields.keys():
            raise ResultVerificationError("Required output fields are absent or unexpected")
        for name, field in fields.items():
            value = row[name]
            if value is None:
                if not field.nullable:
                    raise ResultVerificationError(f"Unexpected NULL in {name}")
                continue
            valid = True
            if field.dtype in {"number", "integer"}:
                # Existing JSON normalization preserves huge Decimal values as strings.
                try:
                    number = Decimal(str(value))
                    valid = not isinstance(value, bool) and number.is_finite()
                    if field.dtype == "integer":
                        valid &= number == number.to_integral_value()
                except Exception:
                    valid = False
            elif field.dtype == "string":
                valid = isinstance(value, str)
            elif field.dtype == "boolean":
                valid = isinstance(value, bool) or type(value) is int and value in (0, 1)
            elif field.dtype in {"date", "datetime"}:
                try:
                    datetime.fromisoformat(str(value))
                except ValueError:
                    valid = isinstance(value, (date, datetime))
            elif field.dtype == "time":
                try: time.fromisoformat(str(value))
                except ValueError: valid = isinstance(value, time)
            if not valid:
                raise ResultVerificationError(f"Output type violates contract for {name}")
            if name in counts and Decimal(str(value)) < 0:
                raise ResultVerificationError("COUNT result violates the nonnegative numerical invariant")
    if contract.unique_grain:
        keys = [tuple(row[k] for k in contract.grain) for row in rows]
        if len(set(keys)) != len(keys):
            raise ResultVerificationError("Output contains duplicate records at the requested grain")
    sources = [n.source.model_dump() for n in plan.nodes if n.source]
    result["provenance"] = sources
    result["assumptions"] = [d.text for d in plan.definitions if d.origin == "assumption"]
    calendar_units = {value.unit for node in plan.nodes if node.predicate for value in node.predicate.walk()
                      if value.kind == "date" and value.op == "date_trunc" and value.unit in {"month", "year"}}
    result["assumptions"].extend("Calendar " + unit + " boundaries are used for period filters." for unit in sorted(calendar_units))
    if any(value.kind == "window" and value.op == "row_number" and value.partition_by and len(value.order_by) > 1
           for node in plan.nodes for named in node.expressions for value in named.expression.walk()):
        result["assumptions"].append("Equal primary sort values are resolved by the remaining verified ordering fields.")
    result["limitations"] = list(result.get("limitations") or []) + (["Legacy caller requested a limited preview"] if result.get("truncated") else [])
    result["verification"] = {"status": "VERIFIED", "plan_fingerprint": plan.fingerprint(),
                              "scope": "Schema, IR constraints, compilation integrity and output contract"}
    return result
