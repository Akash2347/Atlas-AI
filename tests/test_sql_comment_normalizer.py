import unittest

from agent.sql_comment_normalizer import strip_sql_comments


class TestSqlCommentNormalizer(unittest.TestCase):
    def test_line_comment(self):
        self.assertEqual(strip_sql_comments('SELECT 1 -- explanation\n FROM t'), 'SELECT 1  \n FROM t')

    def test_block_comment(self):
        self.assertEqual(strip_sql_comments('SELECT/* note */1'), 'SELECT 1')

    def test_quoted_markers_unchanged(self):
        sql = "SELECT '--literal' AS a, '/*literal*/' AS b, [a--b] FROM [t]"
        self.assertEqual(strip_sql_comments(sql), sql)

    def test_dollar_quotes_unchanged(self):
        sql = 'SELECT $$--literal /*x*/$$'
        self.assertEqual(strip_sql_comments(sql), sql)

    def test_nested_block_comments(self):
        self.assertEqual(strip_sql_comments('SELECT /* outer /* inner */ end */ 1'), 'SELECT   1')

    def test_multiple_statements_remain_multiple(self):
        self.assertRegex(strip_sql_comments('SELECT 1; /* note */ DROP TABLE t'), r';\s+DROP TABLE')

    def test_executable_comment_rejected(self):
        for comment in ('/*!50000 UNION SELECT 1 */', '/*+ INDEX(x) */'):
            with self.assertRaises(ValueError):
                strip_sql_comments('SELECT 1 ' + comment)

    def test_unterminated_block_rejected(self):
        with self.assertRaises(ValueError):
            strip_sql_comments('SELECT 1 /*')

    def test_unterminated_string_rejected(self):
        with self.assertRaises(ValueError):
            strip_sql_comments("SELECT 'broken")

    def test_hash_unchanged(self):
        self.assertEqual(strip_sql_comments('SELECT * FROM #temp'), 'SELECT * FROM #temp')


if __name__ == '__main__':
    unittest.main()
