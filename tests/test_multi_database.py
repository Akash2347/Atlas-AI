"""Real SQLite integration, compatibility migration, parameter binding, and metadata tests.

Does not depend on any remote database, LLM, network, or uploaded dataset.
"""
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from connectors.database_store import DatabaseStore
from connectors.sqlalchemy_connector import (
    database_type_options,
    DATABASE_TYPES,
    SQLAlchemyConnector,
)
from metadata.schema_inspector import compact_schema, inspect_sql_database_cached


@pytest.fixture
def sqlite_file(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_LOCAL_DATABASE_ROOT", str(tmp_path))
    path = tmp_path / "arbitrary_test.db"
    connection = sqlite3.connect(path)
    connection.executescript('''
      CREATE TABLE "Unusual Sales" (
        "Record Key" INTEGER PRIMARY KEY,
        "Sale Amount" REAL,
        "Region Code" TEXT
      );
      CREATE TABLE "Linked Events" (
        "Event Key" INTEGER PRIMARY KEY,
        "Record Key" INTEGER REFERENCES "Unusual Sales"("Record Key")
      );
      INSERT INTO "Unusual Sales" VALUES (1, 112.50, 'North');
      INSERT INTO "Unusual Sales" VALUES (2, 50.00, 'South');
    ''')
    connection.close()
    return path


def test_registry_is_consistent():
    ids = {item["id"] for item in database_type_options()}
    assert ids == {"mssql", "mysql"} and ids <= set(DATABASE_TYPES)
    assert all("driver_package" in option for option in database_type_options())


def test_real_sqlite_schema_and_foreign_keys(sqlite_file):
    adapter = SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite', connection_id='arbitrary')
    assert adapter.test_connection() is True
    metadata = adapter.get_schema_metadata()
    assert set(metadata['tables']) == {'Unusual Sales', 'Linked Events'}
    assert metadata['tables']['Unusual Sales']['columns']['Record Key']['primary_key']
    assert metadata['relationships'] == [{
        'from_table': 'Linked Events', 'from_columns': ['Record Key'],
        'to_table': 'Unusual Sales', 'to_columns': ['Record Key']
    }]
    schema = compact_schema(inspect_sql_database_cached(adapter))
    assert schema['dialect'] == 'sqlite'
    assert schema['parameter_style'] == 'named'
    assert adapter.get_row_count('Unusual Sales') == 2
    assert len(adapter.get_preview('Unusual Sales', 1)) == 1
    adapter.close()


def test_real_sqlite_query_with_bound_value_and_spaced_column(sqlite_file):
    adapter = SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite')
    result = adapter.execute_select(
        'SELECT "Sale Amount" FROM "Unusual Sales" WHERE "Region Code" = :p0',
        ['North']
    )
    assert result['rows'] == [{'Sale Amount': 112.5}]
    assert not result['truncated']
    adapter.close()


def test_sqlite_database_is_readonly(sqlite_file):
    adapter = SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite')
    with pytest.raises(Exception):
        adapter.execute_select('DELETE FROM "Unusual Sales"')
    assert adapter.get_row_count('Unusual Sales') == 2
    adapter.close()


def test_nonexistent_local_database_not_created(tmp_path):
    path = tmp_path / 'nonexistent.db'
    with pytest.raises(ValueError):
        SQLAlchemyConnector('', 0, '', '', str(path), dialect='sqlite')
    assert not path.exists()


def test_saved_connection_records_upgrade(tmp_path, sqlite_file, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store_file = tmp_path / 'old_app.db'
    con = sqlite3.connect(store_file)
    con.execute('''CREATE TABLE database_connections (
      id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, label TEXT NOT NULL,
      host TEXT NOT NULL, port INTEGER NOT NULL, username TEXT NOT NULL,
      database_name TEXT NOT NULL, password_enc TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(user_id, label)
    )''')
    con.commit()
    con.close()
    store = DatabaseStore(store_file)
    with store._connect() as con:
        columns = [x[1] for x in con.execute('PRAGMA table_info(database_connections)')]
    assert 'dialect' in columns
    row = store.add_connection(17, 'SQL Server fixture', 'server', 0, '', '', 'synthetic', dialect='mssql')
    assert store.list_connections(17)[0]['dialect'] == 'mssql'
    assert store.list_connections(17)[0]['supported'] is True
    assert store.get_credentials(17, row['id'])['database'] == 'synthetic'
    from auth.user_store import AuthError
    with pytest.raises(AuthError, match='disabled'):
        store.add_connection(17, 'Unsupported local file', '', 0, '', '', str(sqlite_file), dialect='sqlite')


def test_local_file_path_restricted_to_configured_root(sqlite_file, tmp_path, monkeypatch):
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT', str(tmp_path / 'other_root'))
    with pytest.raises(ValueError, match='ATLAS_LOCAL_DATABASE_ROOT'):
        SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite')


def test_migrating_legacy_mysql_connection_keeps_database_type(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    from email_service.crypto import encrypt
    db_file = tmp_path / 'legacy.db'
    connection = sqlite3.connect(db_file)
    connection.execute('''CREATE TABLE database_connections (
      id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, label TEXT NOT NULL,
      host TEXT NOT NULL, port INTEGER NOT NULL, username TEXT NOT NULL,
      database_name TEXT NOT NULL, password_enc TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(user_id, label)
    )''')
    connection.execute('INSERT INTO database_connections VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
                       ('original', 17, 'Legacy MySQL', '127.0.0.1', 3306, 'reader',
                        'arbitrary_db', encrypt('test_secret'), '2026-01-01'))
    connection.commit()
    connection.close()
    store = DatabaseStore(db_file)
    assert store.list_connections(17)[0]['dialect'] == 'mysql'
    credentials = store.get_credentials(17, 'original')
    assert credentials['password'] == 'test_secret'
    assert credentials['dialect'] == 'mysql'


def test_named_parameters_are_not_interpolated(sqlite_file):
    adapter = SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite')
    result = adapter.execute_select(
        'SELECT "Record Key" FROM "Unusual Sales" WHERE "Region Code" = :p0',
        ["North' OR 1=1 --"],
    )
    assert result['row_count'] == 0
    adapter.close()


def test_sqlite_connector_supports_thread_pool_reads(sqlite_file):
    adapter = SQLAlchemyConnector('', 0, '', '', str(sqlite_file), dialect='sqlite')
    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = list(pool.map(lambda _: adapter.get_row_count('Unusual Sales'), range(12)))
    assert counts == [2] * 12
    adapter.close()
