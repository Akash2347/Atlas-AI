"""Composable structural checks. Evidence proves schema/IR properties, not NL truth."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
import re

from agent.compilation.dialect_registry import CapabilityError, get_adapter
from agent.compilation.operator_registry import (
    AGGREGATES,
    BOOLEANS,
    COMPARISONS,
    PERCENT_UNITS,
    STATISTICS,
    UNIT_SECONDS,
    valid_signature,
)
from agent.reasoning.analytical_ir import AnalyticalPlan, Expression
from agent.reasoning.graph_builder import ancestors, column_identity, scalar_broadcast
from agent.verification.constraint_registry import (
    ConstraintRegistry,
    Diagnostic,
    Status,
)


def type_family(value):
    text = str(value).casefold()
    if any(t in text for t in ("datetime", "timestamp")):
        return "datetime"
    if "date" in text:
        return "date"
    if text.strip().split("(")[0] == "time":
        return "time"
    if "bool" in text or text == "bit":
        return "boolean"
    if "int" in text:
        return "integer"
    if any(t in text for t in ("float", "double", "real", "decimal", "numeric", "number", "money")):
        return "number"
    if any(t in text for t in ("str", "char", "text", "object", "clob", "enum")):
        return "string"
    return "unknown"


NUMERIC = {"integer", "number"}


@dataclass
class FieldInfo:
    dtype: str
    nullable: bool = True
    provenance: set[tuple] = field(default_factory=set)
    multiplied: bool = False
    unit: str | None = None


@dataclass
class Shape:
    fields: dict[str, FieldInfo] = field(default_factory=dict)
    keys: list[frozenset[str]] = field(default_factory=list)
    # Count(*) can be multiplied even when no particular field is selected.
    fanout: bool = False


@dataclass
class Context:
    plan: AnalyticalPlan
    schema: dict
    question: str = ""
    history: list = field(default_factory=list)
    shapes: dict[str, Shape] = field(default_factory=dict)
    errors: dict[str, list[Diagnostic]] = field(default_factory=dict)
    metric_equivalences: dict = field(default_factory=dict)

    def error(self, constraint, node, reason, status=Status.INVALID, repair=None, evidence=None, category=None,
              *, expected=None, observed=None, expression=None, deterministic_repair_possible=None):
        self.errors.setdefault(constraint, []).append(Diagnostic(
            constraint=constraint, node=node.id if node else None,
            requirement=(node.requirements[0] if node and node.requirements else None),
            status=status, reason=reason, repair=repair or "Correct the affected operation using physical schema evidence, or provide the missing definition",
            category=category,
            expected=expected, observed=observed, expression=expression,
            deterministic_repair_possible=deterministic_repair_possible,
            evidence=evidence or ([f"Operation {node.id}: {node.kind}; inputs={node.inputs}"] if node else ["Checked the final output contract and supplied definitions"])))

    def source_metadata(self, source):
        if source.kind == "sql":
            db = ((self.schema.get("sql") or {}).get("databases") or {}).get(source.source_id)
            return ((db or {}).get("tables") or {}).get(source.table), db
        sheet = (self.schema.get("excel") or {}).get(source.source_id)
        return (sheet if source.source_id == source.table else None), sheet


def compatible(left, right):
    return left == right or {left, right} <= NUMERIC or {left, right} <= {"date", "datetime"}


def expression_type(expr: Expression, ctx: Context, node) -> FieldInfo:
    def fail(reason, constraint="type_compatibility", status=Status.INVALID):
        ctx.error(constraint, node, reason, status)
    if expr.kind == "column":
        shape = ctx.shapes.get(expr.ref, Shape())
        if expr.ref not in node.inputs or expr.name not in shape.fields:
            ctx.error("schema_reference", node, f"Column {expr.ref}.{expr.name} is absent from the immediate input",
                evidence=[f"Immediate inputs: {node.inputs}"] +
                         [f"Available columns at {dep}: {sorted(ctx.shapes.get(dep, Shape()).fields)}" for dep in node.inputs],
                repair="Reference an available immediate-input field, carry an existing ancestor projection, or supply an explicit verified join; never bypass grouping")
            return FieldInfo("unknown")
        value = shape.fields[expr.name]
        return FieldInfo(value.dtype, value.nullable, set(value.provenance), value.multiplied, value.unit)
    if expr.kind == "literal":
        value = expr.value
        if expr.unit and (not isinstance(value, (int, float)) or isinstance(value, bool) or expr.unit not in UNIT_SECONDS.keys() | PERCENT_UNITS.keys()):
            ctx.error("time_window", node, "Duration literals require numeric values and fixed elapsed-time units; calendar durations require an anchor")
        if expr.literal_type:
            return FieldInfo(expr.literal_type, nullable=False)
        return FieldInfo("boolean" if isinstance(value, bool) else "integer" if isinstance(value, int)
                         else "number" if isinstance(value, float) else "string" if isinstance(value, str)
                         else "unknown", nullable=value is None, unit=expr.unit)
    if not valid_signature(expr.kind, expr.op, len(expr.args)):
        fail(f"Unsupported operator/arity: {expr.kind}.{expr.op}", "operator_signature")
        return FieldInfo("unknown")
    args = [expression_type(a, ctx, node) for a in expr.args]
    for e in expr.partition_by + [o.expression for o in expr.order_by]:
        expression_type(e, ctx, node)
    provenance = set().union(*(a.provenance for a in args))
    multiplied = any(a.multiplied for a in args)
    dtype = args[0].dtype if args else "integer"
    nullable = any(a.nullable for a in args)
    unit = args[0].unit if args else None
    if expr.kind == "conditional":
        if args[0].dtype != "boolean":
            fail("Conditional expression requires a boolean predicate")
        branches = [value for value, operand in zip(args[1:], expr.args[1:])
                    if not (operand.kind == "literal" and operand.value is None)]
        if len(branches) == 2 and not compatible(branches[0].dtype, branches[1].dtype):
            fail("Conditional branches require compatible inspected types")
        if len(branches) == 2 and branches[0].unit != branches[1].unit:
            # No conversion is implied by choosing one of two values.
            if not any(operand.kind == "literal" and operand.unit is None for operand in expr.args[1:]):
                fail("Conditional branches require identical verified units")
        dtype = "number" if len(branches) == 2 and {b.dtype for b in branches} <= NUMERIC else branches[0].dtype if branches else "unknown"
        unit = branches[0].unit if branches else None
        if len(branches) == 2 and expr.args[1].kind == "literal" and expr.args[1].unit is None:
            unit = branches[1].unit
        nullable = any(value.nullable for value in args[1:])
    if expr.op in {"add", "sub"} and expr.args[0].kind == "literal" and unit is None:
        unit = args[1].unit
    if expr.op in {"mul", "div"} and len(args) == 2:
        from agent.verification.question_constraints import metric_unit_dimensions
        try:
            dimensions = [metric_unit_dimensions(a.unit if a.unit is not None else "" if operand.kind == "literal" else None)
                          for a, operand in zip(args, expr.args)]
            unit = None
            if all(value is not None for value in dimensions):
                powers = dict(dimensions[0])
                for key, power in dimensions[1].items():
                    powers[key] = powers.get(key, 0) + (-power if expr.op == "div" else power)
                numerator = [key for key in sorted(powers) for _ in range(max(powers[key], 0))]
                denominator = [key for key in sorted(powers) for _ in range(max(-powers[key], 0))]
                unit = ("*".join(numerator) or "1") + "".join("/" + key for key in denominator)
                if unit == "1": unit = "ratio"
                if (expr.op == "mul" and multiplied and not denominator
                        and all(any(power < 0 for power in dimensions[i].values())
                                for i, arg in enumerate(args) if arg.multiplied)):
                    # Replicated rates may be weighted by an unmultiplied quantity, unlike duplicated amounts.
                    multiplied = False
        except ValueError:
            fail("Unsupported inspected unit notation")
    if expr.op in COMPARISONS | {"add", "sub"} and len(args) == 2:
        units = [a.unit for a in args]
        if all(units) and units[0] != units[1] and not (set(units) <= UNIT_SECONDS.keys() or set(units) <= PERCENT_UNITS.keys()):
            fail("Expression operands have incompatible verified units")
        if expr.op in COMPARISONS and expr.args[1].kind == "literal" and expr.args[1].unit in UNIT_SECONDS and not units[0]:
            fail("Duration comparison requires a verified measure unit")
        if expr.op in COMPARISONS and any(unit in PERCENT_UNITS for unit in units) and not all(units):
            fail("Percentage comparison requires a verified metric scale; a numeric column alone does not establish ratio versus percent")
    if expr.kind == "aggregate":
        if len(expr.args) == 1 and expr.args[0].kind == "column":
            operand = expr.args[0]
            identity = column_identity(ctx.plan, operand.ref, operand.name)
            origin = next((candidate for candidate in ctx.plan.nodes if identity and candidate.id == identity[0]), None)
            if origin and origin.source:
                metadata, _ = ctx.source_metadata(origin.source)
                details = (metadata or {}).get("columns", {}).get(identity[1], {})
                allowed = details.get("allowed_aggregations") if isinstance(details, dict) else None
                operation = "count_distinct" if expr.op == "count" and expr.distinct else expr.op
                if allowed is not None and (not isinstance(allowed, list) or operation not in allowed):
                    fail("Aggregation violates inspected source measure constraints", "grain_consistency")
        if expr.op in STATISTICS and expr.distinct:
            fail("Statistical DISTINCT requires an explicit deduplication stage", "backend_capability")
        if (expr.distinct or expr.op == "count_distinct") and not expr.args:
            fail("DISTINCT aggregates require an explicit expression", "grain_consistency")
        if node.kind != "aggregate":
            fail("Aggregations require an aggregation node", "grain_consistency")
        if any(e.kind in {"aggregate", "window"} for a in expr.args for e in a.walk()):
            fail("Nested aggregates/windows require separate graph nodes", "grain_consistency")
        if (multiplied or (not args and any(ctx.shapes.get(i, Shape()).fanout for i in node.inputs))) and expr.op in {"sum", "avg", "count"} | STATISTICS:
            fail("Aggregation consumes multiplied join rows; aggregate before joining", "join_cardinality",
                 Status.UNRESOLVED)
        multiplied = False
    if expr.op in {"sum", "avg", "add", "sub", "mul", "div", "round", "mod", "neg", "abs"} | STATISTICS:
        if any(a.dtype not in NUMERIC for a in args):
            fail("Numeric operation requires inspected numeric inputs")
        dtype = "number"
    if expr.op in {"round", "mod"}:
        if args[1].dtype != "integer" or expr.op == "mod" and args[0].dtype != "integer":
            fail("Rounding precision and remainder operands require integer counts")
        if expr.op == "mod": dtype, nullable = "integer", True
    if expr.op in COMPARISONS - {"is_null", "is_not_null"}:
        if len(args) == 2 and not compatible(args[0].dtype, args[1].dtype):
            date_string = args[0].dtype in {"date", "datetime"} and expr.args[1].kind == "literal"
            if date_string:
                try:
                    datetime.fromisoformat(str(expr.args[1].value))
                except ValueError:
                    fail("Date comparison requires ISO date/time literals")
            elif "unknown" not in {a.dtype for a in args}:
                fail("Comparison inputs have incompatible types")
        if any(a.kind == "literal" and a.value is None for a in expr.args):
            fail("NULL comparisons must use is_null/is_not_null")
        dtype = "boolean"
        unit = None
    if expr.op in BOOLEANS:
        if any(a.dtype != "boolean" for a in args):
            fail("Boolean operation requires boolean inputs")
        dtype = "boolean"
    if expr.op in {"is_null", "is_not_null"}:
        dtype, nullable = "boolean", False
    if expr.op in {"lower", "upper"}:
        if dtype != "string":
            fail("Text operation requires string input")
    if expr.op in {"count", "count_distinct", "rank", "dense_rank", "row_number"}:
        dtype, nullable = "integer", False
        unit = "count"
    if expr.op in {"var_samp", "var_pop"}: unit = unit + "^2" if unit else None
    if expr.op == "corr": unit = "ratio"
    if expr.op == "div" and len(args) == 2 and ((args[0].unit == args[1].unit) or (args[0].provenance and args[0].provenance == args[1].provenance)):
        unit = "ratio"
    if expr.op == "coalesce" and len(args) == 2:
        if not compatible(args[0].dtype, args[1].dtype) and "unknown" not in {a.dtype for a in args}:
            fail("COALESCE inputs have incompatible types")
        nullable = all(a.nullable for a in args)
        if dtype == "unknown":
            dtype = args[1].dtype
    if expr.kind == "date" and expr.op == "date_parse":
        if args[0].dtype != "string" or expr.args[1].kind != "literal" or expr.args[1].value not in {"YYYY-MM-DD", "%Y-%m-%d"}:
            fail("Text date parsing currently requires an explicit ISO YYYY-MM-DD format", "time_window", Status.UNRESOLVED)
        supplied = ctx.question + "\n" + "\n".join(str(m.get("content", "")) for m in ctx.history if m.get("role") == "user")
        supplied += "\n" + "\n".join(d.text for d in ctx.plan.definitions if d.id in node.definitions and d.origin in {"question", "context", "metadata"})
        if not any(fmt in supplied for fmt in ("YYYY-MM-DD", "%Y-%m-%d")):
            fail("Specify and verify the text date format before parsing this column", "time_window", Status.UNRESOLVED)
        dtype, nullable = "date", True
    elif expr.kind == "date":
        if not expr.unit and expr.op not in {"time_of_day", "elapsed_seconds"}:
            fail("Date operations require an explicit unit", "time_window")
        if dtype not in {"date", "datetime"}:
            fail("Date operation requires a typed date column, not inferred text dates")
        if expr.op == "date_add" and len(args) == 2 and args[1].dtype != "integer":
            fail("Date offset must be an integer; fractional calendar offsets are undefined")
        if expr.op == "date_diff" and len(args) == 2 and args[1].dtype not in {"date", "datetime"}:
            fail("Date difference requires date operands")
        if expr.op in {"date_part", "date_diff"}:
            dtype = "integer"
        elif expr.op == "time_of_day":
            if dtype != "datetime": fail("Time-of-day requires a timestamp, not a date label")
            dtype, unit = "time", None
        elif expr.op == "elapsed_seconds":
            if len(args) != 2 or any(a.dtype != "datetime" for a in args):
                fail("Elapsed duration requires two timestamps; date labels do not establish elapsed time")
            dtype, unit = "number", "second"
        elif expr.op == "date_add" and expr.unit in {"hour", "minute", "second"}:
            dtype = "datetime"
    if expr.kind == "window":
        children = expr.args + expr.partition_by + [order.expression for order in expr.order_by]
        if any(e.kind in {"window", "aggregate"} for arg in children for e in arg.walk()):
            fail("Nested windows/aggregates require separate dependency nodes", "grain_consistency")
        if node.kind == "aggregate":
            fail("Window calculations require a separate projection after aggregation", "grain_consistency")
        if expr.op in {"rank", "dense_rank", "row_number", "lag", "lead"} and not expr.order_by:
            fail("Ordered window requires explicit ordering", "time_window")
        if expr.frame_start is not None and expr.frame_end is not None and expr.frame_start > expr.frame_end:
            fail("Window frame start follows frame end", "time_window")
        if expr.op in {"lag", "lead"}:
            nullable = True
        ordered_rows = expr.op in {"row_number", "lag", "lead"} or (expr.op in AGGREGATES and
                       (expr.frame_start is not None or expr.frame_end is not None))
        if ordered_rows:
            terms = expr.partition_by + [o.expression for o in expr.order_by]
            refs = {term.ref for term in terms if term.kind == "column"}
            unique = False
            if len(refs) == 1 and all(term.kind == "column" for term in terms):
                columns = {term.name for term in terms}
                unique = any(key <= columns for key in ctx.shapes.get(next(iter(refs)), Shape()).keys)
            if not expr.order_by or not unique:
                fail("Ordered row windows require a verified unique order or an explicit tie-breaker", "grain_consistency", Status.UNRESOLVED)
    if expr.op in {"sum", "avg", "min", "max", "div"} | STATISTICS:
        nullable = True
    return FieldInfo(dtype, nullable, provenance, multiplied, unit)


def _join_pairs(expr):
    if expr is None:
        return []
    if expr.op == "and":
        return [p for a in expr.args for p in _join_pairs(a)]
    if expr.op == "eq" and len(expr.args) == 2 and all(a.kind == "column" for a in expr.args):
        return [(expr.args[0], expr.args[1])]
    return []


def _relationship_evidence(ctx, node, pairs):
    left, right = node.inputs
    # Compare full composite-key sets against inspected relationships.
    physical = []
    for a, b in pairs:
        if a.ref == right and b.ref == left:
            a, b = b, a
        if a.ref != left or b.ref != right:
            continue
        ap = ctx.shapes[left].fields.get(a.name, FieldInfo("unknown")).provenance
        bp = ctx.shapes[right].fields.get(b.name, FieldInfo("unknown")).provenance
        if len(ap) != 1 or len(bp) != 1:
            return False
        physical.append((next(iter(ap)), next(iter(bp))))
    if not physical or len(physical) != len(pairs):
        return False
    # Independently grouped fragments on the same verified physical keys.
    if all(a == b for a, b in physical):
        return True
    for rel in ctx.schema.get("verified_relationships", []):
        left, right = rel["left"], rel["right"]
        a, b = left["source"], right["source"]
        expected = {((a["kind"], a["source_id"], a["table"], x),
                     (b["kind"], b["source_id"], b["table"], y))
                    for x, y in zip(left["columns"], right["columns"])}
        if set(physical) == expected or {(b, a) for a, b in physical} == expected:
            return True
    for db in ((ctx.schema.get("sql") or {}).get("databases") or {}).values():
        for rel in db.get("relationships") or []:
            expected = set(zip(rel.get("from_columns") or [], rel.get("to_columns") or []))
            for reverse in (False, True):
                oriented = [(b, a) if reverse else (a, b) for a, b in physical]
                if all(a[0] == b[0] == "sql" and a[1] == b[1] and
                       a[2] == rel.get("from_table") and b[2] == rel.get("to_table") for a, b in oriented):
                    # Ensure the relationship belongs to this exact connection.
                    source_db = ((ctx.schema.get("sql") or {}).get("databases") or {}).get(oriented[0][0][1])
                    if source_db is db and {(a[3], b[3]) for a, b in oriented} == expected:
                        return True
    return False


def _relationship_path_exists(ctx, pairs):
    """Distinguish a wrong proposed join from genuinely missing metadata."""
    graph = {}
    def edge(left, right):
        graph.setdefault(left, set()).add(right)
        graph.setdefault(right, set()).add(left)
    for dbid, db in ((ctx.schema.get("sql") or {}).get("databases") or {}).items():
        for rel in db.get("relationships") or []:
            if rel.get("from_columns") and len(rel["from_columns"]) == len(rel.get("to_columns") or []):
                edge(("sql", str(dbid), rel["from_table"]), ("sql", str(dbid), rel["to_table"]))
    for rel in ctx.schema.get("verified_relationships", []):
        left, right = rel["left"]["source"], rel["right"]["source"]
        edge(tuple(left[k] for k in ("kind", "source_id", "table")),
             tuple(right[k] for k in ("kind", "source_id", "table")))
    for a, b in pairs:
        ap = ctx.shapes.get(a.ref, Shape()).fields.get(a.name, FieldInfo("unknown")).provenance
        bp = ctx.shapes.get(b.ref, Shape()).fields.get(b.name, FieldInfo("unknown")).provenance
        if len(ap) != 1 or len(bp) != 1:
            return False
        start, target = next(iter(ap))[:3], next(iter(bp))[:3]
        visited, pending = set(), [start]
        while pending:
            item = pending.pop()
            if item in visited:
                continue
            visited.add(item)
            pending.extend(graph.get(item, set()) - visited)
        if target not in visited:
            return False
    return bool(pairs)


def build_shapes(ctx):
    for node in ctx.plan.topological():
        if node.source and node.kind != "source":
            ctx.error("dependency_validity", node, "Only source nodes can declare source references")
        required_inputs = 0 if node.kind == "source" else 2 if node.kind == "join" else 1
        if len(node.inputs) != required_inputs or len(set(node.inputs)) != len(node.inputs):
            ctx.error("dependency_validity", node, "Incorrect input count or repeated input")
            ctx.shapes[node.id] = Shape()
            continue
        if node.kind == "source":
            metadata, _ = ctx.source_metadata(node.source) if node.source else (None, None)
            if metadata is None:
                ctx.error("schema_reference", node, "Unknown source identity or physical table")
                ctx.shapes[node.id] = Shape()
                continue
            fields, primary = {}, []
            for name, info in (metadata.get("columns") or {}).items():
                info = info if isinstance(info, dict) else {"type": info}
                fields[name] = FieldInfo(type_family(info.get("type")), info.get("nullable", True) is not False,
                                        {(node.source.kind, node.source.source_id, node.source.table, name)}, unit=info.get("unit"))
                if info.get("primary_key", info.get("pk", False)):
                    primary.append(name)
            keys = [frozenset(primary)] if primary and metadata.get("primary_key_is_unique") is not False else []
            for key in (metadata.get("unique_constraints") or []):
                columns = key.get("column_names") or []
                if columns and not key.get("is_filtered") and all(c in fields and not fields[c].nullable for c in columns):
                    keys.append(frozenset(columns))
            ctx.shapes[node.id] = Shape(fields, keys)
            if node.expressions or node.predicate:
                ctx.error("dependency_validity", node, "Source nodes cannot hide projections/filters")
            if node.inputs or node.order_by or node.group_by or node.limit or node.duplicates != "preserve" or node.nulls != "preserve" or node.missing != "preserve":
                ctx.error("dependency_validity", node, "Source nodes must contain only discovery references; use explicit relational nodes")
            continue
        incoming = ctx.shapes.get(node.inputs[0], Shape())
        fields = {e.name: expression_type(e.expression, ctx, node) for e in node.expressions}
        if len(fields) != len(node.expressions):
            ctx.error("output_contract", node, "Duplicate output aliases")
        if node.predicate:
            typ = expression_type(node.predicate, ctx, node)
            if typ.dtype != "boolean":
                ctx.error("type_compatibility", node, "Predicate must be boolean", expected="boolean predicate",
                    observed={"dtype": typ.dtype, "expression": node.predicate.model_dump(mode="json", exclude_defaults=True),
                              "inputs": {key: sorted(ctx.shapes[key].fields) for key in node.inputs}},
                    expression="predicate", deterministic_repair_possible=False)
            if any(e.kind in {"aggregate", "window"} for e in node.predicate.walk()):
                ctx.error("grain_consistency", node, "Predicate cannot contain aggregate/window; use an earlier node")
        for order in node.order_by:
            expression_type(order.expression, ctx, node)
        if node.kind in {"filter", "compare"} and node.predicate is None:
            ctx.error("dependency_validity", node, "Filter/comparison requires predicate")
        if node.kind == "limit" and node.limit is None:
            ctx.error("dependency_validity", node, "Limit node requires an explicit limit")
        if node.kind == "sort" and not node.order_by:
            ctx.error("dependency_validity", node, "Sort node requires explicit ordering")
        if node.kind not in {"filter", "compare", "join"} and node.predicate:
            ctx.error("dependency_validity", node, "Predicate is only valid on filters/comparisons/joins")
        if node.group_by and node.kind != "aggregate":
            ctx.error("grain_consistency", node, "Grouping requires an aggregate node")
        keys, fanout = [], incoming.fanout
        if node.kind == "join":
            right = ctx.shapes.get(node.inputs[1], Shape())
            pairs = _join_pairs(node.predicate)
            if not scalar_broadcast(ctx.plan, node) and not _relationship_evidence(ctx, node, pairs):
                malformed_predicate = not pairs
                missing_input = any(e.ref not in ctx.shapes or e.name not in ctx.shapes[e.ref].fields
                                    for pair in pairs for e in pair)
                known_path = not missing_input and _relationship_path_exists(ctx, pairs)
                ctx.error("join_relationship", node,
                    "Join predicate lacks a column equality; rebuild it using complete inspected keys" if malformed_predicate else
                    "Join keys are absent from logical inputs; repair their projections or aggregation grain" if missing_input else
                    "The proposed join omits or contradicts an inspected relationship path" if known_path else
                    "Join path is not established by inspected metadata or identical lineage",
                    Status.INVALID if malformed_predicate or missing_input or known_path else Status.UNRESOLVED,
                    "Repair the logical inputs using the complete inspected keys and bridge relationships" if malformed_predicate or missing_input or known_path else
                    "Use a declared complete relationship or request verified relationship metadata")
            left_cols, right_cols = set(), set()
            for a, b in pairs:
                if a.ref == node.inputs[1]:
                    a, b = b, a
                left_cols.add(a.name)
                right_cols.add(b.name)
            lu = any(k <= left_cols for k in incoming.keys)
            ru = any(k <= right_cols for k in right.keys)
            cardinality = "one_to_one" if lu and ru else "many_to_one" if ru else "one_to_many" if lu else "many_to_many"
            if node.cardinality != "unknown" and node.cardinality != cardinality:
                ctx.error("join_cardinality", node, "Declared cardinality contradicts verified unique keys")
            if node.join_type not in {"semi", "anti"} and not lu and not ru:
                ctx.error("join_cardinality", node, "Many-to-many join lacks a verified aggregation grain", Status.UNRESOLVED)
            for expression in node.expressions:
                refs = {e.ref for e in expression.expression.walk() if e.kind == "column"}
                if node.join_type in {"semi", "anti"} and refs - {node.inputs[0]}:
                    ctx.error("missing_preservation", node, "Semi/anti joins may only project preserved-side fields")
                info = fields[expression.name]
                info.multiplied |= (node.join_type not in {"semi", "anti"} and
                                    ((node.inputs[0] in refs and not ru) or (node.inputs[1] in refs and not lu)))
                if node.join_type == "full" or (node.join_type == "left" and node.inputs[1] in refs) or (node.join_type == "right" and node.inputs[0] in refs):
                    info.nullable = True
                if node.join_type in {"inner", "semi"} and expression.expression.kind == "column":
                    value = expression.expression
                    if any(value == column for pair in pairs for column in pair):
                        info.nullable = False  # SQL equality matches exclude NULL keys.
            fanout = ((incoming.fanout or not ru) if node.join_type in {"inner", "left"}
                      else (right.fanout or not lu) if node.join_type == "right"
                      else (incoming.fanout or right.fanout or not (lu and ru)))
            if node.join_type in {"semi", "anti"}:
                fanout = incoming.fanout
            # Preserve uniqueness only on the unmultiplied side.
            for ref, shape, preserved in ((node.inputs[0], incoming, (ru and node.join_type in {"inner", "left"}) or node.join_type in {"semi", "anti"}),
                                          (node.inputs[1], right, lu and node.join_type in {"inner", "right"})):
                mapping = {e.expression.name: e.name for e in node.expressions if e.expression.kind == "column" and e.expression.ref == ref}
                if preserved:
                    keys += [frozenset(mapping[c] for c in k) for k in shape.keys if k <= mapping.keys()]
        elif node.kind == "aggregate":
            from agent.verification.grouping import verify_grouping
            keys, fanout = verify_grouping(ctx, node, fields), False
        else:
            mapping = {e.expression.name: e.name for e in node.expressions if e.expression.kind == "column"}
            keys = [frozenset(mapping[c] for c in k) for k in incoming.keys if k <= mapping.keys()]
        if not node.expressions and node.kind in {"filter", "compare", "sort", "limit", "output"}:
            fields, keys = incoming.fields.copy(), incoming.keys.copy()
        if not fields:
            ctx.error("output_contract", node, "Relational operation has no output fields")
        if node.duplicates == "distinct":
            keys.append(frozenset(fields))
        from agent.verification.temporal_verifier import selected_window_keys, selected_constant_keys
        keys.extend(selected_window_keys(ctx, node, fields))
        keys.extend(selected_constant_keys(ctx, node, fields, incoming.keys))
        # Invalid model group aliases are diagnostics, never certified keys.
        # Preserve the empty key used by genuine scalar aggregates.
        keys = [key for key in keys if key <= fields.keys()]
        if node.grain and (not set(node.grain) <= fields.keys() or not any(k <= set(node.grain) for k in keys)):
            ctx.error("grain_consistency", node, "Declared grain is not established by output keys", Status.UNRESOLVED)
        if node.nulls == "zero":
            ctx.error("business_definition", node, "Use explicit COALESCE expressions with supported definition evidence")
        if node.nulls == "ignore" and node.kind != "aggregate":
            ctx.error("business_definition", node, "Dropping NULL records requires an explicit verified filter", Status.UNRESOLVED)
        if node.missing == "error":
            ctx.error("missing_preservation", node, "Missing=error requires a data-quality precondition not currently supported", Status.UNRESOLVED)
        if node.missing == "drop":
            ctx.error("missing_preservation", node, "Represent dropping missing values as explicit verified filters", Status.UNRESOLVED)
        ctx.shapes[node.id] = Shape(fields, keys, fanout)


REGISTRY = ConstraintRegistry()
for _name in ("schema_reference", "type_compatibility", "dependency_validity", "grain_consistency",
              "join_relationship", "join_cardinality", "missing_preservation", "time_window", "business_definition", "backend_capability", "output_contract", "operator_signature", "defined_metric"):
    REGISTRY.register(_name)(lambda ctx, name=_name: iter(ctx.errors.get(name, [])))


@REGISTRY.register("requirement_coverage")
def coverage(ctx):
    plan = ctx.plan
    from agent.reasoning.clause_coverage import clause_diagnostics
    yield from clause_diagnostics(plan, ctx.question)
    from agent.reasoning.question_operations import verify_question_operations
    yield from verify_question_operations(ctx)
    from agent.verification.question_constraints import verify_question_constraints
    yield from verify_question_constraints(ctx)
    from agent.verification.quantitative_verifier import verify_quantitative
    yield from verify_quantitative(ctx)
    reachable = ancestors(plan, plan.output)
    reqs = {r.id for r in plan.requirements}
    for node in plan.nodes:
        if node.id not in reachable:
            ctx.error("dependency_validity", node, "Operation is disconnected from the final output")
        refs = set(node.requirements) | {r for e in node.expressions for r in e.requirements}
        if refs - reqs:
            yield Diagnostic(constraint="requirement_coverage", node=node.id, status=Status.INVALID,
                             reason="Node references unknown requirements")
    fields = ctx.shapes.get(plan.output, Shape()).fields
    from agent.verification.requirement_coverage import witnesses, missing_field_diagnostic
    for req in plan.requirements:
        outputs = set(req.outputs) | {f.name for f in plan.contract.fields if req.id in f.requirements}
        missing = outputs - fields.keys()
        for name in sorted(missing):
            yield missing_field_diagnostic(ctx, name, constraint="requirement_coverage", requirement=req.id)
        if not missing and not witnesses(ctx, req, outputs):
            yield Diagnostic(constraint="requirement_coverage", node=plan.output, requirement=req.id, status=Status.INVALID,
                             reason="Requirement has no executable semantic witness",
                             evidence=["Requirement kind: " + req.kind, "Required outputs: " + repr(sorted(outputs))],
                             repair="Implement the required operation using valid input fields; annotations and literal labels cannot establish coverage")
        if req.kind == "missing" and not any(n.kind == "join" and n.join_type in {"anti", "full"} for n in plan.nodes if n.id in reachable):
            yield Diagnostic(constraint="missing_preservation", requirement=req.id, status=Status.UNRESOLVED,
                             reason="Missing-record requirement needs a verified anti/full join")
        operations = [n for n in plan.nodes if n.id in reachable]
        if req.kind == "filter" and not any(n.kind in {"filter", "compare"} and n.predicate for n in operations):
            yield Diagnostic(constraint="requirement_coverage", requirement=req.id, status=Status.INVALID,
                             reason="Filter requirement has no executable predicate")
        if req.kind == "ranking" and not any(n.order_by or any(e.kind == "window" for v in n.expressions for e in v.expression.walk()) for n in operations):
            yield Diagnostic(constraint="requirement_coverage", requirement=req.id, status=Status.INVALID,
                             reason="Ranking requirement has no executable ordering")


def verify_plan(plan: AnalyticalPlan, schema: dict, question="", history=None):
    from agent.verification.question_constraints import metric_resolution_schema
    schema = metric_resolution_schema(question, schema)
    ctx = Context(plan, schema, question, history or [])
    build_shapes(ctx)
    for outcome in schema.get("metric_resolution_outcomes", []):
        if (outcome.get("concept_id") and outcome.get("concept_id") != "base.record_count"
                and outcome["outcome"] in {"AMBIGUOUS", "RESOLVED_INFERRED"} and not outcome["execution_authorized"]):
            ctx.error("business_definition", None,
                "Metric '" + outcome["requested_metric"] + "' requires a selected interpretation and explicit inference authorization",
                Status.UNRESOLVED, category="USER_AMBIGUITY", evidence=outcome["assumptions"],
                deterministic_repair_possible=False)
            
    for failure in schema.get("metric_resolution_failures", []):
        ctx.error("business_definition", None,
            "Metric '" + failure["requested_metric"] + "' lacks safe source evidence: " + "; ".join(failure["reasons"]),
            Status.UNRESOLVED, category="SCHEMA_RESOLUTION_FAILURE", deterministic_repair_possible=False,
            repair="Restore or correct the inspected operands, units or verified relationship; do not omit a declared operand")
    reachable = ancestors(plan, plan.output)
    for node in plan.nodes:
        if node.id not in reachable:
            ctx.error("dependency_validity", node, "Disconnected operation cannot contribute to the answer")
    definitions = {d.id: d for d in plan.definitions}
    from agent.verification.question_constraints import metric_expression_identity, _words
    resolutions = schema.get("metric_resolutions", [])
    ctx.metric_equivalences = {("field", metric["source"]["kind"], metric["source"]["source_id"],
        metric["source"]["table"], metric["computed_column"]):
        (Expression.model_validate(metric["row_expression"]), metric["source_bindings"])
        for metric in resolutions if metric["computed_column"]}
    resolved_values = set()
    math_evidence = {metric_expression_identity(plan, value, metric["source_bindings"], computed=ctx.metric_equivalences)
        for metric in resolutions for value in Expression.model_validate(metric["expression"]).walk()
        if value.op in {"add", "sub", "mul", "div"}}
    # A complete evidence-bound aggregate remains a defined calculation under
    # an intermediate alias. Metric-label authorization is checked separately.
    math_evidence.update(metric_expression_identity(plan, expression, metric["source_bindings"], computed=ctx.metric_equivalences)
        for metric in resolutions for root in [Expression.model_validate(metric["expression"])]
        for expression in [root, *[value for value in root.walk() if value.kind == "aggregate"]]
        if any(value.op in {"add", "sub", "mul", "div"} for value in expression.walk()))
    resolved_calculations = set()
    aliases = {"total", "mean", "average", "sum", "avg"}
    for node in plan.nodes:
        for named in node.expressions:
            identity = metric_expression_identity(plan, named.expression, computed=ctx.metric_equivalences)
            if identity in math_evidence: resolved_calculations.add((node.id, named.name))
            matches = [metric for metric in resolutions
                       if (set(_words(metric["requested_metric"])) - aliases == set(_words(named.name)) - aliases
                           or named.expression.kind != "column" and
                           {metric["id"], metric["definition_id"]}.intersection(node.definitions))]
            if not matches: continue
            if any(identity == metric_expression_identity(plan, Expression.model_validate(metric["expression"]), metric["source_bindings"], computed=ctx.metric_equivalences)
                   for metric in matches):
                if any(set(_words(metric["requested_metric"])) - aliases == set(_words(named.name)) - aliases
                       and identity == metric_expression_identity(plan, Expression.model_validate(metric["expression"]), metric["source_bindings"], computed=ctx.metric_equivalences)
                       for metric in matches):
                    resolved_values.add((node.id, named.name))
            elif (named.expression.kind != "column" and any(metric["resolution_type"] != "physical_measure" for metric in matches)
                    and not (node.kind in {"derive", "project"} and any(
                        expression.kind == "aggregate" and len(expression.args) == 1 and identity == metric_expression_identity(
                            plan, expression.args[0], metric["source_bindings"], computed=ctx.metric_equivalences)
                        for metric in matches for expression in [Expression.model_validate(metric["expression"])]))):
                ctx.error("defined_metric", node, "Metric expression contradicts its inspected semantic evidence",
                    evidence=["Requested metric: " + named.name],
                    repair="Use the resolved expression with its actual immediate-input bindings; do not substitute a different operator or operand")
    for metric in resolutions:
        expected = Expression.model_validate(metric["expression"])
        if expected.kind == "column": continue
        identity = metric_expression_identity(plan, expected, metric["source_bindings"], computed=ctx.metric_equivalences)
        if not any(metric_expression_identity(plan, named.expression, computed=ctx.metric_equivalences) == identity
                   for node in plan.nodes if node.id in reachable for named in node.expressions):
            ctx.error("defined_metric", None, "Resolved metric has no matching executable calculation",
                evidence=["Requested metric: " + metric["requested_metric"], "Evidence: " + metric["definition"]],
                repair="Construct the evidence-bound expression and aggregation at the requested grain")
    verified_metadata = schema.get("verified_definitions") or {}
    context = "\n".join(str(m.get("content", "")) for m in ctx.history if m.get("role") == "user")
    dimension_fields = {origin for node in plan.nodes if node.source
                        for key in ctx.shapes[node.id].keys for name in key
                        for origin in ctx.shapes[node.id].fields[name].provenance}
    for dbid, database in schema.get("sql", {}).get("databases", {}).items():
        for relation in database.get("relationships", []):
            dimension_fields.update(("sql", str(dbid), relation["from_table"], name) for name in relation["from_columns"])
            dimension_fields.update(("sql", str(dbid), relation["to_table"], name) for name in relation["to_columns"])
    for relation in schema.get("verified_relationships", []):
        for end in ("left", "right"):
            source = relation[end]["source"]
            dimension_fields.update((source["kind"], source["source_id"], source["table"], name) for name in relation[end]["columns"])
    for definition in plan.definitions:
        valid = ((definition.origin == "question" and definition.evidence and definition.evidence in question and definition.text in definition.evidence)
                 or (definition.origin == "context" and definition.evidence and definition.evidence in context and definition.text in definition.evidence)
                 or (definition.origin == "metadata" and verified_metadata.get(definition.id) == definition.text))
        # A model-labelled assumption cannot establish a business definition.
        # Safe preview/order choices are verified structurally and disclosed by
        # the planner, rather than authorizing formulas through this registry.
        if not valid:
            ctx.error("business_definition", None, definition.text, Status.UNRESOLVED,
                      "Ask the user to define this term" if definition.origin == "unresolved" else "Ground this definition in supplied evidence",
                      category="USER_AMBIGUITY" if definition.origin == "unresolved" else "IR_VALIDATION_FAILURE")
    for node in plan.nodes:
        unknown_definitions = set(node.definitions) - definitions.keys()
        if unknown_definitions:
            ctx.error("business_definition", node, "Unknown definition reference",
                evidence=["Undeclared definition IDs: " + ", ".join(sorted(unknown_definitions)),
                          "Declared definition IDs: " + ", ".join(sorted(definitions))],
                repair="Reference a declared, grounded definition ID; output aliases belong in expressions or order_by, never definitions. Do not invent a business definition")
        scalars = [e for output in node.expressions for e in output.expression.walk()]
        if question.strip():
            from agent.verification.question_constraints import _words, aggregate_definition_bindings
            from agent.compilation.operator_registry import AGGREGATE_NAMES
            from agent.verification.constraint_registry import AggregateBinding
            from security.question_coverage import _mentioned
            bindings = [binding for binding, _ in aggregate_definition_bindings(question + "\n" + context, schema)
                        if isinstance(binding, AggregateBinding)]
            for named in node.expressions:
                value = named.expression
                if not (value.kind in {"aggregate", "window"} and value.op in {"sum", "avg", "min", "max"}
                        or value.kind == "window" and value.op in {"rank", "dense_rank", "row_number", "lag", "lead"}
                        or value.kind in {"aggregate", "window"} and value.op in {"count", "count_distinct"}
                        or value.kind == "conditional" and ctx.shapes[node.id].fields[named.name].dtype in NUMERIC
                        or value.kind == "binary" and value.op in {"add", "sub", "mul", "div"}
                        or value.kind == "column" and ctx.shapes[node.id].fields[named.name].dtype in NUMERIC):
                    continue
                labels = set(_words(named.name)) - {word.casefold() for word in AGGREGATE_NAMES} - {"total", "mean", "average", "value", "metric", "measure", "reference"}
                if value.kind == "window":
                    labels -= {"running", "cumulative", "rolling", "moving", "window", "rank", "dense", "row", "number", "position", "lag", "lead"}
                if value.op in {"count", "count_distinct"}:
                    labels -= {"record", "row"}
                requested = {label for label in labels if _mentioned(question, label)}
                identifier, question_words = _words(named.name), _words(question)
                if identifier and any(question_words[index:index + len(identifier)] == identifier
                                      for index in range(len(question_words) - len(identifier) + 1)):
                    requested.update(labels)
                if not labels:
                    # A generic output alias cannot hide a specifically named
                    # metric requirement from the semantic evidence boundary.
                    for requirement in plan.requirements:
                        terms = set(_words(requirement.text))
                        if (requirement.kind != "metric" or requirement.outputs != [named.name]
                                or not terms or len(terms) > 4 or not terms <= set(question_words)
                                or terms.intersection({"count", "sum", "avg", "average", "mean", "ratio", "percentage", "percent", "and", "or", "by", "per", "for", "where", "current", "previous", "monthly", "yearly", "daily"})):
                            continue
                        concept = terms - {"total"}
                        matches = [metric for metric in resolutions if set(_words(metric["requested_metric"])) - aliases == concept]
                        actual = metric_expression_identity(plan, value, computed=ctx.metric_equivalences)
                        supported = any(actual == metric_expression_identity(plan, Expression.model_validate(metric["expression"]),
                            metric["source_bindings"], computed=ctx.metric_equivalences) or
                            value.kind == "aggregate" and len(value.args) == 1 and metric["expression"]["kind"] == "column"
                            and metric_expression_identity(plan, value.args[0], computed=ctx.metric_equivalences) == metric_expression_identity(
                                plan, Expression.model_validate(metric["expression"]), metric["source_bindings"], computed=ctx.metric_equivalences)
                            for metric in matches)
                        if concept and not supported:
                            ctx.error("business_definition", node,
                                "Requested metric '" + requirement.text + "' has no evidence-bound value at output '" + named.name + "'",
                                Status.UNRESOLVED, category="USER_AMBIGUITY", evidence=["Required metric: " + requirement.id],
                                repair="Bind the requested concept to its verified expression; a generic output alias is not semantic evidence")
                evidence_available = any(set(_words(metric["requested_metric"])) - aliases == set(_words(named.name)) - aliases
                                         for metric in resolutions)
                aggregation_available = any(set(_words(metric["requested_metric"])) - aliases == set(_words(named.name)) - aliases
                    and any(value.kind == "aggregate" for value in Expression.model_validate(metric["expression"]).walk())
                    for metric in resolutions)
                field = ctx.shapes[node.id].fields.get(named.name)
                provenance = field.provenance if field is not None else set()
                if value.kind == "column" and provenance and provenance <= dimension_fields:
                    continue
                grounded = {word for origin in provenance for word in _words(origin[3])}
                grounded.update(word for operand in value.walk() if operand.kind == "column"
                    and operand.name in ctx.shapes.get(operand.ref, Shape()).fields for word in _words(operand.name))
                approved = (node.id, named.name) in resolved_values or any(binding.operator == value.op
                    and requested.intersection(_words(verified_metadata.get(binding.definition, binding.definition))) and
                    (binding.source.kind, binding.source.source_id, binding.source.table, binding.column) in provenance
                    for binding in bindings)
                approved |= any(label in set(_words(definitions[key].text)) for key in node.definitions
                                if key in definitions for label in requested)
                if (value.op == "avg" and requested and not approved and not aggregation_available
                        and not re.search(r"\b(?:avg|average|mean)\b", question + "\n" + context, re.I)):
                    ctx.error("business_definition", node,
                        "How should '" + named.name + "' be aggregated at the requested grouping grain?",
                        Status.UNRESOLVED, category="USER_AMBIGUITY",
                        repair="Ask for the aggregation rule or use an applicable verified metric definition")
                explicit_calculation = value.kind == "binary" and bool(re.search(
                    r"[+*/=]|\b(?:subtract|add|divide|multiply|difference|ratio|percentage|percent)\b", question, re.I))
                if requested and not requested.intersection(grounded) and not approved and not evidence_available and not explicit_calculation:
                    ctx.error("business_definition", node,
                        "Which inspected measure or approved definition establishes the requested metric '" + named.name + "'?",
                        Status.UNRESOLVED, category="USER_AMBIGUITY",
                        evidence=["Referenced physical fields: " + ", ".join(sorted({origin[3] for origin in provenance}))],
                        repair="Use a matching inspected measure or an explicit user/metadata definition; renaming an aggregate does not establish its meaning")
        dispersion = [e for e in scalars if e.op in {"stddev_samp", "stddev_pop", "var_samp", "var_pop"}]
        if dispersion and re.search(r"\b(?:variance|standard deviation|stddev)\b", question, re.I):
            statistical_text = question + " " + " ".join(definitions[key].text for key in node.definitions if key in definitions)
            variant = re.search(r"\b(sample|population)\s+(?:variance|standard deviation|stddev)\b", statistical_text, re.I)
            explicit_formula = re.search(r"\b(?:VAR|VARIANCE|STDDEV)_(?:SAMP|POP)\s*\(", statistical_text, re.I)
            if not variant and not explicit_formula:
                ctx.error("business_definition", node, "Should the requested dispersion use the sample or population definition?",
                    Status.UNRESOLVED, category="USER_AMBIGUITY")
            elif variant and any(e.op.endswith("_samp") != (variant[1].casefold() == "sample") for e in dispersion):
                ctx.error("defined_metric", node, "Dispersion operator contradicts the requested sample/population definition")
        if any(e.kind == "aggregate" and e.op in {"sum", "avg"} and e.distinct for e in scalars):
            supplied = question + "\n" + context
            declared = [definitions[key].text for key in node.definitions if key in definitions and definitions[key].origin in {"question", "context", "metadata"}]
            from agent.verification.question_constraints import aggregate_definition_bindings
            from agent.verification.constraint_registry import AggregateBinding
            bound = [binding for binding, _ in aggregate_definition_bindings(supplied, schema, node.definitions)
                     if isinstance(binding, AggregateBinding) and binding.distinct]
            authorized = all(any(binding.operator == e.op and e.args and e.args[0].kind == "column"
                and (binding.source.kind, binding.source.source_id, binding.source.table, binding.column)
                    in ctx.shapes.get(e.args[0].ref, Shape()).fields.get(e.args[0].name, FieldInfo("unknown")).provenance
                for binding in bound) for e in scalars if e.kind == "aggregate" and e.op in {"sum", "avg"} and e.distinct)
            if supplied.strip() and not authorized and not any(re.search(r"\b(?:distinct|unique|deduplicat\w*)\b", text, re.I) for text in [supplied, *declared]):
                ctx.error("defined_metric", node, "Aggregate DISTINCT lacks question or verified definition evidence",
                    evidence=["DISTINCT changes the weighting of repeated measure values"],
                    repair="Use the requested aggregate multiplicity; do not deduplicate numeric measure values without explicit question or grounded metric evidence")
        derived = any(e.op in {"add", "sub", "mul", "div"} for e in scalars)
        derived_resolved = all((node.id, named.name) in resolved_values | resolved_calculations for named in node.expressions
            if any(e.op in {"add", "sub", "mul", "div"} for e in named.expression.walk()))
        if derived and not derived_resolved and not node.definitions and not re.search(
                r"[+*/=]|\b(?:subtract|add|divide|multiply|difference|ratio|percentage|percent)\b", question, re.I):
            available = bool(math_evidence) and any(
                not any(label in set(_words(question)) for label in _words(named.name))
                or any(set(_words(metric["requested_metric"])) - aliases == set(_words(named.name)) - aliases for metric in resolutions)
                for named in node.expressions if any(e.op in {"add", "sub", "mul", "div"} for e in named.expression.walk()))
            ctx.error("defined_metric" if available else "business_definition", node,
                      "Calculation does not implement the available metric evidence" if available else "Derived calculation has no explicit definition",
                      Status.INVALID if available else Status.UNRESOLVED,
                      repair="Implement the evidence-bound expression" if available else "Ask which inspected measure or explicit formula defines this calculation",
                      category="IR_VALIDATION_FAILURE" if available else "USER_AMBIGUITY")
        elif derived and not derived_resolved and not node.definitions:
            from security.question_coverage import _mentioned
            supplied_text = question + "\n" + context
            operands = [e for e in scalars if e.kind == "column"]
            for operand in operands:
                info = ctx.shapes.get(operand.ref, Shape()).fields.get(operand.name, FieldInfo("unknown"))
                if not _mentioned(supplied_text, operand.name) and not (
                        info.provenance and all(_mentioned(supplied_text, p[3]) for p in info.provenance)):
                    ctx.error("business_definition", node, "Arithmetic operands are not defined by the user or verified metadata", Status.UNRESOLVED)
                    break
        if any(e.op == "coalesce" for e in scalars) and not node.definitions and not re.search(
                r"\b(?:coalesce|(?:fill|replace|treat).*(?:null|missing).*(?:zero|0))\b", question, re.I):
            ctx.error("business_definition", node, "NULL replacement needs an explicit user or verified metadata definition", Status.UNRESOLVED)
        for source_node in plan.nodes:
            if source_node.kind != "source" or not source_node.source:
                continue
            _, metadata = ctx.source_metadata(source_node.source)
            name = "excel" if source_node.source.kind == "excel" else (metadata or {}).get("dialect", "")
            try:
                adapter = get_adapter(name)
                if source_node.source.kind == "sql":
                    adapter.require("cte")
                if node.kind == "join":
                    adapter.require(node.join_type)
                    if scalar_broadcast(plan, node):
                        adapter.require("scalar_broadcast")
                for expression in [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []):
                    for e in expression.walk():
                        if e.kind == "window":
                            adapter.require("window")
                            if e.distinct or e.op == "count_distinct":
                                adapter.require("window_distinct")
                        if e.op in STATISTICS:
                            adapter.require("aggregate." + e.op)
                        if e.kind == "date":
                            adapter.require_date(e.op, e.unit, (metadata or {}).get("server_version"))
            except CapabilityError as exc:
                ctx.error("backend_capability", node, str(exc), Status.UNRESOLVED)
    sources = {(n.source.kind, n.source.source_id) for n in plan.nodes if n.source}
    # Generic ambiguity markers are language rules, never business-role mappings.
    supplied = question + "\n" + context
    established = [d for d in plan.definitions if d.origin in {"question", "context", "metadata"}]
    if re.search(r"\b(recent|recently|soon|near future)\b", question, re.I) and not re.search(
            r"\b\d+\s+(hours?|days?|weeks?|months?|quarters?|years?)\b", supplied, re.I) and not any(
                any(r.id in d.requirements and r.kind == "time" for r in plan.requirements) for d in established):
        ctx.error("time_window", None, "What exact time window should this analysis use?", Status.UNRESOLVED, category="USER_AMBIGUITY")
    if re.search(r"\b(anomal(?:y|ies|ous)|outliers?|unusual|abnormal)\b", question, re.I) and not established and not re.search(
            r"\b(?:above|below|greater than|less than|threshold|exceeds?)\s*[-+]?\d", supplied, re.I):
        ctx.error("business_definition", None, "Which explicit rule and threshold define the requested anomaly?", Status.UNRESOLVED, category="USER_AMBIGUITY")
    if len(sources) > 1 and any(kind == "sql" for kind, _ in sources):
        ctx.error("backend_capability", None, "Cross-connection/federated execution is unavailable", Status.UNRESOLVED)
    contract = plan.contract
    output = ctx.shapes.get(plan.output, Shape())
    names = [f.name for f in contract.fields]
    from agent.verification.requirement_coverage import missing_field_diagnostic
    for name in sorted(set(names) - output.fields.keys()):
        ctx.errors.setdefault("output_contract", []).append(missing_field_diagnostic(ctx, name))
    if len(set(names)) != len(names) or output.fields.keys() - set(names):
        ctx.error("output_contract", next(n for n in plan.nodes if n.id == plan.output), "Output contract fields differ from graph output",
                  evidence=["Declared fields: " + repr(names), "Actual fields: " + repr(sorted(output.fields))])
    for f in contract.fields:
        if not set(f.requirements) <= {r.id for r in plan.requirements}:
            ctx.error("output_contract", None, "Output references an unknown requirement")
        actual = output.fields.get(f.name)
        if actual and actual.dtype == "unknown":
            ctx.error("output_contract", None, f"Output type cannot be established: {f.name}", Status.UNRESOLVED)
        elif actual and f.dtype == "unknown":
            ctx.error("output_contract", None, f"Declare the inferred output type for {f.name}")
        if actual and f.dtype != "unknown" and not compatible(actual.dtype, f.dtype):
            ctx.error("output_contract", None, f"Output type mismatch: {f.name}")
        if actual and not f.nullable and actual.nullable:
            ctx.error("output_contract", None, f"Nonnullable output lacks evidence: {f.name}", Status.UNRESOLVED)
    if not set(contract.grain) <= output.fields.keys():
        ctx.error("output_contract", None, "Contract grain contains unknown fields")
    if contract.unique_grain and not any(k <= set(contract.grain) for k in output.keys):
        ctx.error("grain_consistency", None, "Requested unique grain is not established by keys or grouping", Status.UNRESOLVED)
    # Intervals are conjunctions on one row lineage, never shared across
    # sibling branches, independent join rows, or an aggregation boundary.
    # Physical provenance alone does not make SUM(x) the same value as x.
    interval_nodes = {node.id: node for node in plan.nodes}
    def interval_identity(node_id, name):
        visited = set()
        while node_id in interval_nodes and (node_id, name) not in visited:
            visited.add((node_id, name))
            current = interval_nodes[node_id]
            named = next((e for e in current.expressions if e.name == name), None)
            if current.kind == "join":
                if named and named.expression.kind == "column":
                    value = named.expression
                    return node_id, value.ref, value.name  # Distinct input row scopes.
                if not current.expressions and current.join_type in {"semi", "anti"}:
                    node_id = current.inputs[0]
                    continue
                return node_id, name
            if named:
                if named.expression.kind != "column":
                    return node_id, name
                node_id, name = named.expression.ref, named.expression.name
            elif current.kind == "source":
                return node_id, name
            elif len(current.inputs) == 1 and (not current.expressions or current.kind == "derive"):
                node_id = current.inputs[0]
            else:
                return None
        return None

    def copy_bounds(bounds):
        return {bound: list(values) for bound, values in bounds.items()}

    row_intervals = {}
    for node in plan.topological():
        inherited = (row_intervals.get(node.inputs[0], {}) if len(node.inputs) == 1
                     and node.kind not in {"source", "aggregate", "join"} else {})
        intervals = {key: copy_bounds(bounds) for key, bounds in inherited.items()}
        if node.kind == "join":
            for named in node.expressions:
                value = named.expression
                if value.kind != "column" or value.ref not in node.inputs:
                    continue
                bounds = row_intervals.get(value.ref, {}).get(interval_identity(value.ref, value.name))
                if bounds:
                    intervals[interval_identity(node.id, named.name)] = copy_bounds(bounds)
            if not node.expressions and node.join_type in {"semi", "anti"}:
                intervals = {key: copy_bounds(bounds) for key, bounds in row_intervals.get(node.inputs[0], {}).items()}
        row_intervals[node.id] = intervals
        if node.predicate is None or node.kind == "join":
            continue
        def conjuncts(e):
            if e.op == "and":
                return [term for arg in e.args for term in conjuncts(arg)]
            return [e]
        for e in conjuncts(node.predicate):
            if e.op not in {"eq", "ne", "gt", "ge", "lt", "le"} or len(e.args) != 2:
                continue
            left, right = e.args
            left_identity = interval_identity(left.ref, left.name) if left.kind == "column" else None
            if (e.op in {"gt", "lt", "ne"} and left.kind == right.kind == "column"
                    and left_identity is not None and left_identity == interval_identity(right.ref, right.name)):
                ctx.error("type_compatibility", node, "Strict self-comparison cannot match records",
                    repair="Compare the independently computed requested metrics or periods; do not substitute the same value for both operands")
                continue
            if e.op == "ne":
                continue
            if left.kind != "column" or right.kind != "literal" or right.value is None:
                continue
            info = ctx.shapes.get(left.ref, Shape()).fields.get(left.name)
            key = left_identity
            if not info or key is None:
                continue
            value = right.value
            bounds = intervals.setdefault(key, {"lower": [], "upper": []})
            if e.op in {"eq", "gt", "ge"}:
                bounds["lower"].append((value, e.op in {"eq", "ge"}))
            if e.op in {"eq", "lt", "le"}:
                bounds["upper"].append((value, e.op in {"eq", "le"}))
            for low, li in bounds["lower"]:
                for high, hi in bounds["upper"]:
                    try:
                        invalid = low > high or (low == high and not (li and hi))
                    except TypeError:
                        invalid = False
                    if invalid:
                        ctx.error("time_window" if info.dtype in {"date", "datetime"} else "type_compatibility", node,
                                  "Contradictory filter interval cannot satisfy the requested window")
    report = REGISTRY.verify(ctx)
    if report.failures:
        logging.getLogger("atlas.performance").info("analytical_verifier_rejected reasons=%s", [
            {"constraint": d.constraint, "reason_code": d.repair_kind or d.constraint, "category": d.category}
            for d in report.failures])
    return report, ctx
