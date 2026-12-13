"""Migration of experiment assertions to Atlas 2.0's integrated requirement contract.

The removed intent-extractor module/model is deliberately not restored.
"""
import importlib.util

import pytest

from agent.planner import QueryPlanner
from agent.reasoning.analytical_ir import AnalyticalPlan


def test_optional_intent_experiment_is_removed():
    assert importlib.util.find_spec("agent.intent_extractor") is None
    import config
    assert not any(name.startswith("ATLAS_INTENT_") for name in vars(config))


@pytest.mark.parametrize("raw", ["{}", "[]", "not json", '{"requirements":"not a list"}'])
def test_invalid_structured_analysis_is_rejected(raw):
    with pytest.raises(ValueError):
        AnalyticalPlan.model_validate_json(raw)


def test_compatibility_routing_does_not_classify_with_an_llm():
    planner = QueryPlanner.__new__(QueryPlanner)
    class Never:
        def generate(self, *args):
            raise AssertionError("A separate intent-classification call is forbidden")
    planner.llm = Never()
    assert planner.classify_intent("an unfamiliar analysis", {}).requires_data
    assert not planner.classify_intent("hello", {}).requires_data
