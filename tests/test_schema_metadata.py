"""Offline tests for live-schema serialization; no hardcoded dataset behavior."""
from agent.schema_prompt import dynamic_few_shots, format_database_schemas
from metadata.schema_inspector import (
    compact_schema,
    inspect_sql_database_cached,
    invalidate_cached_sql_schema,
)


class DummyConnector:
    connection_id = "conn_dynamic"
    database_name = "space_db"
    label = "Sample source"
    host = "127.0.0.1"
    port = 3306
    username = "readonly"

    def __init__(self):
        self.lookups = 0

    def get_schema_metadata(self):
        self.lookups += 1
        return {
            "tables": {
                "nebula_fleet": {"columns": {
                    "vehicle_id": {"type": "int", "primary_key": True, "nullable": False},
                    "region_code": {"type": "varchar(3)", "nullable": False},
                    "group_num": {"type": "int", "nullable": False},
                }},
                "star_routes": {"columns": {
                    "route_id": {"type": "bigint", "primary_key": True, "nullable": False},
                    "region_code": {"type": "varchar(3)", "nullable": False},
                    "group_num": {"type": "int", "nullable": False},
                }},
            },
            "relationships": [{
                "from_table": "nebula_fleet", "from_columns": ["region_code", "group_num"],
                "to_table": "star_routes", "to_columns": ["region_code", "group_num"],
            }],
        }


def test_schema_dynamic_key_relationship_and_no_rows():
    connector = DummyConnector()
    metadata = inspect_sql_database_cached(connector)
    schema = compact_schema(metadata)
    context = format_database_schemas({connector.connection_id: schema}, "group fleet by route")
    assert '<database_schema id="conn_dynamic"' in context
    assert '<table name="nebula_fleet">' in context
    assert 'primary_key="true"' in context
    assert '`nebula_fleet`.`region_code` = `star_routes`.`region_code`' in context
    assert '`nebula_fleet`.`group_num` = `star_routes`.`group_num`' in context
    assert 'sample_rows' not in schema['tables']['nebula_fleet']
    assert connector.lookups == 1
    inspect_sql_database_cached(connector)
    assert connector.lookups == 1
    invalidate_cached_sql_schema(connector)
    inspect_sql_database_cached(connector)
    assert connector.lookups == 2


def test_few_shots_use_live_schema_only():
    connector = DummyConnector()
    schema = compact_schema(inspect_sql_database_cached(connector))
    examples = dynamic_few_shots({connector.connection_id: schema}, "show nebula_fleet")
    assert "nebula_fleet" in examples
    assert "star_routes" in examples
    assert " JOIN " in examples
    assert "customers" not in examples.lower()
    assert "orders" not in examples.lower()


def test_large_schema_has_catalog_and_bounded_details():
    schema = {"tables": {
        f"resource_{i}": {"columns": {f"value_{i}": {"type": "float"}}}
        for i in range(60)
    }, "relationships": []}
    context = format_database_schemas({"db-1": schema}, "resource_59", max_tables=10)
    assert 'resource_59' in context
    assert 'all_table_names' in context
    assert context.count('<table name=') == 10


def test_large_schema_retrieval_can_rank_unverified_descriptions():
    # Entirely synthetic names: retrieval must use the supplied metadata only.
    schema = {
        "tables": {
            **{f"opaque_table_{i}": {"columns": {"opaque_key": {"type": "integer"}}}
               for i in range(35)},
            "opaque_special": {"columns": {"unlabeled_measure": {"type": "decimal"}}},
        },
        "relationships": [],
        "semantic_hints": {"tables": {
            "opaque_special": {"columns": {"unlabeled_measure": "possibly spacecraft expenditure"}}
        }},
    }
    rendered = format_database_schemas({"db-x": schema}, "spacecraft expenditure", max_tables=5)
    assert '<table name="opaque_special">' in rendered
    assert 'unverified_semantic_hint' in rendered
    assert rendered.count('<table name=') == 5


def test_schema_retrieval_preserves_fk_neighbors_under_budget():
    schema = {"tables": {
        **{f"unrelated_{i}": {"columns": {"key": {"type": "int"}}} for i in range(20)},
        "main_record": {"columns": {"id": {"type": "int"}}},
        "lookup_record": {"columns": {"id": {"type": "int"}}},
    }, "relationships": [{
        "from_table": "main_record", "from_columns": ["id"],
        "to_table": "lookup_record", "to_columns": ["id"]
    }]}
    rendered = format_database_schemas({"db-x": schema}, "main_record", max_tables=5)
    assert '<table name="main_record">' in rendered
    assert '<table name="lookup_record">' in rendered
    assert '<foreign_key>' in rendered
