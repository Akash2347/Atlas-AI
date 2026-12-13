"""Runs after installing requirements.txt (sqlglot is mandatory in production)."""
import pytest

pytest.importorskip('sqlglot')

from security.sql_validator import validate_select


SCHEMA = {
    "tables": {
        "arbitrary_alpha": {"columns": {"key": "int", "measure": "decimal"}},
        "arbitrary_beta": {"columns": {"id": "int", "related": "int"}},
    }
}


def test_sql_join_select_and_parameters():
    sql = ("SELECT SUM(a.`measure`) FROM `arbitrary_alpha` AS a "
           "JOIN `arbitrary_beta` AS b ON a.`key` = b.`related` "
           "WHERE b.`id` = %s")
    assert validate_select(sql, schema=SCHEMA, parameters=['25']) == sql


@pytest.mark.parametrize('sql', [
    'DELETE FROM arbitrary_alpha',
    'SELECT * FROM arbitrary_alpha; DELETE FROM arbitrary_alpha',
    'SELECT * FROM not_a_real_table',
    'SELECT a.missing FROM arbitrary_alpha a',
    'SELECT * FROM arbitrary_alpha INTO OUTFILE "/tmp/evil"',
    'SELECT * FROM arbitrary_alpha FOR UPDATE',
    'SELECT SLEEP(12) FROM arbitrary_alpha',
    'SELECT * FROM arbitrary_alpha -- comment',
    'SELECT * FROM elsewhere.arbitrary_alpha',
])
def test_sql_blocks_invalid_or_unsafe_query(sql):
    with pytest.raises(ValueError):
        validate_select(sql, schema=SCHEMA, parameters=[])


def test_sql_never_counts_placeholder_inside_string():
    assert validate_select(
        "SELECT * FROM arbitrary_alpha WHERE `key` = %s AND 'hello %s' = 'hello %s'",
        schema=SCHEMA, parameters=[4]
    )
    with pytest.raises(ValueError):
        validate_select('SELECT * FROM arbitrary_alpha WHERE `key` = %s',
                        schema=SCHEMA, parameters=[])
