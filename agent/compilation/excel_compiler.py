"""Pandas relational compiler/executor; never interprets natural language or evals code."""
from __future__ import annotations

from dataclasses import dataclass
import operator

import pandas as pd

from agent.cancellation import check_cancelled
from agent.compilation.dialect_registry import CapabilityError
from agent.compilation.operator_registry import COMPARISONS, unit_factor
from agent.reasoning.analytical_ir import AnalyticalPlan
from agent.reasoning.graph_builder import scalar_broadcast
from agent.runtime.reasoning_cache import fingerprint
from agent.verification.plan_verifier import (
    _join_pairs,
    expression_type,
    NUMERIC,
    type_family,
    verify_plan,
)
from metadata.schema_inspector import make_json_safe


class DataFrameSchemaChangedError(ValueError):
    pass


@dataclass(frozen=True)
class DataFrameArtifact:
    operations: str
    plan_fingerprint: str
    schema_fingerprint: str


class DataFrameCompiler:
    def compile(self, plan, schema, *, question="", history=None):
        report, _ = verify_plan(plan, schema, question, history)
        if not report.verified:
            raise ValueError("Dataframe compilation requires a fully verified plan")
        if any(n.source and n.source.kind != "excel" for n in plan.nodes):
            raise CapabilityError("non-dataframe source", "excel")
        for node in plan.nodes:
            if node.kind == "join":
                def equijoin(e):
                    return bool(e and ((e.op == "and" and all(equijoin(a) for a in e.args)) or
                                       (e.op == "eq" and len(e.args) == 2 and all(a.kind == "column" for a in e.args))))
                if not equijoin(node.predicate) and not scalar_broadcast(plan, node):
                    raise CapabilityError("non-equality join", "excel")
            for expression in [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []):
                for e in expression.walk():
                    if e.kind == "window":
                        if e.distinct or e.op == "count_distinct":
                            raise CapabilityError("distinct window", "excel")
                        if e.op in {"rank", "dense_rank"} and len(e.order_by) != 1:
                            raise CapabilityError("multi-column rank", "excel")
                    if e.kind == "date" and e.op == "date_diff" and e.unit not in {"day", "hour", "minute"}:
                        raise CapabilityError("calendar-boundary date difference", "excel")
        return DataFrameArtifact(plan.canonical(), plan.fingerprint(), fingerprint(schema))

    def execute(self, artifact, sources, schema, *, max_rows=None, question="", history=None, budget=None, result_sink=None):
        plan = AnalyticalPlan.model_validate_json(artifact.operations)
        expected = self.compile(plan, schema, question=question, history=history)
        if artifact != expected:
            raise ValueError("Stale or modified dataframe compilation")
        frames = {}
        _, context = verify_plan(plan, schema, question, history)
        invalid_dates = False
        uses = {n.id: sum(n.id in consumer.inputs for consumer in plan.nodes) for n in plan.nodes}

        def checkpoint():
            check_cancelled()
            if budget:
                budget.check()

        def series(value, index):
            return value if isinstance(value, pd.Series) else pd.Series(value, index=index)

        def evaluate(e, env, index):
            nonlocal invalid_dates
            if e.kind == "column":
                return env[e.ref][e.name].reset_index(drop=True).set_axis(index)
            if e.kind == "literal":
                if e.literal_type in {"date", "datetime"}: return pd.Timestamp(e.value)
                if e.literal_type == "time":
                    from datetime import time
                    return time.fromisoformat(e.value)
                return e.value
            args = [evaluate(a, env, index) for a in e.args]
            if e.kind == "conditional":
                condition = series(args[0], index).astype('boolean').fillna(False)
                return series(args[1], index).where(condition, series(args[2], index))
            if e.op in COMPARISONS | {"add", "sub"} and len(args) == 2:
                factor = unit_factor(*(expression_type(value, context, node).unit for value in e.args))
                if factor != 1: args[1] *= factor
            if e.kind == "aggregate":
                if not args:
                    return len(index)
                s = series(args[0], index)
                if e.op == "corr": return s.corr(series(args[1], index))
                if e.distinct or e.op == "count_distinct":
                    s = s.drop_duplicates()
                if e.op in {"count", "count_distinct"}:
                    return int(s.count())
                if e.op == "sum":
                    return s.sum(min_count=1)
                return {"avg": s.mean, "min": s.min, "max": s.max, "median": s.median,
                        "stddev_samp": lambda: s.std(ddof=1), "stddev_pop": lambda: s.std(ddof=0),
                        "var_samp": lambda: s.var(ddof=1), "var_pop": lambda: s.var(ddof=0)}[e.op]()
            if e.kind == "window":
                return window(e, env, index)
            if e.kind == "date":
                if e.op == "elapsed_seconds":
                    return (pd.to_datetime(series(args[0], index)) - pd.to_datetime(series(args[1], index))).dt.total_seconds()
                if e.op == "time_of_day":
                    return pd.to_datetime(series(args[0], index)).dt.time
                if e.op == "date_parse":
                    text = series(args[0], index).astype("string")
                    valid_shape = text.str.fullmatch(r"\d{4}-\d{2}-\d{2}").fillna(False)
                    parsed = pd.to_datetime(text.where(valid_shape), format="%Y-%m-%d", errors="coerce")
                    invalid_dates |= bool((text.notna() & parsed.isna()).any())
                    return parsed
                s = pd.to_datetime(series(args[0], index), errors="raise")
                if e.op == "date_part":
                    if e.unit == "week":
                        return s.dt.isocalendar().week.astype("Int64")
                    return getattr(s.dt, e.unit)
                if e.op == "date_trunc":
                    frequencies = {"year": "Y", "quarter": "Q", "month": "M", "week": "W-SUN",
                                   "day": "D", "hour": "h", "minute": "min", "second": "s"}
                    return s.dt.to_period(frequencies[e.unit]).dt.start_time
                if e.op == "date_diff":
                    if e.unit in {"hour", "minute", "second"}:
                        from agent.compilation.operator_registry import UNIT_SECONDS
                        delta = s - pd.to_datetime(series(args[1], index))
                        return (delta.dt.total_seconds() / UNIT_SECONDS[e.unit]).apply(lambda value: int(value) if pd.notna(value) else pd.NA).astype("Int64")
                    other = pd.to_datetime(series(args[1], index)).dt.normalize()
                    return (s.dt.normalize() - other).dt.days.astype("Int64")
                units = {"year": "years", "quarter": "months", "month": "months", "week": "weeks",
                         "day": "days", "hour": "hours", "minute": "minutes", "second": "seconds"}
                offsets = series(args[1], index)
                return pd.Series([v + pd.DateOffset(**{units[e.unit]: int(offset) * (3 if e.unit == "quarter" else 1)})
                                  if pd.notna(v) and pd.notna(offset) else pd.NaT
                                  for v, offset in zip(s, offsets)], index=index)
            if e.op in {"and", "or"}:
                a, b = [series(v, index).astype("boolean") for v in args]
                return (a & b) if e.op == "and" else (a | b)
            if e.op == "not":
                return ~series(args[0], index).astype("boolean")
            if e.op in {"is_null", "is_not_null"}:
                result = series(args[0], index).isna()
                return ~result if e.op == "is_not_null" else result
            if e.op == "coalesce":
                return series(args[0], index).where(series(args[0], index).notna(), series(args[1], index))
            if e.op == "neg":
                return -args[0]
            if e.op == "abs":
                return abs(args[0])
            if e.op in {"lower", "upper"}:
                return getattr(series(args[0], index).astype("string").str, e.op)()
            if e.op == "round":
                from decimal import Decimal, ROUND_HALF_UP, localcontext
                def rounded(value, places):
                    if pd.isna(value) or pd.isna(places): return None
                    number, places = Decimal(str(value)), int(places)
                    with localcontext() as context:
                        context.prec = max(context.prec, len(number.as_tuple().digits) + abs(places) + 1)
                        return float(number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP))
                return pd.Series([rounded(v, p) for v, p in zip(series(args[0], index), series(args[1], index))], index=index)
            if e.op == "mod":
                from decimal import Decimal
                return pd.Series([int(Decimal(int(a)) % Decimal(int(b))) if pd.notna(a) and pd.notna(b) and b else None
                                  for a, b in zip(series(args[0], index), series(args[1], index))], index=index, dtype="Int64")
            functions = {"add": operator.add, "sub": operator.sub, "mul": operator.mul,
                         "div": operator.truediv, "eq": operator.eq, "ne": operator.ne,
                         "gt": operator.gt, "ge": operator.ge, "lt": operator.lt, "le": operator.le}
            left, right = [series(v, index) for v in args]
            if pd.api.types.is_datetime64_any_dtype(left) and e.args[1].kind == "literal":
                right = pd.to_datetime(right)
            if e.op == "div":
                right = right.mask(right == 0)
            result = functions[e.op](left, right)
            if e.op in {"eq", "ne", "gt", "ge", "lt", "le"}:
                result = result.astype("boolean").mask(left.isna() | right.isna(), pd.NA)
            return result

        def window(e, env, index):
            work = pd.DataFrame(index=index)
            for i, p in enumerate(e.partition_by):
                work[f"p{i}"] = series(evaluate(p, env, index), index)
            orders = []
            for i, o in enumerate(e.order_by):
                key = f"o{i}"
                work[key] = series(evaluate(o.expression, env, index), index)
                orders.append(key)
            work["value"] = series(evaluate(e.args[0], env, index), index) if e.args else 1
            work["original"] = index
            # Stable per-key sorting permits independently specified NULL placement.
            for key, o in reversed(list(zip(orders, e.order_by))):
                work = work.sort_values(key, ascending=not o.descending, na_position=o.nulls, kind="stable")
            partitions = [f"p{i}" for i in range(len(e.partition_by))]
            groups = work.groupby(partitions, dropna=False, sort=False, observed=True) if partitions else [(None, work)]
            output = pd.Series(index=index, dtype="object")
            for _, group in groups:
                checkpoint()
                s = group["value"]
                if e.op == "row_number":
                    values = list(range(1, len(group) + 1))
                elif e.op in {"rank", "dense_rank"}:
                    order = e.order_by[0]
                    # Rank includes NULL as one peer group at its declared position.
                    vals = group[orders[0]].tolist()
                    values, last, rank, dense = [], object(), 0, 0
                    for pos, value in enumerate(vals):
                        marker = None if pd.isna(value) else value
                        if pos == 0 or marker != last:
                            rank, dense = pos + 1, dense + 1
                        values.append(dense if e.op == "dense_rank" else rank)
                        last = marker
                elif e.op in {"lag", "lead"}:
                    values = s.shift(1 if e.op == "lag" else -1).tolist()
                else:
                    values = []
                    for pos in range(len(group)):
                        start = 0 if e.frame_start is None else max(0, pos + e.frame_start)
                        end = len(group) if e.frame_end is None else min(len(group), pos + e.frame_end + 1)
                        subset = s.iloc[start:max(start, end)]
                        values.append(subset.count() if e.op == "count" else subset.sum(min_count=1) if e.op == "sum"
                                      else {"avg": subset.mean, "min": subset.min, "max": subset.max}[e.op]())
                output.loc[group.index] = values
            return output.infer_objects()

        for node in plan.topological():
            checkpoint()
            if node.kind == "source":
                if node.source.source_id not in sources:
                    raise ValueError("Verified spreadsheet source is no longer loaded")
                data = sources[node.source.source_id].copy().reset_index(drop=True)
                expected_columns = (schema["excel"][node.source.source_id].get("columns") or {}).keys()
                if set(data.columns) != set(expected_columns):
                    raise DataFrameSchemaChangedError("Spreadsheet schema changed before execution")
                for column, info in schema["excel"][node.source.source_id]["columns"].items():
                    expected_type = type_family(info.get("type") if isinstance(info, dict) else info)
                    current_type = type_family(data[column].dtype)
                    if current_type != expected_type and not {current_type, expected_type} <= NUMERIC:
                        raise DataFrameSchemaChangedError("Spreadsheet column types changed before execution")
                metadata = schema["excel"][node.source.source_id]
                primary = [name for name, info in metadata["columns"].items() if isinstance(info, dict) and info.get("pk", info.get("primary_key", False))]
                keys = ([primary] if primary else []) + [key.get("column_names", []) for key in (metadata.get("unique_constraints") or []) if not key.get("is_filtered")]
                for key in keys:
                    if key and (data[key].isna().any().any() or data.duplicated(key).any()):
                        raise DataFrameSchemaChangedError("Spreadsheet key metadata no longer matches current data")
                frames[node.id] = data
                continue
            env = {ref: frames[ref] for ref in node.inputs}
            data = env[node.inputs[0]].copy()
            if node.kind == "join":
                lref, rref = node.inputs
                left, right = frames[lref], frames[rref]
                lm = {c: f"l{i}" for i, c in enumerate(left.columns)}
                rm = {c: f"r{i}" for i, c in enumerate(right.columns)}
                lk, rk = [], []
                for a, b in _join_pairs(node.predicate):
                    if a.ref == rref:
                        a, b = b, a
                    lk.append(lm[a.name]); rk.append(rm[b.name])
                l, r = left.rename(columns=lm), right.rename(columns=rm)
                lv, rv = l[lk].notna().all(axis=1), r[rk].notna().all(axis=1)
                if node.join_type in {"semi", "anti"}:
                    # Internal aliases avoid collisions with arbitrary user identifiers.
                    positions = l.assign(atlas_position=left.index)
                    joined = positions.loc[lv].merge(r.loc[rv, rk].drop_duplicates(),
                                                    left_on=lk, right_on=rk, how="left", indicator=True)
                    matched = set(joined.loc[joined["_merge"] == "both", "atlas_position"])
                    keep = left.index.isin(matched)
                    data = left.loc[keep if node.join_type == "semi" else ~keep].reset_index(drop=True)
                    env = {lref: data}
                else:
                    how = {"inner": "inner", "left": "left", "right": "right", "full": "outer"}[node.join_type]
                    if scalar_broadcast(plan, node):
                        if len(left) != 1 and len(right) != 1:
                            raise ValueError("Scalar broadcast violated its verified one-row invariant")
                        merged = l.merge(r, how="cross", sort=False)
                    else:
                        merged = l.loc[lv].merge(r.loc[rv], left_on=lk, right_on=rk, how=how, sort=False)
                    if node.join_type in {"left", "full"}:
                        merged = pd.concat([merged, l.loc[~lv].reindex(columns=list(l.columns) + list(r.columns))], ignore_index=True)
                    if node.join_type in {"right", "full"}:
                        merged = pd.concat([merged, r.loc[~rv].reindex(columns=list(l.columns) + list(r.columns))], ignore_index=True)
                    merged = merged.reset_index(drop=True)
                    env = {lref: merged[list(lm.values())].rename(columns={v: k for k, v in lm.items()}),
                           rref: merged[list(rm.values())].rename(columns={v: k for k, v in rm.items()})}
                    data = merged
            elif node.predicate:
                mask = series(evaluate(node.predicate, env, data.index), data.index).fillna(False).astype(bool)
                data = data.loc[mask].reset_index(drop=True)
                env = {node.inputs[0]: data}
            if node.kind == "aggregate":
                named = {e.name: e.expression for e in node.expressions}
                grouper = pd.DataFrame(index=data.index)
                for name in node.group_by:
                    grouper[name] = series(evaluate(named[name], env, data.index), data.index)
                groups = grouper.groupby(node.group_by, dropna=False, sort=False, observed=True).indices if node.group_by else {(): data.index}
                records = []
                for key, indices in groups.items():
                    checkpoint()
                    keys = key if isinstance(key, tuple) else (key,)
                    local = {ref: frame.iloc[indices].reset_index(drop=True) for ref, frame in env.items()}
                    idx = pd.RangeIndex(len(indices))
                    row = dict(zip(node.group_by, keys))
                    for name, expression in named.items():
                        if name not in node.group_by:
                            row[name] = evaluate(expression, local, idx)
                    records.append(row)
                data = pd.DataFrame(records, columns=[e.name for e in node.expressions])
                for order in reversed(node.order_by):
                    alias = next(e.name for e in node.expressions if e.expression == order.expression)
                    data = data.sort_values(alias, ascending=not order.descending, na_position=order.nulls, kind="stable")
            else:
                # Evaluate ordering before projections; SQL ordering uses immediate inputs.
                sort_values = [(series(evaluate(o.expression, env, data.index), data.index), o) for o in node.order_by]
                if node.expressions:
                    data = pd.DataFrame({e.name: series(evaluate(e.expression, env, data.index), data.index)
                                         for e in node.expressions}, index=data.index)
                for values, order in reversed(sort_values):
                    # Sort on an independent Series to avoid collisions with discovered column names.
                    ordered_index = values.loc[data.index].sort_values(ascending=not order.descending,
                                                                       na_position=order.nulls, kind="stable").index
                    data = data.loc[ordered_index]
            if node.duplicates == "distinct":
                data = data.drop_duplicates()
            if node.limit:
                data = data.head(node.limit)
            frames[node.id] = data.reset_index(drop=True)
            for dependency in node.inputs:
                uses[dependency] -= 1
                if uses[dependency] == 0 and dependency != plan.output:
                    frames.pop(dependency, None)
        final = frames[plan.output][[f.name for f in plan.contract.fields]]
        if max_rows is None or result_sink:
            from agent.runtime.result_store import ResultStore
            from config import RESULT_BATCH_SIZE
            def batches():
                for start in range(0, max(len(final), 1), RESULT_BATCH_SIZE):
                    checkpoint()
                    rows = [{str(k): make_json_safe(v) for k, v in row.items()} for row in final.iloc[start:start + RESULT_BATCH_SIZE].to_dict("records")]
                    yield {"rows": rows, "columns": list(final.columns)}
            result = (result_sink or (lambda parts: ResultStore().materialize(parts, plan=plan)))(batches())
            if invalid_dates:
                result["limitations"].insert(0, "Unparseable values in explicit ISO date parsing were preserved as NULL")
            return result
        rows = [{str(k): make_json_safe(v) for k, v in row.items()} for row in final.head(max_rows).to_dict("records")]
        return {"rows": rows, "row_count": len(rows), "columns": list(final.columns), "truncated": len(final) > max_rows,
                "limitations": ["Unparseable values in explicit ISO date parsing were preserved as NULL"] if invalid_dates else []}
