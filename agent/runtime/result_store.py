"""Owned, disk-backed result snapshots. Pages never rerun or alter an analysis."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
from time import time
from uuid import uuid4
from numbers import Real
import math

from agent.cancellation import check_cancelled
from config import DB_PATH, RESULT_BATCH_SIZE, RESULT_PAGE_SIZE, RESULT_TTL_SECONDS

_LOG = logging.getLogger("atlas.results")


def _result_profile(rows, columns, *, limit=200):
    """Bounded, schema-independent facts for interpreting paginated results."""
    from web_api.formatters import _IDENTIFIER, _COUNT_HEAD, _normalize_phrase
    id_columns = {
        column for column in columns
        if not _COUNT_HEAD.search(_normalize_phrase(str(column)))
        and _IDENTIFIER.search(_normalize_phrase(str(column)))
    }
    profile = {"columns": {}, "groups": {}, "sample_rows": rows[:20] + (rows[-20:] if len(rows) > 20 else [])}
    group_values = {column: {} for column in columns if column not in id_columns}
    numeric_sums = {column: {} for column in columns if column not in id_columns}
    for row in rows:
        for column in columns:
            value = row.get(column)
            item = profile["columns"].setdefault(column, {"null_count": 0, "min": None, "max": None})
            if value is None:
                item["null_count"] += 1
                continue
            if column not in id_columns and isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(float(value)):
                item["min"] = value if item["min"] is None else min(item["min"], value)
                item["max"] = value if item["max"] is None else max(item["max"], value)
            if column in id_columns:
                continue
            key = str(value)
            values = group_values[column]
            if key in values or len(values) < limit:
                values[key] = values.get(key, {"value": value, "count": 0})
                values[key]["count"] += 1
                for metric, metric_value in row.items():
                    if metric not in id_columns and isinstance(metric_value, Real) and not isinstance(metric_value, bool) and math.isfinite(float(metric_value)):
                        sums = numeric_sums[column].setdefault(key, {})
                        sums[metric] = sums.get(metric, 0) + metric_value
    for column, values in group_values.items():
        if 1 < len(values) <= limit:
            profile["groups"][column] = sorted(
                [{**item, "sums": numeric_sums[column].get(key, {})} for key, item in values.items()],
                key=lambda item: str(item["value"]),
            )
    return profile


class ResultUnavailable(ValueError):
    pass


class ResultStore:
    _sweeps = {}
    _sweep_lock = threading.Lock()

    def __init__(self, directory=None):
        self.directory = Path(directory or os.getenv("ATLAS_RESULT_DIRECTORY", str(Path(DB_PATH).parent / "analysis_results"))).resolve()
        self.authority = hashlib.sha256(str(Path(os.getenv("APP_DB_PATH", DB_PATH)).resolve()).encode()).hexdigest()

    def _path(self, identifier):
        if not re.fullmatch(r"[a-f0-9]{32}", str(identifier)):
            raise ResultUnavailable("Result snapshot is unavailable")
        return self.directory / (identifier + ".sqlite3")

    def _open(self, identifier, owner):
        path = self._path(identifier)
        if not path.is_file():
            raise ResultUnavailable("Result snapshot expired or is unavailable; rerun the analysis")
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            raw = connection.execute("SELECT payload FROM metadata").fetchone()
            meta = json.loads(raw[0])
            if meta.get("version") != 1 or meta.get("authority") != self.authority or meta["owner"] != str(owner):
                raise ResultUnavailable("Result snapshot is unavailable")
            if meta["expires"] < time():
                raise ResultUnavailable("Result snapshot expired; rerun the analysis")
            return connection, meta
        except BaseException:
            connection.close()
            raise

    def materialize(self, batches, *, owner="local", scope="local", plan=None, stable_order=False):
        """Bound memory to one driver batch, verify before exposing any snapshot."""
        from agent.verification.result_verifier import verify_result, ResultVerificationError, complete_row_limit
        identifier = uuid4().hex
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._sweep_lock:
            sweep = time() - self._sweeps.get(str(self.directory), 0) >= 300
            if sweep:
                self._sweeps[str(self.directory)] = time()
        if sweep:
            self.cleanup_expired()
        path = self._path(identifier)
        connection = sqlite3.connect(path)
        count, columns = 0, None
        profile_rows = []
        last_order_key = None
        order = []
        if plan:
            output = next(n for n in plan.nodes if n.id == plan.output)
            fields = {f.name: f.dtype for f in plan.contract.fields}
            for item in output.order_by:
                name = next((e.name for e in output.expressions if e.expression == item.expression), item.expression.name)
                if item.expression.kind != "column" or fields.get(name) not in {"number", "integer"}:
                    order = []
                    break  # Text ordering follows the database collation.
                order.append((name, item.descending, item.nulls))
        try:
            connection.execute("CREATE TABLE result_rows (sequence INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            connection.execute("CREATE TABLE metadata (payload TEXT NOT NULL)")
            unique = bool(plan and plan.contract.unique_grain)
            if unique:
                connection.execute("CREATE TABLE grain_keys (value TEXT PRIMARY KEY)")
            for batch in batches:
                check_cancelled()
                from agent.runtime.execution_budget import active_budget
                budget = active_budget.get()
                if budget:
                    budget.check()
                current = list(batch["columns"])
                if columns is None:
                    columns = current
                if current != columns:
                    raise ResultVerificationError("Output fields changed while streaming results")
                rows = batch["rows"]
                if len(profile_rows) < 2000:
                    profile_rows.extend(rows[:2000 - len(profile_rows)])
                if plan:
                    verify_result(plan, {"rows": rows, "columns": columns, "row_count": len(rows), "_partial_batch": True})
                if order:
                    from decimal import Decimal
                    for row in rows:
                        key = tuple((0 if nulls == "first" else 2, Decimal(0)) if row[name] is None else
                            (1, Decimal(str(row[name])) * (-1 if descending else 1)) for name, descending, nulls in order)
                        if last_order_key is not None and key < last_order_key:
                            raise ResultVerificationError("Returned numeric ranking/order violates the verified output order")
                        last_order_key = key
                if unique:
                    try:
                        connection.executemany("INSERT INTO grain_keys VALUES (?)", [(json.dumps([row[k] for k in plan.contract.grain], ensure_ascii=False),) for row in rows])
                    except sqlite3.IntegrityError as exc:
                        raise ResultVerificationError("Output contains duplicate records across result batches at the requested grain") from exc
                connection.executemany("INSERT INTO result_rows(payload) VALUES (?)", [(json.dumps(row, ensure_ascii=False, allow_nan=False),) for row in rows])
                count += len(rows)
            maximum = complete_row_limit(plan) if plan else None
            if plan and (count < plan.contract.min_rows or maximum is not None and count > maximum):
                raise ResultVerificationError("Complete output row count violates its contract")
            profile = _result_profile(profile_rows, columns or [])
            profile["profiled_rows"] = len(profile_rows)
            profile["complete"] = len(profile_rows) == count
            meta = {"version": 1, "authority": self.authority, "owner": str(owner), "scope": str(scope), "expires": time() + RESULT_TTL_SECONDS,
                    "columns": columns or [], "total_rows": count, "stable_order": stable_order,
                    "plan_fingerprint": plan.fingerprint() if plan else None,
                    "profile": profile}
            connection.execute("INSERT INTO metadata VALUES (?)", (json.dumps(meta),))
            connection.commit()
        except BaseException:
            connection.close()
            path.unlink(missing_ok=True)
            raise
        finally:
            close = getattr(batches, "close", None)
            if close:
                close()
            connection.close()
        return self.page(identifier, owner)

    def page(self, identifier, owner, *, page=1, page_size=RESULT_PAGE_SIZE):
        if page < 1 or not 1 <= page_size <= 500:
            raise ValueError("Invalid result page")
        connection, meta = self._open(identifier, owner)
        try:
            offset = (page - 1) * page_size
            # Primary-key seek avoids scanning/skipping rows in a live database.
            rows = [json.loads(r[0]) for r in connection.execute(
                "SELECT payload FROM result_rows WHERE sequence > ? ORDER BY sequence LIMIT ?", (offset, page_size))]
        finally:
            connection.close()
        total_pages = max(1, (meta["total_rows"] + page_size - 1) // page_size)
        if not meta["stable_order"]:
            _LOG.info("result_snapshot_ordering_unproven result_id=%s total_rows=%s", identifier, meta["total_rows"])
        return {"rows": rows, "row_count": len(rows), "columns": meta["columns"], "truncated": False,
                "total_row_count": meta["total_rows"], "result_id": identifier,
                "pagination": {"page": page, "page_size": page_size, "total_rows": meta["total_rows"],
                    "total_pages": total_pages, "has_next": page < total_pages,
                    "stable_ordering": meta["stable_order"], "snapshot": "materialized"},
                "profile": meta.get("profile"),
                "limitations": []}

    def all_rows(self, identifier, owner):
        """Read the complete authorized snapshot in stored sequence order."""
        connection, meta = self._open(identifier, owner)
        try:
            rows = []
            cursor = connection.execute("SELECT payload FROM result_rows ORDER BY sequence")
            while True:
                batch = cursor.fetchmany(RESULT_BATCH_SIZE)
                if not batch:
                    break
                rows.extend(json.loads(item[0]) for item in batch)
            return rows, list(meta["columns"]), int(meta["total_rows"])
        finally:
            connection.close()

    def csv_chunks(self, identifier, owner):
        # Validate ownership before response headers are sent as well as on open.
        connection, meta = self._open(identifier, owner)
        try:
            buffer = io.StringIO(newline="")
            writer = csv.writer(buffer)
            writer.writerow(meta["columns"])
            yield buffer.getvalue()
            cursor = connection.execute("SELECT payload FROM result_rows ORDER BY sequence")
            while True:
                check_cancelled()
                records = cursor.fetchmany(RESULT_BATCH_SIZE)
                if not records:
                    break
                buffer.seek(0); buffer.truncate(0)
                for record in records:
                    row = json.loads(record[0])
                    # Prevent spreadsheet formula execution for text values.
                    values = [row.get(c) for c in meta["columns"]]
                    values = ["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in values]
                    writer.writerow(values)
                yield buffer.getvalue()
        finally:
            connection.close()

    def cleanup_expired(self):
        """Only remove this store's expired generated snapshots, never source files."""
        if not self.directory.exists():
            return
        for path in self.directory.glob("*.sqlite3"):
            if not re.fullmatch(r"[a-f0-9]{32}\.sqlite3", path.name):
                continue
            try:
                connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
                try:
                    metadata = json.loads(connection.execute("SELECT payload FROM metadata").fetchone()[0])
                    expired = metadata.get("version") == 1 and metadata.get("authority") == self.authority and metadata["expires"] < time()
                finally:
                    connection.close()
                if expired:
                    path.unlink(missing_ok=True)
            except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
                continue  # A concurrent reader/writer may own this snapshot.
