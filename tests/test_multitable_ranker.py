"""Run: python -m pytest tests/test_multitable_ranker.py -q"""
from agent.source_ranker import rank_table_groups, select_best_source


def make_db(tables, edges=()):
    return {"sql": {"databases": {"db": {
        "tables": {name: {"columns": {col: {"type": typ} for col, typ in columns.items()}}
                   for name, columns in tables.items()},
        "relationships": [dict(from_table=a, to_table=b,
                               from_columns=[x], to_columns=[y])
                          for a, x, b, y in edges],
    }}}, "excel": {}}


def test_two_tables_selected_for_dimension_and_measure():
    schema = make_db({
        "Customers": {"CustomerID": "INT", "City": "TEXT"},
        "Orders": {"OrderID": "INT", "CustomerID": "INT", "Revenue": "DECIMAL"},
    }, [("Orders", "CustomerID", "Customers", "CustomerID")])
    chosen = select_best_source("show revenue by city", schema)
    assert set(chosen["selected_tables"]) == {"Customers", "Orders"}
    assert chosen["verified_join_paths"] == [{
        "from_table": "Orders", "from_columns": ["CustomerID"],
        "to_table": "Customers", "to_columns": ["CustomerID"]}]


def test_three_tables_include_bridge():
    schema = make_db({
        "CustomerDetails": {"CustomerID": "INT", "City": "TEXT"},
        "OrderHeader": {"OrderID": "INT", "CustomerID": "INT"},
        "OrderLines": {"OrderID": "INT", "Revenue": "DECIMAL"},
    }, [("OrderHeader", "CustomerID", "CustomerDetails", "CustomerID"),
        ("OrderLines", "OrderID", "OrderHeader", "OrderID")])
    chosen = select_best_source("show revenue by city", schema)
    assert set(chosen["selected_tables"]) == {"CustomerDetails", "OrderHeader", "OrderLines"}
    assert len(chosen["verified_join_paths"]) == 2


def test_one_table_stays_one_when_it_covers_everything():
    schema = make_db({
        "RevenueReport": {"City": "TEXT", "Revenue": "DECIMAL", "CustomerID": "INT"},
        "CustomerDetails": {"CustomerID": "INT", "Name": "TEXT"},
    }, [("RevenueReport", "CustomerID", "CustomerDetails", "CustomerID")])
    chosen = select_best_source("show revenue by city", schema)
    assert chosen["selected_tables"] == ["RevenueReport"]


def test_disconnected_tables_never_joined():
    schema = make_db({
        "RevenueReport": {"Revenue": "DECIMAL"},
        "Locations": {"City": "TEXT"},
    })
    chosen = select_best_source("show revenue by city", schema)
    assert len(chosen["selected_tables"]) == 1
    assert chosen["verified_join_paths"] == []


def test_invalid_fk_column_does_not_create_join():
    schema = make_db({
        "RevenueReport": {"Revenue": "DECIMAL", "CustomerID": "INT"},
        "Locations": {"City": "TEXT", "CustomerID": "INT"},
    }, [("RevenueReport", "MissingID", "Locations", "CustomerID")])
    chosen = select_best_source("show revenue by city", schema)
    assert len(chosen["selected_tables"]) == 1


def test_explicit_table_is_kept_in_group():
    schema = make_db({
        "RevenueReport": {"Revenue": "DECIMAL", "CustomerID": "INT"},
        "Locations": {"City": "TEXT", "CustomerID": "INT"},
    }, [("RevenueReport", "CustomerID", "Locations", "CustomerID")])
    chosen = select_best_source("show revenue by city", schema,
                                forced_database_id="db", required_table="Locations")
    assert set(chosen["selected_tables"]) == {"RevenueReport", "Locations"}


def test_no_cross_database_join():
    schema = {"sql": {"databases": {
        "one": {"tables": {"Sales": {"columns": {"Revenue": {"type": "DECIMAL"}}}}, "relationships": []},
        "two": {"tables": {"Places": {"columns": {"City": {"type": "TEXT"}}}}, "relationships": []},
    }}, "excel": {}}
    for group in rank_table_groups("show revenue by city", schema):
        assert len(group.tables) == 1


def test_deterministic_group_ranking_independent_of_order():
    schema = make_db({
        "Orders": {"Revenue": "DECIMAL", "CustomerID": "INT"},
        "Customers": {"City": "TEXT", "CustomerID": "INT"},
    }, [("Orders", "CustomerID", "Customers", "CustomerID")])
    other = make_db({
        "Customers": {"CustomerID": "INT", "City": "TEXT"},
        "Orders": {"CustomerID": "INT", "Revenue": "DECIMAL"},
    }, [("Orders", "CustomerID", "Customers", "CustomerID")])
    assert select_best_source("show revenue by city", schema)["selected_tables"] == \
           select_best_source("show revenue by city", other)["selected_tables"]


def test_join_group_can_be_selected_with_exact_value_evidence():
    class FakeConnector:
        def probe_text_values(self, table, column, values, limit=12):
            if (table, column) == ("Locations", "City"):
                return [v for v in values if v in ("Coral Gables", "Miami Beach")]
            return []

    schema = make_db({
        "Locations": {"City": "VARCHAR", "LocationID": "INT"},
        "Transactions": {"LocationID": "INT", "Revenue": "DECIMAL"},
    }, [("Transactions", "LocationID", "Locations", "LocationID")])
    chosen = select_best_source(
        "show revenue difference between Coral Gables and Miami Beach",
        schema, {"db": FakeConnector()},
    )
    assert set(chosen["selected_tables"]) == {"Locations", "Transactions"}
    assert chosen["evidence"]["exact_value_evidence"] >= 2
