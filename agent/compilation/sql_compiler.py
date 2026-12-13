"""AST-only SQL compilation. Values are bound after final rendering order."""
from __future__ import annotations

from dataclasses import dataclass
import re

from security.sql_validator import _mask_quoted_and_reject_comments
from sqlglot import exp
from sqlglot.errors import ErrorLevel

from agent.compilation.dialect_registry import CapabilityError, get_adapter
from agent.compilation.operator_registry import COMPARISONS, unit_factor
from agent.reasoning.analytical_ir import AnalyticalPlan
from agent.schemas import SQLQuery
from agent.verification.plan_verifier import expression_type, verify_plan


@dataclass
class SQLArtifact:
    query: SQLQuery
    dialect: str
    parameter_style: str
    plan_fingerprint: str
    schema_fingerprint: str
    generation: str = "deterministic"


BINOPS = {"add": exp.Add, "sub": exp.Sub, "mul": exp.Mul, "div": exp.Div,
          "eq": exp.EQ, "ne": exp.NEQ, "gt": exp.GT, "ge": exp.GTE,
          "lt": exp.LT, "le": exp.LTE, "and": exp.And, "or": exp.Or}
AGGS = {"sum": exp.Sum, "avg": exp.Avg, "min": exp.Min, "max": exp.Max,
        "count": exp.Count, "count_distinct": exp.Count, "median": exp.Median,
        "stddev_samp": exp.StddevSamp, "stddev_pop": exp.StddevPop, "var_samp": exp.Variance, "var_pop": exp.VariancePop, "corr": exp.Corr}


class SQLCompiler:
    def compile(self, plan: AnalyticalPlan, schema: dict, *, parameter_style=None, question="", history=None) -> SQLArtifact:
        report, ctx = verify_plan(plan, schema, question, history)
        if not report.verified:
            raise ValueError("SQL compilation requires a fully verified plan")
        sources = [n.source for n in plan.nodes if n.source]
        if not sources or sources[0].kind != "sql":
            raise CapabilityError("SQL source", "sql")
        dbid = sources[0].source_id
        db = schema["sql"]["databases"][dbid]
        adapter = get_adapter(db["dialect"])
        style = parameter_style or db.get("parameter_style", "named")
        if style not in {"named", "format"}:
            raise CapabilityError("parameter style", style)
        forbidden = {str(t).casefold() for t in db["tables"]}
        prefix = "atlas_ir_"
        while any(f"{prefix}{i}".casefold() in forbidden for i in range(len(plan.nodes))):
            prefix = "_" + prefix
        names = {n.id: prefix + str(i) for i, n in enumerate(plan.topological())}
        bindings = {}
        private_names = {name.casefold() for shape in ctx.shapes.values() for name in shape.fields}
        order_serial = 0
        def hidden_order_name():
            nonlocal order_serial
            while True:
                name = f"atlas_order_{order_serial}"
                order_serial += 1
                if name.casefold() not in private_names:
                    private_names.add(name.casefold())
                    return name

        def build_expression(e):
            if e.kind == "column":
                return exp.column(e.name, table=names[e.ref], quoted=True)
            if e.kind == "literal":
                if e.value is None:
                    return exp.Null()
                key = f"atlasv{len(bindings)}"
                bindings[key] = e.value
                bound = exp.Placeholder(this=key)
                if e.literal_type in {"date", "datetime", "time"}:
                    from datetime import datetime
                    kind = {"date": "DATE", "datetime": "DATETIME", "time": "TIME"}[e.literal_type]
                    if e.literal_type == "datetime" and datetime.fromisoformat(e.value).tzinfo:
                        kind = "TIMESTAMPTZ"
                    return adapter.literal_expression(bound, kind)
                return bound
            args = [expression(a, predicate=e.op in {"and", "or", "not"} or e.kind == "conditional" and index == 0)
                    for index, a in enumerate(e.args)]
            if e.kind == "conditional":
                return exp.Case(ifs=[exp.If(this=args[0], true=args[1])], default=args[2])
            if e.op in COMPARISONS | {"add", "sub"} and len(args) == 2:
                factor = unit_factor(*(expression_type(value, ctx, node).unit for value in e.args))
                if factor != 1:
                    args[1] = exp.Mul(this=args[1], expression=exp.Literal.number(str(factor)))
            if e.kind == "date":
                return adapter.date_expression(e.op, args, e.unit, expression_type(e.args[0], ctx, node).dtype)
            if e.op == "round":
                return exp.Round(this=args[0], decimals=args[1])
            if e.op == "mod":
                return exp.Mod(this=args[0], expression=exp.Nullif(this=args[1], expression=exp.Literal.number(0)))
            if e.op in BINOPS:
                right = args[1]
                if e.op == "div":
                    right = exp.Nullif(this=right, expression=exp.Literal.number(0))
                    args[0] = exp.Cast(this=args[0], to=exp.DataType.build("DOUBLE"))
                return exp.Paren(this=BINOPS[e.op](this=args[0], expression=right))
            if e.op in AGGS:
                operand = args[0] if args else exp.Star()
                operand = adapter.aggregate_operand(e.op, operand,
                    expression_type(e.args[0], ctx, node).dtype if e.args else "unknown")
                if e.distinct or e.op == "count_distinct":
                    operand = exp.Distinct(expressions=[operand])
                result = AGGS[e.op](this=operand, expression=args[1]) if e.op == "corr" else AGGS[e.op](this=operand)
            elif e.op in {"rank", "dense_rank", "row_number", "lag", "lead"}:
                function = {"rank": exp.Rank, "dense_rank": exp.DenseRank, "row_number": exp.RowNumber,
                            "lag": exp.Lag, "lead": exp.Lead}[e.op]
                result = function(this=args[0]) if args else function()
            elif e.op == "not":
                return exp.Not(this=args[0])
            elif e.op == "neg":
                return exp.Neg(this=args[0])
            elif e.op in {"is_null", "is_not_null"}:
                result = exp.Is(this=args[0], expression=exp.Null())
                return exp.Not(this=result) if e.op == "is_not_null" else result
            elif e.op in {"abs", "lower", "upper"}:
                return {"abs": exp.Abs, "lower": exp.Lower, "upper": exp.Upper}[e.op](this=args[0])
            elif e.op == "coalesce":
                return exp.Coalesce(this=args[0], expressions=args[1:])
            else:
                raise CapabilityError(e.op, adapter.name)
            if e.kind == "window":
                def boundary(value, start):
                    return ("UNBOUNDED", "PRECEDING" if start else "FOLLOWING") if value is None else (
                        ("CURRENT ROW", None) if value == 0 else (exp.Literal.number(abs(value)), "PRECEDING" if value < 0 else "FOLLOWING"))
                start, start_side = boundary(e.frame_start, True)
                end, end_side = boundary(e.frame_end, False)
                spec = None if e.op in {"lag", "lead", "rank", "dense_rank", "row_number"} else exp.WindowSpec(
                    kind="ROWS", start=start, start_side=start_side, end=end, end_side=end_side)
                result = exp.Window(this=result, partition_by=[expression(p) for p in e.partition_by],
                                    order=exp.Order(expressions=[ordered(o) for o in e.order_by]) if e.order_by else None,
                                    spec=spec)
            return result

        def expression(e, *, predicate=False):
            value = build_expression(e)
            if expression_type(e, ctx, node).dtype == "boolean":
                return adapter.boolean_expression(value, predicate=predicate)
            return value

        def ordered(o):
            return exp.Ordered(this=expression(o.expression), desc=o.descending, nulls_first=o.nulls == "first")

        ctes, ordering = [], {}
        for node in plan.topological():
            projections = [exp.alias_(expression(e.expression), e.name, quoted=True) for e in node.expressions]
            if node.kind == "source":
                metadata = db["tables"][node.source.table]
                physical = metadata.get("name", node.source.table)
                namespace = metadata.get("schema")
                # Qualified metadata must establish namespaces explicitly.
                if not namespace and "." in physical and "name" not in metadata:
                    raise CapabilityError("qualified table without namespace metadata", adapter.name)
                table = exp.Table(this=exp.to_identifier(physical, quoted=True),
                                  db=exp.to_identifier(namespace, quoted=True) if namespace else None)
                query = exp.select(*[exp.column(c, quoted=True) for c in ctx.shapes[node.id].fields]).from_(table)
            else:
                if not projections:
                    projections = [exp.column(c, table=names[node.inputs[0]], quoted=True) for c in ctx.shapes[node.id].fields]
                query = exp.select(*projections).from_(exp.to_table(names[node.inputs[0]], quoted=True))
                if node.kind == "join":
                    adapter.require(node.join_type)
                    right = exp.to_table(names[node.inputs[1]], quoted=True)
                    if node.join_type in {"semi", "anti"}:
                        subquery = exp.select(exp.Literal.number(1)).from_(right).where(expression(node.predicate, predicate=True))
                        exists = exp.Exists(this=subquery)
                        query = query.where(exp.Not(this=exists) if node.join_type == "anti" else exists)
                    else:
                        from agent.reasoning.graph_builder import scalar_broadcast
                        on = exp.EQ(this=exp.Literal.number(1), expression=exp.Literal.number(1)) if scalar_broadcast(plan, node) else expression(node.predicate, predicate=True)
                        query = query.join(right, on=on, join_type=node.join_type.upper())
                elif node.predicate:
                    query = query.where(expression(node.predicate, predicate=True))
                if node.kind == "aggregate" and node.group_by:
                    by_name = {e.name: e.expression for e in node.expressions}
                    query = query.group_by(*[expression(by_name[name]) for name in node.group_by])
            if node.duplicates == "distinct":
                query = query.distinct()
            incoming_order = ordering.get(node.inputs[0], []) if len(node.inputs) == 1 and node.kind != "aggregate" and not node.order_by else []
            inherited = []
            mapping = ({e.expression.name: e.name for e in node.expressions if e.expression.kind == "column"}
                       if node.expressions else {name: name for name in ctx.shapes[node.id].fields})
            for column, descending, nulls in incoming_order:
                alias = mapping.get(column)
                if alias is None:
                    if node.duplicates == "distinct":
                        raise CapabilityError("ordering through a DISTINCT projection that hides sort fields", adapter.name)
                    alias = hidden_order_name()
                    query = query.select(exp.alias_(exp.column(column, table=names[node.inputs[0]], quoted=True), alias, quoted=True), append=True)
                inherited.append((alias, descending, nulls))
            own = []
            if node.order_by:
                query = query.order_by(*[ordered(o) for o in node.order_by])
                for o in node.order_by:
                    matches = [e.name for e in node.expressions if e.expression == o.expression]
                    alias = matches[0] if matches else o.expression.name if o.expression.kind == "column" else None
                    if alias not in ctx.shapes[node.id].fields:
                        raise CapabilityError("ordering by a non-output expression", adapter.name)
                    own.append((alias, o.descending, o.nulls))
                # SQL Server permits ORDER BY in CTEs only with TOP/OFFSET.
                if adapter.sqlglot == "tsql" and not node.limit:
                    query.set("offset", exp.Offset(expression=exp.Literal.number(0)))
            ordering[node.id] = own or inherited
            if node.limit:
                if not node.order_by and inherited:
                    query = query.order_by(*[exp.Ordered(this=exp.column(c, table=names[node.inputs[0]], quoted=True), desc=d,
                                                         nulls_first=n == "first") for c, d, n in incoming_order])
                query = query.limit(node.limit)
            ctes.append(exp.CTE(this=query, alias=exp.TableAlias(this=exp.to_identifier(names[node.id], quoted=True))))
        final = exp.select(*[exp.column(f.name, quoted=True) for f in plan.contract.fields]).from_(
            exp.to_table(names[plan.output], quoted=True))
        if ordering.get(plan.output):
            final = final.order_by(*[exp.Ordered(this=exp.column(c, quoted=True), desc=d, nulls_first=n == "first")
                                     for c, d, n in ordering[plan.output]])
        final.set("with_", exp.With(expressions=ctes))
        sql = final.sql(dialect=adapter.sqlglot, unsupported_level=ErrorLevel.RAISE)
        # Assign binds in rendered occurrence order, including repeated expressions.
        masked = _mask_quoted_and_reject_comments(sql)
        matches = list(re.finditer(r":(atlasv\d+)\b", masked))
        parameters = [bindings[m.group(1)] for m in matches]
        for index, match in reversed(list(enumerate(matches))):
            replacement = f":p{index}" if style == "named" else "%s"
            sql = sql[:match.start()] + replacement + sql[match.end():]
        from agent.runtime.reasoning_cache import fingerprint
        return SQLArtifact(SQLQuery(sql=sql, parameters=parameters, database_id=dbid),
                           adapter.name, style, plan.fingerprint(), fingerprint(schema))
