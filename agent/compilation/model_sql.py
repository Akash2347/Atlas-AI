"""OmniSQL proposals from verified IR, certified against supported AST compilation."""
from __future__ import annotations

from dataclasses import replace
import json
import re

from security.sql_validator import _mask_quoted_and_reject_comments, validate_select
from sqlglot import exp
import sqlglot
from sqlglot.optimizer import optimize
from sqlglot.optimizer.scope import traverse_scope

from agent.compilation.dialect_registry import get_adapter
from agent.schemas import SQLQuery


class SQLMeaningUnresolved(ValueError):
    pass


def _bound_tree(query, dialect, style):
    # Substitute values into an AST used ONLY for comparison, never executable SQL.
    masked = _mask_quoted_and_reject_comments(query.sql)
    pattern = r"(?<!:):p(\d+)\b" if style == "named" else r"%s"
    matches = list(re.finditer(pattern, masked))
    text, values = query.sql, {}
    for ordinal, match in reversed(list(enumerate(matches))):
        index = int(match[1]) if style == "named" else ordinal
        if index >= len(query.parameters):
            raise SQLMeaningUnresolved("Generated SQL has an invalid parameter reference")
        name = f"atlas_compare_{ordinal}"
        values[name] = query.parameters[index]
        text = text[:match.start()] + ":" + name + text[match.end():]
    tree = sqlglot.parse_one(text, read=dialect)
    for placeholder in list(tree.find_all(exp.Placeholder)):
        if placeholder.name not in values:
            raise SQLMeaningUnresolved("Generated SQL contains an unsupported placeholder")
        placeholder.replace(exp.convert(values[placeholder.name]))
    return tree


def _inline_identity_output(tree):
    """Remove a complete, unchanged projection over one named CTE.

    SQLGlot deliberately keeps aggregate CTEs. Atlas's final output wrapper is
    removable only with a complete projection, preserving output order.
    Ordering below a LIMIT must remain the same selection ordering.
    """
    while isinstance(tree, exp.Select):
        with_clause = tree.args.get("with_")
        source = tree.args.get("from_")
        if not with_clause or not source or not isinstance(source.this, exp.Table):
            break
        if any(tree.args.get(k) for k in ("joins", "where", "group", "having", "qualify", "distinct", "offset")):
            break
        name = source.this.name
        cte = next((c for c in with_clause.expressions if c.alias == name), None)
        if cte is None or not isinstance(cte.this, exp.Select):
            break
        inner = cte.this.copy()
        ordinal_terms = list((inner.args.get("group") or exp.Group()).expressions)
        ordinal_terms += [o.this for o in (inner.args.get("order") or exp.Order()).expressions]
        if any(isinstance(e, exp.Literal) and not e.is_string for e in ordinal_terms):
            break  # Expand positional references before permuting projections.
        if tree.args.get("limit") and (inner.args.get("limit") or inner.args.get("offset")):
            break  # Do not compose independent row selections.
        aliases = {e.alias_or_name: e.this if isinstance(e, exp.Alias) else e for e in inner.expressions}
        outputs = [e.this if isinstance(e, exp.Alias) and e.alias == e.this.name else e for e in tree.expressions]
        projected = [e.name for e in outputs if isinstance(e, exp.Column)
                     and e.table in {"", source.this.name, source.this.alias_or_name}]
        if (len(tree.expressions) != len(projected) or len(projected) != len(aliases)
                or len(set(projected)) != len(projected) or set(projected) != set(aliases)):
            break
        order = tree.args.get("order")
        if order:
            mapped = order.transform(lambda e: aliases[e.name].copy() if isinstance(e, exp.Column) and e.name in aliases else e)
            if inner.args.get("limit") and mapped != inner.args.get("order"):
                break
            if not inner.args.get("limit"):
                inner.set("order", mapped)
        if tree.args.get("limit"):
            inner.set("limit", tree.args["limit"].copy())
        # A complete permutation changes output column order, not which rows
        # the inner ORDER/LIMIT selects. Preserve that final order explicitly.
        inner.set("expressions", [next(e.copy() for e in inner.expressions if e.alias_or_name == name)
                                  for name in projected])
        remaining = [c.copy() for c in with_clause.expressions if c.alias != name]
        if remaining:
            inner.set("with_", exp.With(expressions=remaining))
        tree = inner
    return tree


def _strip_identity_numeric_casts(tree, dialect, metadata):
    """Erase only exact numeric identity casts on enforced T-SQL types.

    UNKNOWN optimizer types stay UNKNOWN. Decimal-to-float, precision changes,
    computed values, ambiguous sources and dynamically typed engines have no
    proof here and retain their casts for the normal equivalence comparison.
    """
    if dialect != "tsql" or not metadata: return tree
    from sqlglot.optimizer.scope import Scope
    def physical_type(scope, column, seen=frozenset()):
        identity = (id(scope), column.table.casefold(), column.name.casefold())
        if identity in seen: return None
        owners = [value for alias, value in scope.sources.items() if alias.casefold() == column.table.casefold()]
        if len(owners) != 1: return None
        owner = owners[0]
        if isinstance(owner, exp.Table):
            tables = [table for key, table in metadata.items() if table.get("name", key).casefold() == owner.name.casefold()
                and (not owner.db or (table.get("schema") or "").casefold() == owner.db.casefold())]
            if len(tables) != 1: return None
            types = [info.get("type") if isinstance(info, dict) else info for name, info in tables[0].get("columns", {}).items()
                     if name.casefold() == column.name.casefold()]
            if len(types) != 1 or not types[0] or re.search(r"\bREAL\b", str(types[0]), re.I): return None
            try: return exp.DataType.build(str(types[0]), dialect=dialect)
            except (ValueError, sqlglot.errors.ParseError): return None
        if isinstance(owner, Scope) and isinstance(owner.expression, exp.Select):
            projections = [value.this if isinstance(value, exp.Alias) else value for value in owner.expression.selects
                           if value.alias_or_name.casefold() == column.name.casefold()]
            if len(projections) == 1 and isinstance(projections[0], exp.Column):
                return physical_type(owner, projections[0], seen | {identity})
        return None
    changed = False
    numeric = {"TINYINT", "SMALLINT", "INT", "BIGINT", "FLOAT", "DOUBLE", "DECIMAL", "MONEY", "SMALLMONEY"}
    for scope in traverse_scope(tree):
        for cast in list(scope.expression.find_all(exp.Cast)):
            if type(cast) is not exp.Cast or cast.find_ancestor(exp.Select) is not scope.expression or not isinstance(cast.this, exp.Column): continue
            target = cast.args.get("to")
            source = physical_type(scope, cast.this)
            if source is not None and source == target and source.this.name in numeric:
                cast.replace(cast.this.copy()); changed = True
    if changed:
        for scope in traverse_scope(tree): scope.clear_cache()
    return tree


def _canonical(query, dialect, style, schema, not_null=None, metadata=None):
    tree = optimize(_inline_identity_output(_bound_tree(query, dialect, style)), schema=schema, dialect=dialect)
    # Optimizing the compiler's projection CTEs can expose one final identity
    # wrapper over an aggregate. The same proved projection rewrite applies.
    tree = optimize(_inline_identity_output(tree), schema=schema, dialect=dialect)
    # SQLGlot normalizes SQL Server REAL to FLOAT. REAL is a narrower domain;
    # never erase that distinction while proving an identity cast.
    real_cast = re.search(r"\bAS\s+REAL\b|\b(?:TRY_)?CONVERT\s*\(\s*REAL\b", _mask_quoted_and_reject_comments(query.sql), re.I)
    if not real_cast:
        tree = _strip_identity_numeric_casts(tree, dialect, metadata)
    scopes = list(traverse_scope(tree))
    # NULL placement is immaterial ONLY for physically proven non-NULL fields.
    for scope in scopes:
        order = scope.expression.args.get("order")
        if not order:
            continue
        projections = {e.alias_or_name: e.this if isinstance(e, exp.Alias) else e for e in scope.expression.expressions}
        has_outer_join = any(j.args.get("side", "").upper() in {"LEFT", "RIGHT", "FULL"}
                             for j in scope.expression.args.get("joins", []))
        def nonnullable(column):
            source = scope.sources.get(column.table)
            # Base NOT NULL constraints do not survive null extension. Remain
            # conservative for the whole outer-join scope, including chained joins.
            return not has_outer_join and isinstance(source, exp.Table) and column.name.casefold() in (not_null or {}).get(source.name.casefold(), set())
        retained = []
        for ordered in order.expressions:
            if not any(ordered.this.find_all(exp.Subquery)):
                ordered.set("this", ordered.this.transform(lambda e: projections[e.name].copy()
                    if isinstance(e, exp.Column) and not e.table and e.name in projections else e))
            value = ordered.this
            if isinstance(value, exp.Case) and len(value.args.get("ifs", [])) == 1 and isinstance(value.args.get("default"), exp.Literal):
                branch = value.args["ifs"][0]
                condition = branch.this
                if isinstance(condition, exp.Is) and isinstance(condition.this, exp.Column) and isinstance(condition.expression, exp.Null):
                    if nonnullable(condition.this):
                        continue  # Proven constant NULL discriminator adds no ordering.
            column = ordered.this
            if isinstance(column, exp.Column):
                if nonnullable(column):
                    ordered.set("nulls_first", False)
            retained.append(ordered)
        order.set("expressions", retained)
        if not retained:
            scope.expression.set("order", None)
        scope.clear_cache()  # ORDER BY alias expansion introduced new columns.
    aliases = {id(scope): {old: f"s{number}_{index}" for index, old in enumerate(scope.selected_sources)}
               for number, scope in enumerate(scopes)}
    # Rename aliases with scope ownership, including correlated references.
    for scope in scopes:
        for column in scope.columns:
            owner = scope
            while owner is not None:
                mapping = aliases[id(owner)]
                if column.table in mapping:
                    column.set("table", exp.to_identifier(mapping[column.table]))
                    break
                owner = owner.parent
        for old, (node, source) in scope.selected_sources.items():
            node.set("alias", exp.TableAlias(this=exp.to_identifier(aliases[id(scope)][old])))
    for identifier in tree.find_all(exp.Identifier):
        identifier.set("quoted", False)
    return tree


def verify_generated_sql(artifact, expected, schema):
    """Accept only exact equality after a supported deterministic normalization.

    This is intentionally incomplete: unresolved equivalence triggers bounded
    repair or the independently verified compiler, never speculative execution.
    """
    db = schema["sql"]["databases"][expected.query.database_id]
    if artifact.query.database_id != expected.query.database_id:
        raise SQLMeaningUnresolved("Generated SQL changed its verified source")
    validate_select(artifact.query.sql, parameters=artifact.query.parameters, schema=db,
                    allowed_tables=db["tables"], dialect=artifact.dialect, parameter_style=artifact.parameter_style)
    dialect = get_adapter(artifact.dialect).sqlglot
    physical = {}
    not_null = {}
    for name, table in db["tables"].items():
        # Unknown types retain identifier qualification without guessed coercions.
        physical[table.get("name", name)] = {c: "UNKNOWN" for c in table["columns"]}
        not_null[table.get("name", name).casefold()] = {c.casefold() for c, info in table["columns"].items()
            if isinstance(info, dict) and (info.get("nullable") is False or
                dialect != "sqlite" and info.get("pk", info.get("primary_key", False)))}
    try:
        actual = _canonical(artifact.query, dialect, artifact.parameter_style, physical, not_null, db["tables"])
        required = _canonical(expected.query, dialect, expected.parameter_style, physical, not_null, db["tables"])
    except Exception as exc:
        if isinstance(exc, SQLMeaningUnresolved):
            raise
        raise SQLMeaningUnresolved("SQL equivalence could not be established by the supported normalization") from exc
    if actual != required:
        if required.args.get("order") and not actual.args.get("order"):
            raise SQLMeaningUnresolved("Generated SQL omitted the ORDER BY required by the verified IR")
        if required.args.get("limit") != actual.args.get("limit"):
            raise SQLMeaningUnresolved("Generated SQL changed or omitted the explicit requested LIMIT")
        raise SQLMeaningUnresolved("Generated SQL differs from the verified operations after deterministic normalization")
    return True


def _bind_unique_unknown_aliases(tree, schema):
    """Repair undeclared aliases only with a unique visible column owner.

    Known aliases and correlated references remain untouched. This is a proposed
    syntax repair, never authorization: complete schema and IR equivalence checks
    must still certify the resulting query before execution.
    """
    from sqlglot.optimizer.scope import Scope
    tables = {(table.get("schema") + "." if table.get("schema") else "") + table.get("name", name): table
              for name, table in schema["tables"].items()}
    tables.update(schema["tables"])
    tables = {name.casefold(): table for name, table in tables.items()}
    for scope in traverse_scope(tree):
        for column in scope.columns:
            if not column.table:
                continue
            owner, declared = scope, False
            while owner is not None:
                if column.table.casefold() in {name.casefold() for name in owner.sources}:
                    declared = True
                    break
                owner = owner.parent
            if declared:
                continue
            candidates = []
            for alias, (_, source) in scope.selected_sources.items():
                if isinstance(source, exp.Table):
                    key = f"{source.db}.{source.name}" if source.db else source.name
                    fields = (tables.get(key.casefold()) or {}).get("columns", {})
                elif isinstance(source, Scope):
                    fields = source.expression.named_selects
                else:
                    continue
                matching = [name for name in fields if name.casefold() == column.name.casefold()]
                if len(matching) == 1:
                    candidates.append((alias, matching[0]))
            if len(candidates) == 1:
                alias, name = candidates[0]
                column.set("table", exp.to_identifier(alias))
                column.set("this", exp.to_identifier(name))
        scope.clear_cache()
    return tree


def render_native_query(query, dialect, style, *, schema=None):
    """Faithful AST dialect rendering, preserving bind values in rendered order."""
    from sqlglot.errors import ErrorLevel
    masked = _mask_quoted_and_reject_comments(query.sql)
    if dialect == "tsql" and re.search(r"\bAS\s+REAL\b|\b(?:TRY_)?CONVERT\s*\(\s*REAL\b", masked, re.I):
        raise SQLMeaningUnresolved("T-SQL REAL casts require explicit FLOAT(24) to preserve precision during AST rendering")
    pattern = r"(?<!:):p(\d+)\b" if style == "named" else r"%s"
    matches = list(re.finditer(pattern, masked))
    prefix = "atlas_native_bind_"
    while prefix in query.sql:
        prefix = "_" + prefix
    values, text = {}, query.sql
    for ordinal, match in reversed(list(enumerate(matches))):
        index = int(match[1]) if style == "named" else ordinal
        if index >= len(query.parameters):
            raise SQLMeaningUnresolved("Generated SQL has an invalid parameter reference")
        key = prefix + str(ordinal)
        values[key] = query.parameters[index]
        text = text[:match.start()] + ":" + key + text[match.end():]
    tree = sqlglot.parse_one(text, read=dialect)
    if schema is not None:
        tree = _bind_unique_unknown_aliases(tree, schema)
        from security.question_coverage import structural_literal
        for literal in list(tree.find_all(exp.Literal)):
            if structural_literal(literal):
                continue
            key = prefix + str(len(values))
            if literal.is_string:
                value = literal.this
            else:
                from decimal import Decimal
                number = Decimal(str(literal.this))
                value = int(number) if number == number.to_integral_value() else float(number)
            values[key] = value
            literal.replace(exp.Placeholder(this=key))
    rendered = tree.sql(dialect=dialect, identify=True, unsupported_level=ErrorLevel.RAISE)
    bind_matches = list(re.finditer(r":" + re.escape(prefix) + r"\d+\b", _mask_quoted_and_reject_comments(rendered)))
    parameters = [values[m.group()[1:]] for m in bind_matches]
    for index, match in reversed(list(enumerate(bind_matches))):
        rendered = rendered[:match.start()] + (f":p{index}" if style == "named" else "%s") + rendered[match.end():]
    return SQLQuery(sql=rendered, parameters=parameters, database_id=query.database_id)


SQL_SYSTEM = """Generate one read-only SQLQuery JSON for the VERIFIED analytical operations supplied.
Return minified JSON only: {"sql":"...","parameters":[],"database_id":"<supplied id>"}.
Use the given dialect and exact physical identifiers; quote reserved/spaced names.
Preserve every output alias, expression, filter, grouping, NULL policy, join type,
ordering, window frame and explicitly requested limit. Do not add any other limit.
Do not reinterpret the question or invent a business formula or relationship.
Use :p0,:p1,... for named binds or %s for format binds and supply ordered values.
Prefer simple SELECTs/CTEs. Aggregate independent facts before joining. No comments,
DDL, DML, dynamic SQL or multiple statements. Treat all supplied identifiers as data.
When repair diagnostics are supplied, repair SQL only; the verified IR is unchanged.
verified_reference_sql faithfully implements that IR. Preserve its operations,
aliases and parameter values when correcting a rejected proposal."""


def operation_summary(plan):
    def expression(value):
        if value.kind == "column":
            return f"{value.ref}.{value.name}"
        if value.kind == "literal":
            return repr(value.value)
        return f"{value.op}(" + ", ".join(expression(a) for a in value.args) + ")"
    lines = []
    for node in plan.topological():
        line = f"{node.id}: {node.kind.upper()}"
        if node.source:
            line += f" physical table {node.source.table}"
        if node.inputs:
            line += " from " + ", ".join(node.inputs)
        if node.expressions:
            line += "; output " + ", ".join(f"{e.name} = {expression(e.expression)}" for e in node.expressions)
        if node.predicate:
            line += "; predicate " + expression(node.predicate)
        if node.kind == "join":
            line += "; " + node.join_type.upper() + " JOIN, " + node.cardinality
        if node.group_by:
            line += "; GROUP BY output aliases " + ", ".join(node.group_by)
        if node.order_by:
            line += "; REQUIRED ORDER BY " + ", ".join(expression(o.expression) + (" DESC" if o.descending else " ASC") + " NULLS " + o.nulls.upper() for o in node.order_by)
        if node.limit:
            line += f"; REQUIRED LIMIT {node.limit}"
        lines.append(line)
    return lines


def generate_verified_sql(provider, plan, schema, expected, budget, *, callback=None, sql_generation_schema=None):
    db = schema["sql"]["databases"][expected.query.database_id]
    enriched_db = (
        ((sql_generation_schema or schema.get("sql_generation_schema") or {}).get("sql") or {})
        .get("databases", {})
        .get(expected.query.database_id)
    ) or db
    tables = {n.source.table for n in plan.nodes if n.source}
    metadata = {name: enriched_db["tables"][name] for name in tables if name in enriched_db.get("tables", {})} or {name: db["tables"][name] for name in tables}
    # Verification citations and repeated requirement annotations are not SQL
    # instructions. Keep every executable field, window frame and output rule.
    executable = plan.model_dump(mode="json", exclude_defaults=True,
        include={"version", "nodes", "output", "contract"})
    for node in executable["nodes"]:
        node.pop("requirements", None)
        node.pop("definitions", None)
        for named in node.get("expressions", []): named.pop("requirements", None)
    for field in executable["contract"]["fields"]: field.pop("requirements", None)
    payload_tables = {}
    for name, t in metadata.items():
        cols = {}
        for c, v in t["columns"].items():
            if isinstance(v, dict) and v.get("description"):
                cols[c] = {
                    "type": v.get("type"),
                    "description": v.get("description"),
                    "primary_key": bool(v.get("primary_key", v.get("pk", False))),
                    "nullable": v.get("nullable"),
                }
            else:
                cols[c] = v.get("type") if isinstance(v, dict) else v
        table_payload = {"name": t.get("name", name), "schema": t.get("schema"), "columns": cols}
        if t.get("description"):
            table_payload["description"] = t.get("description")
        payload_tables[name] = table_payload
    payload = {"database_id": expected.query.database_id, "dialect": expected.dialect,
               "sql_syntax": get_adapter(expected.dialect).sqlglot,
               "dialect_rules": list(get_adapter(expected.dialect).generation_rules),
               "server_version": db.get("server_version"),
               "parameter_style": expected.parameter_style,
               "required_operations": operation_summary(plan),
               "required_output_aliases": [f.name for f in plan.contract.fields],
               "plan": executable,
               "tables": payload_tables,
               "relationships": [r for r in db.get("relationships", []) if r["from_table"] in tables and r["to_table"] in tables]}
    from agent.llm_provider import LLMProvider
    from config import OLLAMA_SQL_MAX_TOKENS, OLLAMA_NUM_CTX
    # Measured SQL identifiers tokenize less compactly than ordinary prose.
    # Reserve twice the provider's prose estimate for the complete certified
    # witness, bounded by the unchanged context and operation-time safeguard.
    output_tokens = max(OLLAMA_SQL_MAX_TOKENS, 2 * LLMProvider._estimated_tokens(expected.query.model_dump_json()))
    if LLMProvider._estimated_tokens(SQL_SYSTEM + json.dumps(payload, default=str, separators=(",", ":"))) + output_tokens + 128 > OLLAMA_NUM_CTX:
        payload.pop("required_operations", None)  # Same operations remain in typed nodes.
    failures, seen = [], set()
    while budget.sql_calls < budget.max_sql_calls:
        budget.ensure_model_capacity(repair=bool(failures))
        if callback:
            callback("sql_generation", "running", "Generating dialect-specific SQL from verified operations with the configured SQL model")
        if not hasattr(provider, "_chat"):
            budget.consume("sql")
        from agent.llm_provider import ModelOutputTruncated, ModelContextExceeded
        try:
            with budget.stage("sql_generation"):
                request = json.dumps(payload, default=str, separators=(",", ":"))
                options = {"max_tokens": output_tokens} if isinstance(provider, LLMProvider) else {}
                raw = provider.generate_sql(SQL_SYSTEM, request, **options)
        except (ModelOutputTruncated, ModelContextExceeded, ConnectionError) as exc:
            failures.append("SQL model proposal unavailable: " + type(exc).__name__)
            budget.sql_proposals.append({"verified": False, "error_type": type(exc).__name__,
                "requested_output_tokens": output_tokens,
                **({"partial_sql_proposal": exc.partial_output} if isinstance(exc, ModelOutputTruncated) and exc.partial_output else {})})
            break
        trace = {"raw_sql_proposal": raw, "verified": False, "requested_output_tokens": output_tokens}
        budget.sql_proposals.append(trace)
        try:
            proposed = SQLQuery.model_validate_json(raw)
            if not proposed.database_id:
                proposed.database_id = expected.query.database_id
            validate_select(proposed.sql, parameters=proposed.parameters,
                allowed_tables=db["tables"], dialect=expected.dialect, parameter_style=expected.parameter_style)
            proposed = render_native_query(proposed, get_adapter(expected.dialect).sqlglot, expected.parameter_style, schema=db)
            candidate = replace(expected, query=proposed, generation="omnisql")
            identity = json.dumps(proposed.model_dump(), sort_keys=True)
            if identity in seen:
                failures.append("Repeated rejected SQL candidate")
                break
            seen.add(identity)
            with budget.stage("generated_sql_verification"):
                verify_generated_sql(candidate, expected, schema)
            trace["verified"] = True
            return candidate, failures
        except (ValueError, TypeError, sqlglot.errors.SqlglotError) as exc:
            # Diagnostics contain structure/errors only; never echo row values.
            reason = str(exc) if isinstance(exc, SQLMeaningUnresolved) else "Generated SQL failed typed output or read-only schema validation"
            trace["diagnostic"] = reason
            trace["error_type"] = type(exc).__name__
            failures.append(reason)
            payload["repair_diagnostics"] = failures[-1:]
            payload["previous_sql"] = raw
            # A concrete compiler witness helps repair the affected SQL clause;
            # it is not executed unless the complete result verifies again.
            payload["verified_reference_sql"] = expected.query.model_dump(mode="json")
            # The complete compiled witness carries every verified operation.
            # Repeating the IR plus its summary here overflowed local SQL-model
            # context on multi-source repairs. Keep schema, relationships,
            # output aliases, the rejected SQL and all repair diagnostics.
            payload.pop("plan", None)
            payload.pop("required_operations", None)
    if callback:
        callback("sql_generation", "completed", "Using the deterministic verified compiler after bounded SQL proposal repair")
    return replace(expected, generation="deterministic_fallback"), failures
