"""Run in Atlas's .venv: python -m unittest discover -s tests -p test_semantic_sql_guard.py -v"""
import importlib.util
import unittest

from agent.semantic_sql_guard import (
    _date_columns,
    requested_quantity_metrics,
    SemanticSQLValidationError,
    validate_semantic_sql,
)

Q1 = ("For every region and product model, calculate total purchased quantity, "
      "total sold quantity, expected remaining stock, actual stock, and the "
      "difference between expected and actual stock. Highlight all discrepancies.")
Q2 = ("Detect region-product combinations where recorded stock appears inconsistent "
      "with purchasing and sales activity. Identify negative reconstructed inventory, "
      "unusually high stock relative to recent demand, and products with sales but "
      "no corresponding purchase records.")
SCHEMA = {"tables": {
    "purchase": {"columns": {"Region": "TEXT", "Model": "TEXT", "Purchase_Qty": "INTEGER", "Pur_Date": "DATE"}},
    "sales": {"columns": {"Region": "TEXT", "Model": "TEXT", "Qty": "INTEGER", "Invoice_Date": "DATE"}},
    "stock": {"columns": {"Region": "TEXT", "Model": "TEXT", "Stock_Qty": "INTEGER"}},
}}


class SemanticHelperTests(unittest.TestCase):
    def test_explicit_total_quantity_phrases(self):
        self.assertEqual(requested_quantity_metrics(Q1), ["purchased", "sold"])
        self.assertEqual(requested_quantity_metrics(Q2), [])

    def test_date_columns_from_schema_only(self):
        self.assertEqual(_date_columns(SCHEMA), {"pur_date", "invoice_date"})


@unittest.skipUnless(importlib.util.find_spec("sqlglot"), "Requires Atlas's sqlglot dependency")
class SemanticASTTests(unittest.TestCase):
    def check(self, question, sql):
        return validate_semantic_sql(question, sql, SCHEMA, dialect="mysql")

    def test_q1_missing_sales_quantity_rejected(self):
        sql = ("SELECT p.Region, p.Model, SUM(p.Purchase_Qty) AS Total_Purchased, "
               "SUM(p.Purchase_Qty) - SUM(st.Stock_Qty) AS Expected_Stock "
               "FROM purchase p LEFT JOIN stock st ON p.Region=st.Region AND p.Model=st.Model "
               "GROUP BY p.Region,p.Model")
        with self.assertRaisesRegex(SemanticSQLValidationError, "total-quantity metrics"):
            self.check(Q1, sql)

    def test_join_fanout_rejected_even_if_output_complete(self):
        sql = ("SELECT p.Region, p.Model, SUM(p.Purchase_Qty) AS Total_Purchased, "
               "SUM(s.Qty) AS Total_Sold FROM purchase p "
               "JOIN sales s ON p.Region=s.Region AND p.Model=s.Model "
               "GROUP BY p.Region,p.Model")
        with self.assertRaisesRegex(SemanticSQLValidationError, "multiple joined sources"):
            self.check(Q1, sql)

    def test_independent_aggregations_allowed(self):
        sql = ("WITH p AS (SELECT Region, Model, SUM(Purchase_Qty) AS Total_Purchased "
               "FROM purchase GROUP BY Region, Model), "
               "s AS (SELECT Region, Model, SUM(Qty) AS Total_Sold "
               "FROM sales GROUP BY Region, Model) "
               "SELECT p.Region, p.Model, p.Total_Purchased, s.Total_Sold "
               "FROM p LEFT JOIN s ON p.Region=s.Region AND p.Model=s.Model")
        self.check(Q1, sql)

    def test_q2_missing_counterpart_strategy_rejected(self):
        sql = ("WITH p AS (SELECT Region, Model, SUM(Purchase_Qty) AS pq FROM purchase "
               "GROUP BY Region,Model), s AS (SELECT Region,Model,SUM(Qty) AS sq "
               "FROM sales GROUP BY Region,Model) "
               "SELECT p.Region,p.Model,p.pq,s.sq FROM p LEFT JOIN s "
               "ON p.Region=s.Region AND p.Model=s.Model")
        with self.assertRaisesRegex(SemanticSQLValidationError, "no matching counterpart"):
            self.check(Q2, sql)

    def test_q2_max_date_does_not_satisfy_recent_demand(self):
        sql = ("WITH p AS (SELECT Region, Model FROM purchase), "
               "s AS (SELECT Region,Model,MAX(Invoice_Date) AS LatestDate FROM sales "
               "GROUP BY Region,Model), "
               "k AS (SELECT Region,Model FROM p UNION SELECT Region,Model FROM s) "
               "SELECT k.Region,k.Model,s.LatestDate FROM k LEFT JOIN s "
               "ON k.Region=s.Region AND k.Model=s.Model")
        with self.assertRaisesRegex(SemanticSQLValidationError, "date column"):
            self.check(Q2, sql)

    def test_q2_date_filter_and_union_satisfy_structural_checks(self):
        sql = ("WITH p AS (SELECT Region,Model FROM purchase), "
               "s AS (SELECT Region,Model,SUM(Qty) AS RecentQty FROM sales "
               "WHERE Invoice_Date >= DATE_SUB(CURRENT_DATE(), INTERVAL 90 DAY) "
               "GROUP BY Region,Model), "
               "k AS (SELECT Region,Model FROM p UNION SELECT Region,Model FROM s) "
               "SELECT k.Region,k.Model,s.RecentQty FROM k LEFT JOIN s "
               "ON k.Region=s.Region AND k.Model=s.Model")
        self.check(Q2, sql)


if __name__ == "__main__":
    unittest.main()
