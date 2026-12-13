import unittest

from agent.sql_dialect_guard import validate_generated_sql_dialect

class TestDialectGuard(unittest.TestCase):
    def test_mssql_rejects_sqlite_function(self):
        with self.assertRaisesRegex(ValueError, r'strftime'):
            validate_generated_sql_dialect("SELECT strftime('%Y-%m', x) FROM t", 'mssql')
    def test_sqlite_allows_its_function(self):
        validate_generated_sql_dialect("SELECT strftime('%Y-%m', x) FROM t", 'sqlite')
    def test_mssql_native_function(self):
        validate_generated_sql_dialect("SELECT CONVERT(char(7), d, 120) FROM t", 'mssql')
    def test_comments_and_literals_ignored(self):
        validate_generated_sql_dialect("SELECT 'strftime(x)' AS label -- strftime(x)\n FROM t", 'mssql')
    def test_case_insensitive(self):
        with self.assertRaises(ValueError):
            validate_generated_sql_dialect("SELECT STRFTIME('%Y', d) FROM t", 'sqlserver')

if __name__ == '__main__':
    unittest.main()
