"""Run: python -m pytest tests/test_source_ranker.py -q"""
from agent.source_ranker import rank_sources, select_best_source


class FakeConnector:
    def __init__(self, rows=None):
        self.rows = rows or {}
        self.probed = []

    def probe_text_values(self, table, column, values, limit=12):
        self.probed.append((table, column))
        present = {str(v).casefold() for v in self.rows.get((table, column), [])}
        return [v.casefold() for v in values if v.casefold() in present]


def schema():
    return {"sql": {"databases": {
        "alpha": {"tables": {"Invoices": {"columns": {
            "City": {"type": "VARCHAR(50)"}, "Revenue": {"type": "DECIMAL(12,2)"},
        }}}},
        "beta": {"tables": {"Events": {"columns": {
            "Location": {"type": "NVARCHAR(50)"}, "Tickets": {"type": "INT"},
        }}}},
    }}, "excel": {}}


def test_selects_metadata_highest_table():
    result = select_best_source("show revenue by city", schema(), {}, {})
    assert result["database_id"] == "alpha"
    assert result["name"] == "Invoices"


def test_exact_multiword_values_override_weak_metadata():
    connectors = {
        "alpha": FakeConnector({}),
        "beta": FakeConnector({("Events", "Location"): ["Coral Gables", "Miami Beach"]}),
    }
    result = select_best_source(
        "show difference between Coral Gables and Miami Beach", schema(), connectors, {}
    )
    assert result["database_id"] == "beta"
    assert result["name"] == "Events"


def test_no_schema_name_hardcoded_in_ranker():
    custom = {"sql": {"databases": {"z": {"tables": {"MetricsArchive": {"columns": {
        "Balance": {"type": "NUMERIC"}, "RegionCode": {"type": "VARCHAR"},
    }}}}}}, "excel": {}}
    result = select_best_source("show balance by region code", custom)
    assert result["database_id"] == "z"
    assert result["name"] == "MetricsArchive"


def test_sql_and_excel_metadata_compete():
    combined = schema()
    combined["excel"]["summary.xlsx::Sheet1"] = {"columns": {
        "Humidity": {"type": "FLOAT"}, "Station": {"type": "TEXT"},
    }}
    result = select_best_source("show average humidity by station", combined)
    assert result["source"] == "excel"
    assert result["name"] == "summary.xlsx::Sheet1"


def test_no_routing_for_ordinary_chat():
    assert select_best_source("hello", schema()) is None


def test_stable_ties_independent_of_connection_order():
    a = {"sql": {"databases": {
        "z": {"tables": {"One": {"columns": {"Revenue": {"type": "NUMERIC"}}}}},
        "a": {"tables": {"Two": {"columns": {"Revenue": {"type": "NUMERIC"}}}}},
    }}, "excel": {}}
    b = {"sql": {"databases": dict(reversed(list(a["sql"]["databases"].items())))}, "excel": {}}
    assert select_best_source("show revenue", a)["database_id"] == "a"
    assert select_best_source("show revenue", b)["database_id"] == "a"


def test_verified_fk_neighbor_improves_score():
    data = {"sql": {"databases": {"db": {
        "tables": {
            "Stock": {"columns": {"Qty": {"type": "INT"}, "ProductId": {"type": "INT"}}},
            "Sales": {"columns": {"Amount": {"type": "DECIMAL"}, "ProductId": {"type": "INT"}}},
        },
        "relationships": [{"from_table": "Sales", "to_table": "Stock", "from_columns": ["ProductId"], "to_columns": ["ProductId"]}],
    }}}, "excel": {}}
    ranked = rank_sources("show stock and sales by product", data)
    assert len(ranked) == 2
    assert any(x.evidence["verified_fk_neighbor_score"] > 0 for x in ranked)
