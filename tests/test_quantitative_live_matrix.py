"""Test the live harness's independent oracles; no live-model success is implied."""
from datetime import datetime, timezone
import sqlite3

import pytest
from scripts.validate_quantitative_matrix import cases, correct, fixture


@pytest.mark.parametrize("seed", [29, 173, 601])
def test_disposable_matrix_discovers_varied_keys_and_checks_reference_results(tmp_path, seed):
    path = tmp_path / "oracle.db"
    ref = datetime(2036, 3, 31, 9, tzinfo=timezone.utc)
    names, rows = fixture(path, ref, seed)
    entries = cases(names, rows, ref)
    assert len(entries) == len({c["category"] for c in entries}) == 13
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        n = names
        totals = [dict(r) for r in db.execute(f'SELECT "{n["entity_id"]}", SUM("{n["amount"]}") AS total FROM "{n["events"]}" GROUP BY "{n["entity_id"]}"')]
        assert correct(totals, next(c for c in entries if c["category"] == "grouped_aggregation")["expected_rows"], [n["entity_id"], "total"])
        total = [dict(r) for r in db.execute(f'SELECT SUM("{n["amount"]}") AS total FROM "{n["events"]}"')]
        assert correct(total, next(c for c in entries if c["category"] == "simple_aggregation")["expected_rows"], ["total"])
        comparison = db.execute(f'''WITH entity_metrics AS (
            SELECT e."{n["entity_id"]}" AS eid, u."{n["group_id"]}" AS gid, AVG(e."{n["rating"]}") AS score, SUM(e."{n["amount"]}") AS revenue
            FROM "{n["events"]}" e JOIN "{n["entities"]}" u ON e."{n["entity_id"]}"=u."{n["entity_id"]}" GROUP BY e."{n["entity_id"]}",u."{n["group_id"]}"
            ), group_metrics AS (SELECT gid,AVG(score) AS group_score,AVG(revenue) AS group_revenue FROM entity_metrics GROUP BY gid)
            SELECT eid AS "{n["entity_id"]}" FROM entity_metrics a JOIN group_metrics b ON a.gid=b.gid WHERE a.score>b.group_score AND a.revenue<b.group_revenue''')
        assert correct([dict(r) for r in comparison], next(c for c in entries if c["category"] == "comparative_aggregation")["expected_rows"], [n["entity_id"]])


def test_reference_comparison_rejects_wrong_values_extra_fields_and_wrong_order():
    expected = [{"key": 3, "value": 9.}, {"key": 1, "value": 7.}]
    assert correct(list(reversed(expected)), expected, ["key", "value"])
    assert not correct(list(reversed(expected)), expected, ["key", "value"], ordered=True)
    assert not correct([{"key": 3, "value": 8.}, expected[1]], expected, ["key", "value"])
    assert not correct([{**expected[0], "extra": 1}, expected[1]], expected, ["key", "value"])
