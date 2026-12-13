from security.sql_parameterizer import parameterize_sql


def test_equality_filter():
    sql, params = parameterize_sql("SELECT SUM(qty) FROM t WHERE category = 'example'")
    assert 'category = %s' in sql
    assert params == ['example']


def test_in_filter_keeps_bind_order():
    sql, params = parameterize_sql(
        "SELECT * FROM t WHERE category IN ('alpha', 'beta') AND location = 'gamma'"
    )
    assert sql.count('%s') == 3
    assert params == ['alpha', 'beta', 'gamma']


def test_function_format_literal_not_bound():
    sql, params = parameterize_sql("SELECT DATE_FORMAT(created_at, '%Y-%m') FROM t")
    assert '%Y-%m' in sql
    assert params == []


def test_existing_binds_untouched():
    source = "SELECT * FROM t WHERE category = %s"
    sql, params = parameterize_sql(source, ['alpha'])
    assert sql == source
    assert params == ['alpha']


def test_nonfilter_labels_preserved():
    sql, params = parameterize_sql(
        "SELECT CASE WHEN qty > 0 THEN 'positive' ELSE 'other' END AS label FROM t"
    )
    assert "'positive'" in sql
    assert "'other'" in sql
    assert params == []

def test_repaired_sql_with_stale_parameters():
    sql = (
        "SELECT COUNT(*) FROM sales "
        "WHERE Model IN ('samsung', 'nokia')"
    )

    processed_sql, params = parameterize_sql(
        sql,
        ["old_value_1", "old_value_2"],
        dialect="mysql",
        parameter_style="named",
    )

    assert "IN (:p0, :p1)" in processed_sql
    assert params == ["samsung", "nokia"]
    assert "'samsung'" not in processed_sql
    assert "'nokia'" not in processed_sql
