"""Tests for deterministic fallback behavior and structured logging when Qwen is unavailable."""
from __future__ import annotations

import logging
import unittest

from agent.gemini_qwen_pipeline import ModelGatewayError, ResultInterpreter, SQLQuery


class _UnavailableQwen:
    model = "qwen3.5:27b"

    def generate_json(self, system: str, user: str) -> dict:
        raise ModelGatewayError("Ollama unavailable", category="provider_unavailable")


class _HealthyQwen:
    model = "qwen3.5:27b"

    def generate_json(self, system: str, user: str) -> dict:
        return {
            "answer": "North has the highest revenue at ₹1,200, followed by South at ₹800.",
            "description": "Revenue is concentrated in North across the 2 returned regions.",
            "visualization": {
                "recommended": True,
                "chart_type": "bar",
                "category_field": "region",
                "value_field": "revenue",
                "series": ["revenue"],
            },
            "follow_up_suggestions": ["Break down North revenue by month"],
        }


class TestResultInterpretationFallback(unittest.TestCase):
    def test_qwen_unavailable_uses_deterministic_formatter_and_logs_metadata(self) -> None:
        interp = ResultInterpreter(qwen=_UnavailableQwen())
        query = SQLQuery(sql="SELECT region, revenue FROM sales", dialect="postgresql", database_id="db1")
        result = {
            "columns": ["region", "revenue"],
            "rows": [
                {"region": "North", "revenue": 1200},
                {"region": "South", "revenue": 800},
            ],
            "row_count": 2,
            "total_row_count": 2,
        }

        with self.assertLogs("atlas.pipeline", level=logging.INFO) as cm:
            answer, description, visualization, limitations = interp.interpret(
                "What is revenue by region?", query, result
            )

        self.assertIn("North", answer)
        self.assertIn("1,200", answer)
        self.assertEqual(description, "")
        self.assertIsNone(visualization)
        self.assertTrue(any("Additional interpretation was unavailable" in lim for lim in limitations))

        joined = "\n".join(cm.output)
        self.assertIn("result_interpretation_failed", joined)
        self.assertIn("response_generator=deterministic_formatter", joined)
        self.assertIn("fallback_reason=provider_unavailable", joined)
        self.assertIn("interpretation_source=sql_result_deterministic_fallback", joined)

    def test_qwen_success_logs_qwen_source(self) -> None:
        interp = ResultInterpreter(qwen=_HealthyQwen())
        query = SQLQuery(sql="SELECT region, revenue FROM sales", dialect="postgresql", database_id="db1")
        result = {
            "columns": ["region", "revenue"],
            "rows": [
                {"region": "North", "revenue": 1200},
                {"region": "South", "revenue": 800},
            ],
            "row_count": 2,
            "total_row_count": 2,
        }

        with self.assertLogs("atlas.pipeline", level=logging.INFO) as cm:
            answer, _description, visualization, _limitations = interp.interpret(
                "What is revenue by region?", query, result
            )

        self.assertIn("North", answer)
        self.assertTrue(visualization and visualization.get("recommended"))
        joined = "\n".join(cm.output)
        self.assertIn("response_generator=qwen", joined)
        self.assertIn("fallback_reason=none", joined)
        self.assertIn("interpretation_source=qwen_llm", joined)


if __name__ == "__main__":
    unittest.main()
