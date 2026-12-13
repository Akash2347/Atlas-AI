from dataclasses import dataclass

from sqlglot import exp


class CapabilityError(ValueError):
    def __init__(self, capability, backend):
        self.capability, self.backend = capability, backend
        super().__init__(f"Backend {backend} cannot faithfully execute {capability}")


@dataclass(frozen=True)
class DialectAdapter:
    name: str
    sqlglot: str
    capabilities: frozenset[str]
    requires_sort_for_limit: bool = False
    generation_rules: tuple[str, ...] = ()

    def require(self, operation):
        if operation not in self.capabilities:
            raise CapabilityError(operation, self.name)

    def boolean_expression(self, value, *, predicate):
        return value

    def aggregate_operand(self, operation, value, dtype):
        return value

    def literal_expression(self, value, dtype):
        return exp.Cast(this=value, to=exp.DataType.build(dtype))

    def require_date(self, operation, unit, server_version=None):
        if operation in {"time_of_day", "elapsed_seconds"}:
            self.require(operation)
            if operation == "elapsed_seconds" and self.name == "mssql":
                version = str(server_version or "").split(".")[0]
                if not version.isdigit() or int(version) < 13:
                    raise CapabilityError("DATEDIFF_BIG requires verified SQL Server 2016+", self.name)
            return
        if operation == "date_parse":
            self.require("date_parse")
            return
        self.require(operation if operation in {"date_part", "date_trunc"} else "date_arithmetic")
        if operation == "date_diff" and unit != "day":
            raise CapabilityError("date difference outside calendar days", self.name)
        if operation == "date_part" and unit == "week":
            raise CapabilityError("week numbering without a declared calendar convention", self.name)
        if operation == "date_trunc" and self.name == "mssql":
            version = str(server_version or "").split(".")[0]
            if not version.isdigit() or int(version) < 16:
                raise CapabilityError("DATETRUNC requires verified SQL Server 2022+", self.name)

    def date_expression(self, operation, args, unit, dtype):
        if operation == "time_of_day":
            return exp.Cast(this=args[0], to=exp.DataType.build("TIME"))
        if operation == "elapsed_seconds":
            if self.name in {"mysql", "mariadb"}:
                difference = exp.Anonymous(this="TIMESTAMPDIFF", expressions=[exp.Var(this="MICROSECOND"), args[1], args[0]])
                return exp.Div(this=difference, expression=exp.Literal.number(1000000))
            if self.name == "postgresql":
                return exp.Extract(this=exp.Var(this="EPOCH"), expression=exp.Paren(this=exp.Sub(this=args[0], expression=args[1])))
            raise CapabilityError(operation, self.name)
        if operation == "date_part":
            return exp.Extract(this=exp.Var(this=unit.upper()), expression=args[0])
        if operation == "date_trunc":
            return exp.DateTrunc(unit=exp.Literal.string(unit), this=args[0])
        if operation == "date_add":
            return exp.DateAdd(this=args[0], expression=args[1], unit=exp.Var(this=unit.upper()))
        if operation == "date_diff":
            return exp.DateDiff(this=exp.Date(this=args[0]), expression=exp.Date(this=args[1]), unit=exp.Var(this="DAY"))
        raise CapabilityError(operation, self.name)


class MSSQLAdapter(DialectAdapter):
    def aggregate_operand(self, operation, value, dtype):
        # SQL Server AVG(INT) returns INT. Analytical means use fractional
        # numeric output, consistent with dataframe floating-point means.
        if operation == "avg" and dtype == "integer":
            return exp.Cast(this=value, to=exp.DataType.build("DOUBLE"))
        return value

    def date_expression(self, operation, args, unit, dtype):
        if operation == "elapsed_seconds":
            difference = exp.Anonymous(this="DATEDIFF_BIG", expressions=[exp.Var(this="NANOSECOND"), args[1], args[0]])
            return exp.Div(this=exp.Cast(this=difference, to=exp.DataType.build("DOUBLE")), expression=exp.Literal.number(1000000000))
        if operation == "date_trunc":
            return exp.TimestampTrunc(this=args[0], unit=exp.Var(this=unit.upper()))
        return super().date_expression(operation, args, unit, dtype)

    def boolean_expression(self, value, *, predicate):
        condition = value
        while isinstance(condition, exp.Paren):
            condition = condition.this
        is_predicate = isinstance(condition, (exp.Predicate, exp.Connector, exp.Not))
        if predicate:
            return value if is_predicate else exp.EQ(this=value, expression=exp.Literal.number(1))
        if not is_predicate:
            return value  # Stored BIT fields and bound Boolean values are scalar.
        # SQL Server has predicates and BIT values, but no scalar Boolean type.
        # A second branch preserves UNKNOWN as NULL instead of converting it to 0.
        result = exp.Case(ifs=[
            exp.If(this=value, true=exp.Literal.number(1)),
            exp.If(this=exp.Not(this=value.copy()), true=exp.Literal.number(0)),
        ], default=exp.Null())
        return exp.Cast(this=result, to=exp.DataType.build("BIT"))


class SQLiteAdapter(DialectAdapter):
    def literal_expression(self, value, dtype):
        if dtype == "DATE":
            return exp.Anonymous(this="DATE", expressions=[value])
        raise CapabilityError("precision-preserving typed timestamp/time literal", self.name)

    def require_date(self, operation, unit, server_version=None):
        super().require_date(operation, unit, server_version)
        if operation == "date_add" and unit in {"month", "quarter", "year"}:
            raise CapabilityError("clamped calendar date addition", self.name)

    def date_expression(self, operation, args, unit, dtype):
        if operation == "date_trunc":
            constructor = "DATE" if dtype == "date" else "DATETIME"
            modifiers = {"year": ["start of year"], "month": ["start of month"],
                         "day": ["start of day"], "week": ["weekday 0", "-6 days", "start of day"]}
            if unit in modifiers:
                return exp.Anonymous(this=constructor,
                    expressions=[args[0]] + [exp.Literal.string(v) for v in modifiers[unit]])
            if unit == "quarter":
                month = exp.Cast(this=exp.Anonymous(this="STRFTIME", expressions=[exp.Literal.string("%m"), args[0].copy()]), to=exp.DataType.build("INT"))
                offset = exp.Mod(this=exp.Paren(this=exp.Sub(this=month, expression=exp.Literal.number(1))), expression=exp.Literal.number(3))
                modifier = exp.Anonymous(this="PRINTF", expressions=[exp.Literal.string("-%d months"), offset])
                return exp.Anonymous(this=constructor, expressions=[args[0], exp.Literal.string("start of month"), modifier])
            format_code = {"hour": "%Y-%m-%d %H:00:00", "minute": "%Y-%m-%d %H:%M:00", "second": "%Y-%m-%d %H:%M:%S"}[unit]
            truncated = exp.Anonymous(this="STRFTIME", expressions=[exp.Literal.string(format_code), args[0]])
            return exp.Anonymous(this=constructor, expressions=[truncated])
        if operation == "date_part":
            formats = {"year": "%Y", "month": "%m", "day": "%d", "hour": "%H", "minute": "%M", "second": "%S"}
            def part(format_code):
                return exp.Cast(this=exp.Anonymous(this="STRFTIME", expressions=[exp.Literal.string(format_code), args[0].copy()]),
                                to=exp.DataType.build("INT"))
            if unit == "quarter":
                return exp.Add(this=exp.Cast(this=exp.Div(this=exp.Paren(this=exp.Sub(this=part("%m"), expression=exp.Literal.number(1))),
                                                        expression=exp.Literal.number(3)), to=exp.DataType.build("INT")),
                               expression=exp.Literal.number(1))
            return part(formats[unit])
        if operation == "date_add":
            offset = args[1]
            if unit == "week":
                offset = exp.Mul(this=offset, expression=exp.Literal.number(7))
                unit = "day"
            modifier = exp.DPipe(this=exp.Cast(this=offset, to=exp.DataType.build("TEXT")), expression=exp.Literal.string(" " + unit.upper()))
            return exp.Anonymous(this="DATE" if dtype == "date" and unit not in {"hour", "minute", "second"} else "DATETIME",
                                 expressions=[args[0], modifier])
        return super().date_expression(operation, args, unit, dtype)


COMMON = frozenset({"cte", "window", "date_arithmetic", "date_part", "date_trunc",
                    "set_operations", "inner", "left", "right", "semi", "anti"})
DISPERSION = {"aggregate." + op for op in ("stddev_samp", "stddev_pop", "var_samp", "var_pop")}
STATISTICAL = DISPERSION | {"aggregate.median", "aggregate.corr"}
REGISTRY: dict[str, DialectAdapter] = {}


def register(adapter, *aliases):
    for name in (adapter.name,) + aliases:
        REGISTRY[name] = adapter


# MySQL assumes 8+; server-version checks at the existing executor also apply.
register(DialectAdapter("mysql", "mysql", COMMON | DISPERSION | {"scalar_broadcast", "time_of_day", "elapsed_seconds"}))
register(MSSQLAdapter("mssql", "tsql", COMMON | DISPERSION | {"full", "scalar_broadcast", "time_of_day", "elapsed_seconds"}, generation_rules=(
    "Generate Microsoft SQL Server T-SQL. Use [identifier] quoting; never MySQL backticks, LIMIT or DATE_FORMAT.",
    "Use TOP (N) only for an analytical row selection explicitly present in the verified IR. Delivery pagination is separate.",
    "Use DATEPART, DATEADD and DATEDIFF. DATETRUNC requires inspected server major version 16 or later.",
    "T-SQL has no NULLS FIRST/LAST syntax. Preserve declared NULL ordering with a CASE discriminator where needed.",
    "T-SQL cannot SELECT a predicate directly. Use a CASE expression cast to BIT, preserving UNKNOWN as NULL; test BIT predicates against 1.",
    "AVG of an integer expression must cast its operand to FLOAT so the mean retains its fractional part.",
)), "tsql", "sqlserver")
register(SQLiteAdapter("sqlite", "sqlite", COMMON | {"full", "scalar_broadcast"}))
register(DialectAdapter("postgresql", "postgres", COMMON | STATISTICAL | {"full", "time_of_day", "elapsed_seconds"}), "postgres")
register(DialectAdapter("duckdb", "duckdb", COMMON | STATISTICAL | {"full"}))
register(DialectAdapter("mariadb", "mysql", COMMON - {"date_trunc"}))
register(DialectAdapter("oracle", "oracle", COMMON | {"full"}))
register(DialectAdapter("excel", "", (COMMON - {"cte"}) | STATISTICAL | {"full", "date_parse", "scalar_broadcast", "time_of_day", "elapsed_seconds"}))


def get_adapter(name):
    key = str(name).casefold()
    if key not in REGISTRY:
        raise CapabilityError("dialect adapter", key)
    return REGISTRY[key]
