"""Database-agnostic source selection regressions (offline)."""
from agent.source_resolver import infer_source


def test_plural_subject_and_column_resolve_sql_database():
    schema = {"sql": {"databases": {
        "first": {"tables": {"unrelated": {"columns": {"cost": {"type": "int"}}}}},
        "second": {"tables": {"restaurants": {"columns": {
            "restaurant_id": {"type": "int"}, "locations": {"type": "text"}}}}},
    }}}
    selected = infer_source("can you give me all the restaurant locations", schema)
    assert selected["database_id"] == "second"
    assert selected["source"] == "sql"


def test_uses_column_metadata_not_dataset_vocabulary():
    schema = {"sql": {"databases": {
        "alpha": {"tables": {"opaque_one": {"columns": {"orbits": "int"}}}},
        "beta": {"tables": {"opaque_two": {"columns": {"nebulae": "text"}}}},
    }}}
    assert infer_source("show nebulae", schema)["database_id"] == "beta"


def test_same_metadata_does_not_guess():
    schema = {"sql": {"databases": {
        "a": {"tables": {"events": {"columns": {"place": "text"}}}},
        "b": {"tables": {"events": {"columns": {"place": "text"}}}},
    }}}
    assert infer_source("show events by place", schema) is None


def test_excel_can_win_without_sql_preference():
    schema = {
        "sql": {"databases": {"a": {"tables": {"unrelated": {"columns": {"x": "int"}}}}}},
        "excel": {"survey.xlsx::Sheet1": {"columns": {"galaxy_name": "text"}}},
    }
    assert infer_source("show galaxy names", schema)["source"] == "excel"


def test_no_rows_or_values_used_for_routing():
    schema = {"sql": {"databases": {
        "a": {"tables": {"unrelated": {"columns": {"foo": "text"},
            "rows": [{"secret": "galaxies"}]}}},
        "b": {"tables": {"galaxies": {"columns": {"foo": "text"}}}},
    }}}
    assert infer_source("list galaxies", schema)["database_id"] == "b"


def test_duplicate_sql_table_names_use_columns_for_routing():
    from agent.source_resolver import resolve_source
    schema = {"sql": {"databases": {
        "a": {"tables": {"events": {"columns": {"distance": "float"}}}},
        "b": {"tables": {"events": {"columns": {"duration": "float"}}}},
    }}}
    assert resolve_source("show events by duration", schema) is None
    assert infer_source("show events by duration", schema)["database_id"] == "b"
