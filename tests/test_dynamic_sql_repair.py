"""Run from the Atlas AI backend root after installing its requirements.

python -m unittest discover -s tests -p test_dynamic_sql_repair.py -v
"""
import unittest

from security.sql_reference_errors import SQLReferenceError
from security.sql_validator import validate_select

from agent.sql_repair_context import build_repair_evidence


class DynamicSQLReferenceRepairTests(unittest.TestCase):
    def setUp(self):
        self.schema = {
            "dialect": "mysql", "parameter_style": "named",
            "tables": {
                "events": {"columns": {"region": {}, "category": {}, "amount": {}}},
                "ledger": {"columns": {"region": {}, "category": {}, "amount": {}, "cost": {}}},
                "lookup": {"columns": {"id": {}, "description": {}}},
            },
            "relationships": [],
        }

    def test_unknown_column_is_typed_and_repairable_in_principle(self):
        with self.assertRaises(SQLReferenceError) as caught:
            validate_select(
                "SELECT region, SUM(amount - cost) FROM events GROUP BY region",
                schema=self.schema, dialect="mysql", parameter_style="named",
                parameters=[],
            )
        self.assertEqual(caught.exception.kind, "unknown_column")
        self.assertEqual(caught.exception.identifier.casefold(), "cost")

    def test_repair_candidates_come_from_live_schema(self):
        error = SQLReferenceError("Unknown column cost", kind="unknown_column", identifier="cost")
        evidence = build_repair_evidence(
            sql="SELECT region, SUM(amount - cost) FROM events GROUP BY region",
            schema=self.schema, dialect="mysql", error=error,
        )
        self.assertEqual(evidence["candidate_tables_from_live_schema"][0]["table"], "ledger")
        self.assertTrue(evidence["candidate_tables_from_live_schema"][0]["covers_all_referenced_identifiers"])
        events = next(item for item in evidence["candidate_tables_from_live_schema"] if item["table"] == "events")
        self.assertIn("cost", events["missing_identifiers"])

    def test_explicit_table_remains_visible(self):
        error = SQLReferenceError("Unknown column cost", kind="unknown_column", identifier="cost")
        evidence = build_repair_evidence(
            sql="SELECT region, SUM(amount - cost) FROM events GROUP BY region",
            schema=self.schema, dialect="mysql", error=error,
            explicit_table="events", max_tables=2,
        )
        self.assertEqual(evidence["explicitly_requested_table"], "events")
        self.assertIn("events", [item["table"] for item in evidence["candidate_tables_from_live_schema"]])

    def test_no_unverified_join_invented(self):
        error = SQLReferenceError("Unknown column cost", kind="unknown_column", identifier="cost")
        evidence = build_repair_evidence(
            sql="SELECT region, SUM(amount - cost) FROM events GROUP BY region",
            schema=self.schema, dialect="mysql", error=error,
        )
        self.assertEqual(evidence["verified_fk_edges_between_candidates"], [])

    def test_unsafe_sql_is_not_typed_as_reference_error(self):
        with self.assertRaises(ValueError) as caught:
            validate_select("DELETE FROM events", schema=self.schema, dialect="mysql")
        self.assertNotIsInstance(caught.exception, SQLReferenceError)

    def test_unknown_table_outside_live_schema_is_typed(self):
        with self.assertRaises(SQLReferenceError) as caught:
            validate_select("SELECT id FROM invented", schema=self.schema, dialect="mysql")
        self.assertEqual(caught.exception.kind, "unknown_table")


if __name__ == "__main__":
    unittest.main()
