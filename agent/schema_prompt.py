"""Compact, dynamically discovered relational schema context for small LLMs."""
from __future__ import annotations

from html import escape
import json
import re

from sqlglot import exp

from agent.sql_identifier_repair import resolve_sql_dialect


def _ident(name: str, dialect: str) -> str:
    return exp.Identifier(this=str(name), quoted=True).sql(dialect=resolve_sql_dialect(dialect))


def _table_ident(table: str, definition: dict, dialect: str) -> str:
    """Emit the verified SQL namespace as separate quoted identifiers."""
    namespace = definition.get("schema")
    name = definition.get("name", table)
    return f"{_ident(namespace, dialect)}.{_ident(name, dialect)}" if namespace else _ident(name, dialect)


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text).lower()))


def _score(name: str, columns: dict, question: str, hints: dict | None = None) -> int:
    """Rank only live schema identifiers, never assume any dataset vocabulary."""
    q = question.lower()
    name_lower = name.lower()
    score = 0
    if re.search(r"(?<!\w)" + re.escape(name_lower) + r"(?!\w)", q):
        score += 30
    q_tokens = _tokens(question)
    score += sum(7 for t in _tokens(name) if len(t) > 2 and t in q_tokens)
    for col in columns:
        if col.lower() in q:
            score += 4
        else:
            score += sum(1 for t in _tokens(col) if len(t) > 2 and t in q_tokens)
    # Optional model-generated descriptions influence retrieval only.
    # They never become columns, join constraints or verified facts.
    for description in (hints or {}).values():
        score += sum(2 for t in _tokens(description) if len(t) > 3 and t in q_tokens)
    return score


def _included_tables(db: dict, question: str, max_tables: int) -> tuple[list[str], bool]:
    tables = db.get("tables") or {}
    all_names = list(tables)
    if len(all_names) <= max_tables:
        return all_names, False
    semantic_tables = ((db.get("semantic_hints") or {}).get("tables") or {})
    ranked = sorted(
        all_names,
        key=lambda t: _score(
            t, tables[t].get("columns", {}), question,
            (semantic_tables.get(t) or {}).get("columns") or {},
        ),
        reverse=True,
    )
    # Reserve a few slots for confirmed FK neighbors so a relevant table is
    # not accidentally provided without its required join table.
    reserve = min(max_tables // 4, 4)
    selected = set(ranked[:max(1, max_tables - reserve)])
    for rel in db.get("relationships", []):
        a, b = rel.get("from_table"), rel.get("to_table")
        if len(selected) >= max_tables:
            break
        if a in selected and b in tables:
            selected.add(b)
        elif b in selected and a in tables:
            selected.add(a)
    for name in ranked:
        if len(selected) >= max_tables:
            break
        selected.add(name)
    return [name for name in all_names if name in selected], True


def format_database_schemas(databases: dict, question: str, max_tables: int = 24) -> str:
    """All names, types, PK/FK relations are taken solely from live inspection."""
    blocks = []
    for database_id, db in databases.items():
        selected, clipped = _included_tables(db, question, max_tables)
        dialect = db.get("dialect", "mysql")
        table_defs = db.get("tables") or {}
        lines = [f'<database_schema id="{escape(str(database_id), quote=True)}" '
                 f'name="{escape(str(db.get("database_name", "")), quote=True)}" '
                 f'dialect="{escape(dialect, quote=True)}">']
        if clipped:
            lines.append("<all_table_names>" + escape(", ".join(table_defs)) + "</all_table_names>")
            lines.append("<note>Detailed columns omitted for some tables due to context budget. Do not guess missing columns.</note>")
        for table in selected:
            namespace = table_defs[table].get("schema")
            physical_name = table_defs[table].get("name", table)
            # Keep the stable, minimal table tag for ordinary identifiers.
            # Extra attributes are needed only when a distinct physical name
            # or a verified namespace must be communicated to the planner.
            # This preserves existing prompt consumers and tests without
            # dropping multi-schema SQL support.
            attributes = [f'name="{escape(str(table), quote=True)}"']
            if namespace or str(physical_name) != str(table):
                attributes.append(
                    f'physical_name="{escape(str(physical_name), quote=True)}"'
                )
                if namespace:
                    attributes.append(f'schema="{escape(str(namespace), quote=True)}"')
            lines.append("<table " + " ".join(attributes) + ">")
            for name, raw in table_defs[table].get("columns", {}).items():
                info = raw if isinstance(raw, dict) else {"type": raw}
                attributes = [f'name="{escape(str(name), quote=True)}"',
                              f'type="{escape(str(info.get("type", "")), quote=True)}"']
                if info.get("pk") or info.get("primary_key"):
                    attributes.append('primary_key="true"')
                lines.append("<column " + " ".join(attributes) + "/>")
            hints = ((db.get("semantic_hints") or {}).get("tables") or {}).get(table, {}).get("columns") or {}
            for column_name, hint in hints.items():
                if column_name not in table_defs[table].get("columns", {}):
                    continue
                lines.append(
                    '<unverified_semantic_hint column="' + escape(str(column_name), quote=True)
                    + '">' + escape(str(hint)) + '</unverified_semantic_hint>'
                )
            lines.append("</table>")
        for rel in db.get("relationships", []):
            a, b = rel.get("from_table"), rel.get("to_table")
            if a not in selected or b not in selected:
                continue
            from_cols = rel.get("from_columns", [])
            to_cols = rel.get("to_columns", [])
            pairs = " AND ".join(
                f"{_table_ident(a, table_defs[a], dialect)}.{_ident(x, dialect)} = "
                f"{_table_ident(b, table_defs[b], dialect)}.{_ident(y, dialect)}"
                for x, y in zip(from_cols, to_cols)
            )
            if pairs:
                lines.append("<foreign_key>" + escape(pairs) + "</foreign_key>")
        lines.append("</database_schema>")
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


def dynamic_few_shots(databases: dict, question: str) -> str:
    """Examples built only from currently discovered tables, types and keys."""
    examples = []
    for database_id, db in databases.items():
        tables = db.get("tables") or {}
        selected, _ = _included_tables(db, question, 24)
        dialect = db.get("dialect", "mysql")
        if not selected:
            continue
        semantic_tables = ((db.get("semantic_hints") or {}).get("tables") or {})
        table = max(selected, key=lambda t: _score(
            t, tables[t].get("columns", {}), question,
            (semantic_tables.get(t) or {}).get("columns") or {},
        ))
        examples.append(
            'Question: How many rows are in the specified table?\n'
            'SQL JSON example: '
            + json.dumps({
                'source': 'sql', 'database_id': str(database_id),
                'sql': f'SELECT COUNT(*) AS row_count FROM {_table_ident(table, tables[table], dialect)}',
                'parameters': [],
            }, ensure_ascii=False)
        )
        for rel in db.get("relationships", []):
            a, b = rel.get("from_table"), rel.get("to_table")
            if a not in tables or b not in tables or a not in selected or b not in selected:
                continue
            pairs = [f'a.{_ident(x, dialect)} = b.{_ident(y, dialect)}' for x, y in zip(
                rel.get("from_columns", []), rel.get("to_columns", []))]
            if not pairs:
                continue
            examples.append(
                'Question: How many joined records are linked by the declared foreign key?\n'
                'SQL JSON example: '
                + json.dumps({
                    'source': 'sql', 'database_id': str(database_id),
                    'sql': (f'SELECT COUNT(*) AS row_count FROM {_table_ident(a, tables[a], dialect)} AS a '
                            f'JOIN {_table_ident(b, tables[b], dialect)} AS b ON {" AND ".join(pairs)}'),
                    'parameters': [],
                }, ensure_ascii=False)
            )
            break
        if len(examples) >= 2:
            break
    return "\n\n".join(examples[:2])
