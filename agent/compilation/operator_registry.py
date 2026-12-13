"""Finite operator vocabulary. No arbitrary functions or executable model code."""
ARITY = {
    "case_when": 3,
    "add": 2, "sub": 2, "mul": 2, "div": 2, "round": 2, "mod": 2, "eq": 2, "ne": 2,
    "gt": 2, "ge": 2, "lt": 2, "le": 2, "and": 2, "or": 2,
    "not": 1, "neg": 1, "is_null": 1, "is_not_null": 1,
    "coalesce": 2, "abs": 1, "lower": 1, "upper": 1,
    "sum": 1, "avg": 1, "min": 1, "max": 1, "count": (0, 1),
    "count_distinct": 1, "date_part": 1, "date_trunc": 1,
    "date_add": 2, "date_diff": 2,
    "date_parse": 2,
    "time_of_day": 1, "elapsed_seconds": 2,
    "median": 1, "stddev_samp": 1, "stddev_pop": 1, "var_samp": 1, "var_pop": 1, "corr": 2,
    "row_number": 0, "rank": 0, "dense_rank": 0, "lag": 1, "lead": 1,
}
STATISTICS = frozenset({"median", "stddev_samp", "stddev_pop", "var_samp", "var_pop", "corr"})
AGGREGATE_NAMES = {name.upper(): name for name in ("sum", "avg", "min", "max", "count", "median", "stddev_samp", "stddev_pop", "var_samp", "var_pop")}
AGGREGATE_NAMES.update(STDDEV="stddev_samp", STDEV="stddev_samp", STDEVP="stddev_pop", VARIANCE="var_samp", VAR="var_samp", VARP="var_pop")
AGGREGATES = frozenset({"sum", "avg", "min", "max", "count", "count_distinct"}) | STATISTICS
BINARY = frozenset({"add", "sub", "mul", "div", "round", "mod", "eq", "ne", "gt", "ge", "lt", "le", "and", "or", "coalesce"})
UNARY = frozenset({"not", "neg", "is_null", "is_not_null", "abs", "lower", "upper"})
COMPARISONS = frozenset({"eq", "ne", "gt", "ge", "lt", "le", "is_null", "is_not_null"})
BOOLEANS = frozenset({"and", "or", "not"})
KINDS = {
    "conditional": frozenset({"case_when"}),
    "binary": BINARY,
    "unary": UNARY,
    "aggregate": AGGREGATES,
    "date": frozenset({"date_add", "date_diff", "date_part", "date_trunc", "date_parse", "time_of_day", "elapsed_seconds"}),
    "window": (AGGREGATES - STATISTICS) | {"rank", "dense_rank", "row_number", "lag", "lead"},
}
UNIT_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800}
PERCENT_UNITS = {"ratio": 1, "percent": .01, "percentage_point": .01}


def unit_factor(left, right):
    factors = UNIT_SECONDS if left in UNIT_SECONDS and right in UNIT_SECONDS else PERCENT_UNITS
    return factors[right] / factors[left] if left in factors and right in factors else 1


def valid_signature(kind, operator, arguments):
    arity = ARITY.get(operator)
    return (operator in KINDS.get(kind, ()) and arity is not None
            and arguments in (arity if isinstance(arity, tuple) else (arity,)))


def expression_category(kind, operator=None):
    if kind in {"aggregate", "window"}:
        return kind
    if operator in COMPARISONS:
        return "comparison"
    if operator in BOOLEANS:
        return "boolean"
    return "scalar"
