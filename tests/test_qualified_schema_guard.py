"""SQL namespaces are allowed only when discovered; database catalogs remain denied."""
import pytest

pytest.importorskip('sqlglot')

from security.sql_validator import validate_select
from agent.sql_identifier_repair import repair_sql_identifiers


SCHEMA = {'tables': {
    'Orders': {'columns': {'Order ID': {'type': 'int'}}},
    'sales.Orders': {'columns': {'Order ID': {'type': 'int'}, 'Total': {'type': 'money'}}},
}}


def test_verified_schema_qualified_select_is_valid():
    sql = 'SELECT s.[Total] FROM [sales].[Orders] AS s'
    assert validate_select(sql, schema=SCHEMA, dialect='mssql', parameter_style='named') == sql


def test_unknown_schema_is_rejected():
    with pytest.raises(ValueError, match='outside the live schema'):
        validate_select('SELECT * FROM [other].[Orders]', schema=SCHEMA,
                        dialect='mssql', parameter_style='named')


def test_catalog_qualified_reference_is_rejected():
    with pytest.raises(ValueError, match='Cross-database'):
        validate_select('SELECT * FROM [foreign_catalog].[sales].[Orders]', schema=SCHEMA,
                        dialect='mssql', parameter_style='named')


def test_column_repair_matches_exact_namespace():
    sql = 'SELECT s.Total FROM [sales].[Orders] AS s'
    assert repair_sql_identifiers(sql, SCHEMA, 'mssql', 'named')
