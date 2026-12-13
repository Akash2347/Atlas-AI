"""Remove ordinary LLM-generated SQL comments without changing SQL literals.

This is *not* a SQL security validator. The existing SQL read-only/schema/
parameter validators must run after this normalization. Executable MySQL
comments and optimizer hints are rejected rather than silently changed.
"""
from __future__ import annotations

import re

_DOLLAR_TAG = re.compile(r"\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$")


def strip_sql_comments(sql: str) -> str:
    """Strip ordinary -- and /* */ comments, preserving quoted content.

    Fail closed on malformed quotations, unterminated comments, or executable
    comment forms. Replacing a comment with whitespace avoids merging tokens.
    """
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Generated SQL is empty")

    result: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        # SQL string and quoted identifiers: preserve their contents verbatim.
        if ch in ("'", '"', '`', '['):
            closing = ']' if ch == '[' else ch
            start = i
            i += 1
            while i < n:
                if ch == "'" and sql[i] == '\\' and i + 1 < n:
                    i += 2  # Some engines permit backslash escapes.
                    continue
                if sql[i] == closing:
                    if i + 1 < n and sql[i + 1] == closing:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            else:
                raise ValueError("Unterminated SQL string or identifier")
            result.append(sql[start:i])
            continue

        # PostgreSQL-style dollar-quoted strings are opaque.
        if ch == '$':
            tag = _DOLLAR_TAG.match(sql, i)
            if tag:
                delimiter = tag.group(0)
                end = sql.find(delimiter, tag.end())
                if end < 0:
                    raise ValueError("Unterminated dollar-quoted SQL string")
                result.append(sql[i:end + len(delimiter)])
                i = end + len(delimiter)
                continue

        if sql.startswith('--', i):
            end = sql.find('\n', i + 2)
            if end == -1:
                result.append(' ')
                break
            result.append(' ' + sql[end])
            i = end + 1
            continue

        if sql.startswith('/*', i):
            if sql.startswith(('/*!', '/*+'), i):
                raise ValueError("Executable SQL comments and optimizer hints are not allowed")
            depth = 1
            i += 2
            while i < n and depth:
                if sql.startswith('/*', i):
                    depth += 1
                    i += 2
                elif sql.startswith('*/', i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth:
                raise ValueError("Unterminated SQL block comment")
            result.append(' ')
            continue

        # Do not guess whether # is a comment or a SQL Server identifier.
        # The existing security validator will reject unsafe/unrecognized use.
        result.append(ch)
        i += 1

    return ''.join(result).strip()
