"""Real SQLite regression tests; no model, network, or fixed production vocabulary."""
import sqlite3

from agent.value_routing import discover_value_source
from connectors.sqlalchemy_connector import SQLAlchemyConnector


def _database(tmp_path, name, values):
    path = tmp_path / (name + '.db')
    con = sqlite3.connect(path)
    con.execute('CREATE TABLE "Inventory Items" ("Record ID" INTEGER, "Item Label" TEXT, "Units" INT)')
    con.executemany('INSERT INTO "Inventory Items" VALUES (?, ?, ?)',
                    [(i, value, i + 1) for i, value in enumerate(values)])
    con.commit()
    con.close()
    return path


def _schema(connectors):
    return {'sql': {'databases': {
        key: {'dialect': 'sqlite', 'tables': connector.get_schema_metadata()['tables']}
        for key, connector in connectors.items()
    }}, 'excel': {}}


def test_verified_values_identify_correct_connection_with_same_table_metadata(tmp_path, monkeypatch):
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT', str(tmp_path))
    a = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'a', ['Vega', 'Lyra'])),
                           dialect='sqlite', connection_id='a')
    b = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'b', ['Orion', 'Pulsar'])),
                           dialect='sqlite', connection_id='b')
    try:
        connectors = {'a': a, 'b': b}
        from agent.value_routing import _candidates

        schema = _schema(connectors)
        question = "Compare Vega and Lyra by units"

        print("\nCANDIDATES:", _candidates(question, schema))
        print("DATABASE IDS:", list(connectors.keys()))

        result = discover_value_source(question, schema, connectors)

        print("ROUTING RESULT:", result)

        assert result is not None, "Value routing returned None"

        assert result['database_id'] == 'a'
        assert result['candidate_tables'] == ['Inventory Items']
    finally:
        a.close(); b.close()


def test_tied_values_never_guess_connection(tmp_path, monkeypatch):
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT', str(tmp_path))
    a = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'a', ['Vega', 'Lyra'])),
                           dialect='sqlite', connection_id='a')
    b = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'b', ['Vega', 'Lyra'])),
                           dialect='sqlite', connection_id='b')
    try:
        connectors = {'a': a, 'b': b}
        assert discover_value_source('Compare Vega and Lyra by units', _schema(connectors), connectors) is None
    finally:
        a.close(); b.close()


def test_no_values_does_not_choose(tmp_path, monkeypatch):
    monkeypatch.setenv('ATLAS_LOCAL_DATABASE_ROOT', str(tmp_path))
    a = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'a', ['Vega'])),
                           dialect='sqlite', connection_id='a')
    b = SQLAlchemyConnector('', 0, '', '', str(_database(tmp_path, 'b', ['Orion'])),
                           dialect='sqlite', connection_id='b')
    try:
        connectors = {'a': a, 'b': b}
        assert discover_value_source('Compare unknown and nonexistent', _schema(connectors), connectors) is None
    finally:
        a.close(); b.close()
