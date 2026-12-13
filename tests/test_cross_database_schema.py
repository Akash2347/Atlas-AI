"""Offline tests for cross-engine metadata and advisory failure handling."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from agent.schema_understanding import SchemaUnderstanding
from connectors import sqlalchemy_connector as module
from web_api.formatters import public_schema


class FakeInspector:
    default_schema_name = 'dbo'
    def get_schema_names(self):
        return ['dbo', 'sales', 'sys']
    def get_table_names(self, schema=None):
        return {'dbo': ['Orders'], 'sales': ['Orders'], 'sys': ['system_only']}[schema]
    def get_view_names(self, schema=None):
        return []
    def get_pk_constraint(self, name, schema=None):
        return {'constrained_columns': ['Order ID']}
    def get_columns(self, name, schema=None):
        return [
            {'name': 'Order ID', 'type': 'INTEGER', 'nullable': False},
            {'name': 'Total', 'type': 'DECIMAL', 'nullable': True},
        ]
    def get_foreign_keys(self, name, schema=None):
        return ([{'constrained_columns': ['Order ID'],
                  'referred_table': 'Orders', 'referred_columns': ['Order ID'],
                  'referred_schema': 'dbo'}] if schema == 'sales' else [])


def test_mssql_discovers_same_named_tables_in_distinct_schemas(monkeypatch):
    class Preparers:
        @staticmethod
        def quote(identifier):
            return f'[{identifier}]'
    inspector = FakeInspector()
    monkeypatch.setattr(module, 'inspect', lambda engine: inspector)
    connector = module.SQLAlchemyConnector.__new__(module.SQLAlchemyConnector)
    connector.dialect = 'mssql'
    connector.engine = SimpleNamespace(dialect=SimpleNamespace(
        identifier_preparer=Preparers(), server_version_info=(16, 0)))
    metadata = connector.get_schema_metadata()
    assert set(metadata['tables']) == {'Orders', 'sales.Orders'}
    assert metadata['tables']['Orders']['schema'] is None
    assert metadata['tables']['sales.Orders']['schema'] == 'sales'
    assert metadata['relationships'] == [{
        'from_table': 'sales.Orders', 'from_columns': ['Order ID'],
        'to_table': 'Orders', 'to_columns': ['Order ID'],
    }]
    assert connector.get_tables() == ['Orders', 'sales.Orders']
    assert connector._quoted_table('Orders') == '[Orders]'
    assert connector._quoted_table('sales.Orders') == '[sales].[Orders]'
    with pytest.raises(ValueError, match='Unknown table'):
        connector._quoted_table('other.Orders')


def test_local_ollama_refused_preserves_real_schema_and_explains(tmp_path):
    class Refused:
        def chat(self, **kwargs):
            raise OSError('[WinError 10061] No connection could be made')
    analyzer = SchemaUnderstanding(ollama_client=Refused(), cache_path=tmp_path / 'cache.json')
    source = {'tables': {'A': {'columns': {'id': {'type': 'integer'}}}}, 'relationships': []}
    hints = analyzer.understand(source)
    assert hints == {'tables': {}}
    assert analyzer.last_status == 'unavailable'
    assert 'Ollama' in analyzer.last_error
    assert 'OLLAMA_HOST' in analyzer.last_error
    ui = public_schema({'sql': {'databases': {'database_1': {**source, 'semantic_hints': hints}}}})
    assert ui['sql']['database_1']['tables']['A']['columns']['id']['type'] == 'integer'


def test_local_db_roots_are_configurable(tmp_path, monkeypatch):
    path = tmp_path / 'approved' / 'instance.db'
    path.parent.mkdir()
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE sample (id INTEGER PRIMARY KEY)')
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOTS', str(path.parent))
    conn = module.SQLAlchemyConnector('', 0, '', '', str(path), dialect='sqlite')
    assert conn.get_tables() == ['sample']
    conn.close()


def test_connection_refused_error_has_safe_database_diagnostic():
    from connectors.connection_diagnostics import diagnose_connection_failure
    msg = diagnose_connection_failure(OSError('[WinError 10061] actively refused password=DO_NOT_LOG'))
    assert 'Database server refused' in msg
    assert 'DO_NOT_LOG' not in msg
