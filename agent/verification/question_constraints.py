"""Conservative executable checks for explicit values and declared metric formulas.

These checks cover recognized syntax, not arbitrary natural-language equivalence.
They add no predicates, business definitions or calculations to a proposed plan.
"""
import calendar
from copy import deepcopy
from dataclasses import replace
import datetime as dt
from decimal import Decimal
import hashlib
import json
import re

from agent.reasoning.graph_builder import ancestors, column_identity
from agent.verification.constraint_registry import Diagnostic, Status


def _words(value):
    from agent.reasoning.deterministic_planner import words
    return tuple(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words(value))


def metric_label_matches(labels, text):
    """Match exact terms or the same explicit -ing/-ed verb stem only."""
    requested = set(_words(text))
    if labels.intersection(requested):
        return True
    for left in labels:
        for right in requested:
            for noun, participle in ((left, right), (right, left)):
                if noun.endswith("ing") and participle.endswith("ed") and len(noun[:-3]) >= 3 and noun[:-3] == participle[:-2]:
                    return True
    return False


def _token(value):
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return "number", str(Decimal(str(value)).normalize())
    return type(value).__name__, json.dumps(value, sort_keys=True)


def _atoms(expression, plan, *, necessary=True, negate=False, identity_fn=None):
    if expression is None:
        return set()
    if expression.op == "not":
        return _atoms(expression.args[0], plan, necessary=necessary, negate=not negate, identity_fn=identity_fn)
    if expression.op in {"and", "or"}:
        children = [_atoms(arg, plan, necessary=necessary, negate=negate, identity_fn=identity_fn) for arg in expression.args]
        intersection = necessary and ((expression.op == "or") != negate)
        return set.intersection(*children) if intersection and children else set.union(set(), *children)
    if expression.op not in {"eq", "ne", "gt", "ge", "lt", "le"} or len(expression.args) != 2:
        return set()
    left, right = expression.args
    operator = expression.op
    if left.kind == "literal":
        left, right = right, left
        operator = {"gt": "lt", "ge": "le", "lt": "gt", "le": "ge"}.get(operator, operator)
    if right.kind != "literal":
        return set()
    if negate:
        operator = {"eq": "ne", "ne": "eq", "gt": "le", "ge": "lt", "lt": "ge", "le": "gt"}[operator]
    identity = identity_fn(left) if identity_fn else column_identity(plan, left.ref, left.name) if left.kind == "column" else None
    return {(operator, _token(right.value), identity)}


def _predicate_facts(ctx, *, atoms=None):
    atomize = atoms or (lambda expression, necessary=True: _atoms(expression, ctx.plan, necessary=necessary))
    reachable = ancestors(ctx.plan, ctx.plan.output)
    inherited, present = {}, set()
    for node in ctx.plan.topological():
        facts = set()
        if node.inputs:
            if node.kind == "join":
                sides = [node.inputs[0]] if node.join_type in {"left", "semi", "anti"} else [node.inputs[1]] if node.join_type == "right" else node.inputs if node.join_type == "inner" else []
            else:
                sides = node.inputs
            facts = set.union(set(), *(inherited[dep] for dep in sides))
        if node.predicate:
            if node.id in reachable:
                present |= atomize(node.predicate, necessary=False)
            if node.kind != "join" or node.join_type == "inner":
                facts |= atomize(node.predicate)
        inherited[node.id] = facts
    return inherited[ctx.plan.output], present


COMPARISONS = {"above": "gt", "over": "gt", "greater than": "gt", "more than": "gt",
    "below": "lt", "under": "lt", "less than": "lt", "at least": "ge", "at most": "le",
    "equal to": "eq", "exactly": "eq", ">": "gt", ">=": "ge", "<": "lt", "<=": "le", "=": "eq"}
from agent.reasoning.quantitative_semantics import NUMBER, decimal_value, request_now
_COMPARISON = re.compile(r"(?:(\bnot)\s+)?(" + "|".join((r"\b" + re.escape(v) + r"\b") if v[0].isalpha() else re.escape(v)
    for v in sorted(COMPARISONS, key=len, reverse=True)) + r")\s*(" + NUMBER + r")", re.I)


def _numeric_facts(question):
    for match in _COMPARISON.finditer(question):
        if re.match(r"\s*(?:seconds?|minutes?|hours?|days?|weeks?)\b", question[match.end():], re.I):
            continue  # Typed elapsed-duration coverage compares compatible units.
        if re.match(r"(?:[,.]\d|[eE][+-]?\d)", question[match.end():]):
            continue  # An unsupported numeric notation must not become a partial literal.
        operator = COMPARISONS[match[2].casefold()]
        if match[1]:
            operator = {"gt": "le", "lt": "ge", "ge": "lt", "le": "gt", "eq": "ne"}[operator]
        value = decimal_value(match[3])
        if re.match(r"\s*(?:%|percent\b)", question[match.end():], re.I):
            value /= 100
        yield match, operator, _token(value)


def requested_calendar_grain(question):
    """Only an explicit, single calendar breakdown; fiscal semantics stay unresolved."""
    if re.search(r"\b(?:fiscal|financial)\b", question, re.I):
        return None
    units = set()
    for unit, adverb in (("day", "daily"), ("week", "weekly"), ("month", "monthly"),
                         ("quarter", "quarterly"), ("year", "yearly|annual")):
        if re.search(r"\b(?:" + adverb + r")\b|\b(?:by|per|for each)\s+" + unit + r"\b", question, re.I):
            units.add(unit)
    return next(iter(units)) if len(units) == 1 else None


def raw_calendar_groups(ctx):
    unit = requested_calendar_grain(ctx.question)
    if unit is None:
        return
    reachable = ancestors(ctx.plan, ctx.plan.output)
    for node in ctx.plan.nodes:
        if node.id not in reachable or node.kind != "aggregate":
            continue
        raw = []
        for named in node.expressions:
            value = named.expression
            if named.name not in node.group_by or value.kind != "column":
                continue
            identity = column_identity(ctx.plan, value.ref, value.name)
            field = ctx.shapes.get(value.ref)
            if (identity and field and value.name in field.fields and field.fields[value.name].dtype in {"date", "datetime"}
                    and not (unit == "day" and field.fields[value.name].dtype == "date")):
                raw.append(named)
        # More than one date dimension needs a binding decision, not a guess.
        for named in raw:
            yield node, named, unit, len(raw) == 1


def calendar_period_equalities(ctx):
    """Locate single-date substitutions for explicitly requested month/year periods.

    Return the existing expression and a safe rewrite unit only when its supplied
    literal is an exact requested calendar boundary. Never round a model date.
    """
    periods = re.findall(r"\b(this|current|previous|last)\s+(month|year)s?\b", ctx.question, re.I)
    units = {unit.casefold() for _, unit in periods}
    months = "|".join(re.escape(name) for name in [*calendar.month_name, *calendar.month_abbr] if name)
    date_text = r"(?:\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?|(?:" + months + r")\s+\d{1,2}|\d{1,2}\s+(?:" + months + r"))\b"
    explicit_date = re.search(r"\b(?:on|dated|as of)\s+[\"']?" + date_text, ctx.question, re.I)
    specific_day = re.search(r"\b(?:first|last|specific|exact|single)\s+day\b|\bday\s+\d{1,2}\b", ctx.question, re.I)
    if len(units) != 1 or explicit_date or specific_day:
        return
    unit = next(iter(units))
    now = request_now().date()
    current = now.replace(day=1, **({"month": 1} if unit == "year" else {}))
    previous = (current - dt.timedelta(days=1)).replace(day=1, **({"month": 1} if unit == "year" else {}))
    allowed = {current if relation.casefold() in {"this", "current"} else previous for relation, _ in periods}
    fiscal = any(re.search(r"\b(?:fiscal|financial)\s+(?:calendar|period|month|year)\b", text, re.I)
                 for text in [ctx.question, *(ctx.schema.get("verified_definitions") or {}).values()])
    indexed = {node.id: node for node in ctx.plan.nodes}
    reachable = ancestors(ctx.plan, ctx.plan.output)
    for node in ctx.plan.nodes:
        if node.id not in reachable or not node.predicate:
            continue
        for expression in node.predicate.walk():
            if expression.op != "eq" or len(expression.args) != 2:
                continue
            for index in (0, 1):
                column, constant = expression.args[index], expression.args[1 - index]
                if column.kind != "column" or constant.kind != "literal" or not isinstance(constant.value, str) or constant.value in ctx.question:
                    continue
                identity = column_identity(ctx.plan, column.ref, column.name)
                original = indexed.get(identity[0]) if identity else None
                info = ctx.shapes.get(column.ref).fields.get(column.name) if column.ref in ctx.shapes else None
                if not original or original.kind != "source" or not info or info.dtype not in {"date", "datetime"}:
                    continue
                try:
                    value = dt.date.fromisoformat(constant.value)
                    date_only = True
                except ValueError:
                    try:
                        value = dt.datetime.fromisoformat(constant.value).date()
                        date_only = False
                    except ValueError:
                        continue
                status = Status.UNRESOLVED if fiscal else Status.INVALID
                reason = ("The requested business calendar is not established" if fiscal else
                          "A calendar-period request is filtered to one raw date")
                diagnostic = Diagnostic(constraint="time_window", node=node.id, status=status, reason=reason,
                    category="USER_AMBIGUITY" if fiscal else "IR_VALIDATION_FAILURE",
                    evidence=[f"Calendar unit: {unit}", f"Supplied boundary: {constant.value}",
                              "Requested boundaries: " + ", ".join(sorted(value.isoformat() for value in allowed))],
                    repair="Use the established period calendar and a full-period predicate; do not substitute one raw calendar date")
                yield node, expression, index, unit, date_only and value in allowed and not fiscal, diagnostic


def verify_time_context(ctx):
    """Catch omitted relative periods before paying for SQL generation."""
    recent = re.search(r"\b(?:last|past|previous)\s+(?:(?:\d+|one|two|three|four|six|twelve)\s+)?(?:days?|weeks?|months?|years?)\b", ctx.question, re.I)
    if not recent:
        return
    for *_, diagnostic in calendar_period_equalities(ctx):
        yield diagnostic
    reachable = ancestors(ctx.plan, ctx.plan.output)
    operations = [n for n in ctx.plan.nodes if n.id in reachable]
    def dated(value):
        shape = ctx.shapes.get(value.ref)
        return value.kind == "column" and shape and value.name in shape.fields and shape.fields[value.name].dtype in {"date", "datetime"}
    date_predicates = [e for node in operations if node.predicate for e in node.predicate.walk()
        if e.op in {"eq", "ne", "lt", "le", "gt", "ge"} and any(dated(v) for v in e.walk())]
    date_windows = [e for node in operations for named in node.expressions for e in named.expression.walk()
        if e.kind == "window" and e.op in {"lag", "lead"} and any(dated(v) for order in e.order_by for v in order.expression.walk())]
    if not date_predicates and not date_windows:
        yield Diagnostic(constraint="time_window", status=Status.INVALID,
            reason="The requested relative-time analysis has no executable date condition or date-ordered comparison",
            repair="Preserve the requested periods in typed date predicates or a date-ordered comparison; a measure alias alone does not establish a period")
        return
    current_and_previous = (re.search(r"\b(?:this|current)\s+month", ctx.question, re.I)
        and re.search(r"\b(?:previous|last)\s+month", ctx.question, re.I))
    if not current_and_previous or date_windows:
        return
    now = request_now()
    current = now.date().replace(day=1)
    previous = (current - dt.timedelta(days=1)).replace(day=1)
    lower = []
    for expression in date_predicates:
        if len(expression.args) != 2:
            continue
        left, right = expression.args
        period_value = (left.kind == "date" and left.op == "date_trunc" and any(dated(arg) for arg in left.args))
        if (dated(left) or period_value) and right.kind == "literal" and expression.op in {"ge", "gt", "eq"}:
            try:
                lower.append(dt.date.fromisoformat(str(right.value)[:10]))
            except ValueError:
                continue
    if lower and min(lower) >= current:
        yield Diagnostic(constraint="time_window", status=Status.INVALID,
            reason="The comparison requests both current and previous months, but every represented date range starts in the current month or later",
            evidence=[f"Previous calendar month starts {previous.isoformat()}"],
            repair="Represent both requested months in the executable comparison; do not return only the current-month metric")


def explicit_filter_values(question: str, schema: dict) -> list[tuple[str, str | None, tuple[int, int]]]:
    """Extract unbound user literals; physical identifiers are not filter values."""
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.deterministic_planner import source_aliases
    identifiers = set()
    for source, metadata in source_catalog(schema):
        identifiers.update(source_aliases(source, metadata))
        identifiers.update(_words(name) for name in metadata.get("columns", {}))
    identifiers = {_words(" ".join(words)) for words in identifiers if words}
    months = {name.casefold() for name in list(calendar.month_name) + list(calendar.month_abbr) if name}
    values = []
    for match in re.finditer(r"(?<!\w)([\"'])([^\r\n]*?)\1(?!\w)", question):
        value = match[2]
        context = re.search(r"(?:[=!<>]=?|\b(?:in|at|within|is|equals?|named|called|contains|excluding))\s*$", question[:match.start()], re.I)
        if context and value and _words(value) not in identifiers and not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
            operator = "eq" if context[0].strip().casefold() in {"in", "at", "within"} else None
            if operator and re.search(r"\bnot\s+$", question[:context.start()], re.I): operator = "ne"
            values.append((value, operator, match.span(2)))
    scope = re.compile(r"\b(?:in|at|within)\s+(?:the\s+)?([^\W\d_][\w' -]*?)(?=\s+(?:with|where|having|whose|that|and|or|but|based|ordered|sorted)\b|[?.;]|$)", re.I)
    skip = {"each", "every", "all", "any", "a", "an", "last", "previous", "this", "current", "next", "recent",
            "ascending", "descending", "chronological", "reverse", "order", "database", "data", "table", "sheet", "file", "json", "csv", "excel", "percent", "percentage"}
    for match in scope.finditer(question):
        if any(comparison.start() <= match.start() < comparison.end() for comparison, _, _ in _numeric_facts(question)):
            continue  # A numeric comparison phrase is not a categorical value.
        value = match[1].strip()
        words = _words(value)
        if not words or words in identifiers or words[0] in skip or words[0] in months:
            continue
        if any(len(identifier) < len(words) and words[:len(identifier)] == identifier for identifier in identifiers):
            continue  # A column/value phrase needs its own typed binding.
        negated = bool(re.search(r"\bnot\s+$", question[:match.start()], re.I))
        values.append((value, "ne" if negated else "eq", match.span(1)))
    return values


def question_filter_hints(question, schema):
    hints = [{"operator": operator, "value": value, "text": question[span[0]:span[1]], "column_binding": "unresolved"}
             for value, operator, span in explicit_filter_values(question, schema)]
    hints += [{"operator": operator, "value": float(Decimal(token[1])) if Decimal(token[1]) % 1 else int(Decimal(token[1])),
               "text": match[0], "column_binding": "unresolved"} for match, operator, token in _numeric_facts(question)]
    return hints


def verify_question_constraints(ctx):
    guaranteed, present = _predicate_facts(ctx)
    question = ctx.question
    if not question:
        return
    from agent.verification.temporal_verifier import verify_recorded_period_policy
    yield from verify_recorded_period_policy(ctx)
    from agent.verification.relative_means import verify_relative_means
    yield from verify_relative_means(ctx)
    from agent.verification.calendar_comparison import verify_calendar_comparison
    yield from verify_calendar_comparison(ctx)
    yield from verify_time_context(ctx)
    unit = requested_calendar_grain(question)
    if unit:
        indexed = {n.id: n for n in ctx.plan.nodes}
        grouped = False
        for node in ctx.plan.nodes:
            if node.kind != "aggregate" or node.id not in ancestors(ctx.plan, ctx.plan.output):
                continue
            parts = {}
            for named in node.expressions:
                if named.name not in node.group_by:
                    continue
                value = named.expression
                if value.kind == "column":
                    info = ctx.shapes.get(value.ref)
                    grouped |= unit == "day" and bool(info and value.name in info.fields and info.fields[value.name].dtype == "date")
                    identity = column_identity(ctx.plan, value.ref, value.name)
                    owner = indexed.get(identity[0]) if identity else None
                    value = next((e.expression for e in owner.expressions if e.name == identity[1]), value) if owner else value
                grouped |= value.kind == "date" and value.op == "date_trunc" and value.unit == unit
                grouped |= unit == "year" and value.kind == "date" and value.op == "date_part" and value.unit == "year"
                if value.kind == "date" and value.op == "date_part" and len(value.args) == 1:
                    operand = value.args[0]
                    identity = column_identity(ctx.plan, operand.ref, operand.name) if operand.kind == "column" else operand.model_dump_json()
                    parts.setdefault(identity, set()).add(value.unit)
            required = {"month": {"year", "month"}, "quarter": {"year", "quarter"}, "day": {"year", "month", "day"}}.get(unit)
            grouped |= bool(required and any(required <= values for values in parts.values()))
        if not grouped:
            yield Diagnostic(constraint="time_window", status=Status.INVALID,
                reason=f"The requested calendar {unit} breakdown is absent from the executable grouping",
                repair="Preserve the requested full calendar period in the aggregation; an entity grouping or a period name alone is insufficient")
    for node, named, unit, _ in raw_calendar_groups(ctx):
        yield Diagnostic(constraint="time_window", node=node.id, status=Status.INVALID,
            reason=f"Requested {unit} grouping still uses an individual date/time value",
            evidence=[f"Grouping field: {named.name}"],
            repair=f"Use the explicit calendar {unit} grain, preserving year boundaries and the requested measures")
    # Conjunctive record filters must hold on the preserved output side, rather
    # than merely appearing under OR or on an optional outer-join branch.
    row_scope = bool(re.match(r"\s*(?:find|show|list|count|how many)\b", question, re.I)) and not re.search(r"\bor\b", question, re.I)
    facts = guaranteed if row_scope else present
    values = explicit_filter_values(question, ctx.schema)
    for value, operator, span in values:
        if not any(token == _token(value) and (operator is None or op == operator) for op, token, _ in facts):
            yield Diagnostic(constraint="question_values", status=Status.INVALID,
                reason="An explicit user-question filter value is absent from the executable conditions",
                evidence=[f"Question character span {span[0]}:{span[1]}",
                          "Required user-supplied literal: " + json.dumps(value)],
                repair="Preserve this explicit value in a schema-grounded predicate; clarify its binding if it is materially ambiguous")
    for match, operator, token in _numeric_facts(question):
        if not any(op == operator and value == token for op, value, _ in facts):
            yield Diagnostic(constraint="question_values", status=Status.INVALID,
                reason="An explicit numeric comparison is absent or changed in the executable conditions",
                evidence=[f"Question character span {match.start()}:{match.end()}",
                          f"Required comparison: {operator} {match[3]}"],
                repair="Preserve the requested comparison operator and value in a typed predicate")
    yield from _verify_aggregate_definitions(ctx, present)
    from agent.verification.entity_grain import entity_mean_targets, verify_entity_grain
    targets = entity_mean_targets(ctx.schema, question)
    if targets:
        for node in ctx.plan.nodes:
            if node.id not in ancestors(ctx.plan, ctx.plan.output): continue
            if node.group_by: continue  # Per-entity averages are not the scalar benchmark.
            for named in node.expressions:
                value = named.expression
                if value.kind != "aggregate" or value.op != "avg" or len(value.args) != 1 or value.args[0].kind != "column":
                    continue
                operand = value.args[0]
                if list(verify_entity_grain(replace(ctx, plan=ctx.plan.model_copy(update={"output": operand.ref})), targets)):
                    yield Diagnostic(constraint="entity_mean", status=Status.INVALID, node=node.id,
                        reason="The requested average of entity-level measures consumes a different grain",
                        repair="Calculate one measure per complete inspected entity key, then average that series; do not average one global total")


def metric_unit_dimensions(unit):
    if unit is None: return None
    if not isinstance(unit, str): raise ValueError("Inspected units must be strings")
    if unit in {"", "ratio"}: return {}
    result, sign = {}, 1
    for term in re.split(r"([*/])", unit):
        if term in {"*", "/"}: sign = 1 if term == "*" else -1
        elif term.strip() and term.strip() != "1":
            if not re.fullmatch(r"[\w]+", term.strip()): raise ValueError("Unsupported compound unit notation")
            result[term.strip()] = result.get(term.strip(), 0) + sign
    return {key: power for key, power in result.items() if power}


def metric_resolution_evidence(question, schema, failures=None):
    """Bind source-authored equations and exact measures; never infer business identities."""
    import sqlglot
    from sqlglot import exp
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.analytical_ir import Expression, col
    from agent.verification.plan_verifier import type_family
    catalog = sorted(source_catalog(schema), key=lambda item: item[0].model_dump_json())
    sources = {f"s{i}": (source, metadata) for i, (source, metadata) in enumerate(catalog)}
    declarations = [(key, text, "registered", None, None)
                    for key, text in (schema.get("verified_definitions") or {}).items()]
    if schema.get("allow_inferred_metrics") is True:
        declarations += [(key, text, "inferred", None, None)
                         for key, text in list((schema.get("inferred_definitions") or {}).items())[:8]]
    for ref, (source, metadata) in sources.items():
        if isinstance(metadata.get("description"), str):
            declarations.append((ref, metadata["description"], "source_metadata", ref, None))
        for name, info in metadata.get("columns", {}).items():
            if not isinstance(info, dict): continue
            if set(_words(name)) <= set(_words(question)):
                declarations.append((f"{ref}.{name}", name, "physical_measure", ref, name))
            description = info.get("description")
            for alias in info.get("aliases", [])[:32] if isinstance(info.get("aliases"), list) else []:
                if isinstance(alias, str) and alias.strip():
                    declarations.append((f"{ref}.{name}.alias", alias.strip(), "source_metadata", ref, name))
            if isinstance(description, str) and description.strip():
                declarations.append((f"{ref}.{name}", description.strip(), "source_metadata", ref, name))
            if isinstance(info.get("computed"), dict) and isinstance(info["computed"].get("sqltext"), str):
                declarations.append((f"{ref}.{name}", name + " = " + info["computed"]["sqltext"], "source_metadata", ref, name))
    # Explicit equations are evidence; a model's proposed equation is never added here.
    for match in re.finditer(r"(?:^|[;\n])\s*(?:define\s+)?([\w -]+?)\s*(?:means|is defined as|=)\s*([^;?\n]+)", question, re.I):
        declarations.append(("user_formula", match[1] + " = " + match[2], "user_formula", None, None))
    pattern = r"\s*([\w -]+?)\s*(?:means|is defined as|is|=)\s*(.+?)\s*\.?"
    from agent.reasoning.deterministic_planner import words
    def concept_key(value):
        return tuple(words(value))
    dependencies = {}
    for key, declaration, provenance, scope, physical in declarations:
        parsed = re.fullmatch(pattern, declaration, re.I)
        if parsed or physical:
            concept = parsed[1].strip() if parsed else declaration.strip().rstrip('.')
            dependencies.setdefault(concept_key(concept), []).append(
                (key, parsed[2] if parsed else None, provenance, scope, physical))
    def parse_formula(formula, dialect):
        # An expression context permits metric identifiers that are SQL command
        # words, while rejecting every query-level clause and extra statement.
        if len(formula) > 16384: raise ValueError("Metric dependency expression is too large")
        statements = sqlglot.parse("SELECT " + formula, read="tsql" if dialect == "mssql" else dialect)
        if (len(statements) != 1 or not isinstance(statements[0], exp.Select)
                or len(statements[0].expressions) != 1
                or any(value for key, value in statements[0].args.items() if key != "expressions")):
            raise ValueError("Formula uses query clauses instead of one scalar expression")
        return statements[0].expressions[0]
    resolved = []
    rejected = []
    for identifier, text, origin, preferred, physical_name in declarations:
        match = re.fullmatch(r"\s*([\w -]+?)\s*(?:means|is defined as|is|=)\s*(.+?)\s*\.?", text, re.I)
        label = match[1].strip() if match else text.strip().rstrip('.')
        label_words = set(_words(label))
        requested_words = set(_words(question))
        optional_total = label_words - requested_words == {"total"}
        if not label_words or not (label_words <= requested_words or optional_total):
            continue
        if not match and (preferred is None or physical_name is None): continue
        candidates = []
        reasons = []
        refs = [preferred] if preferred else list(sources)
        for ref in refs:
            source, metadata = sources[ref]
            fields = metadata.get("columns", {})
            root_info = fields.get(physical_name, {}) if physical_name else {}
            source_computed = isinstance(root_info, dict) and isinstance(root_info.get("computed"), dict)
            used = set()
            trail = [concept_key(label)]
            expanded = [0]
            component_evidence = set()
            component_assumptions = set()
            inferred_component = [origin == "inferred"]
            def convert(value, allow_non_numeric=False):
                expanded[0] += 1
                if expanded[0] > 512 or len(trail) > 16:
                    raise ValueError("Metric dependency expansion exceeds the bounded expression budget")
                if isinstance(value, exp.Paren): return convert(value.this, allow_non_numeric)
                if isinstance(value, exp.Column):
                    owners = [key for key, (candidate, details) in sources.items()
                              if _words(value.table) in {_words(candidate.table), _words(details.get("name", ""))}]
                    owner = ref
                    if value.table:
                        if len(owners) != 1: raise ValueError("Qualified operand does not identify one inspected source")
                        owner = owners[0]
                    owner_source, owner_metadata = sources[owner]
                    if value.db and _words(value.db) not in {_words(owner_metadata.get("schema", "")),
                            _words(owner_source.source_id), _words((schema.get("sql", {}).get("databases", {}).get(owner_source.source_id, {})).get("database_name", ""))}:
                        raise ValueError("Formula database/schema qualifier is not inspected")
                    owner_fields = owner_metadata.get("columns", {})
                    from agent.reasoning.schema_repairs import canonical_column_name
                    name = canonical_column_name(value.name, owner_fields)
                    concept = concept_key(value.name)
                    if (name is not None and not value.table and not source_computed and concept != trail[-1]
                            and any(entry[3] in {None, owner} and (
                                entry[1] is not None and concept_key(entry[1]) != concept
                                or entry[1] is None and entry[4] != name)
                                for entry in dependencies.get(concept, []))):
                        raise ValueError("Metric dependency has ambiguous physical and conceptual bindings: " + value.name)
                    if name is None:
                        options = [entry for entry in dependencies.get(concept, []) if entry[3] in {None, owner}]
                        options = list({(entry[1], entry[3], entry[4]): entry for entry in reversed(options)}.values())
                        if not options:
                            tokens = lambda name: tuple(re.findall(r"[^\W_]+", name.casefold()))
                            if sum(tokens(field) == tokens(value.name) for field in owner_fields) > 1:
                                raise ValueError("Formula operand has ambiguous inspected bindings: " + value.name)
                            raise ValueError("Formula operand is absent or ambiguous in inspected source: " + value.name)
                        if len(options) != 1: raise ValueError("Metric dependency has ambiguous definitions: " + value.name)
                        if concept in trail: raise ValueError("Metric dependency is circular: " + " -> ".join(" ".join(key) for key in trail + [concept]))
                        dependency, formula, provenance, scope, physical = options[0]
                        component_evidence.add(dependency)
                        inferred_component[0] |= provenance == "inferred"
                        if provenance == "inferred":
                            component_assumptions.add(value.name + " = " + (formula if formula is not None else physical))
                        trail.append(concept)
                        try:
                            if formula is not None:
                                return convert(parse_formula(formula, dialect), allow_non_numeric)
                            return convert(exp.column(physical, table=sources[scope][0].table), allow_non_numeric)
                        finally:
                            trail.pop()
                    info = owner_fields[name] if isinstance(owner_fields[name], dict) else {"type": owner_fields[name]}
                    family = type_family(info.get("type"))
                    if family == "unknown" or not allow_non_numeric and family not in {"integer", "number"}:
                        raise ValueError("Formula operand lacks an inspected numeric type: " + name)
                    used.add((owner, name))
                    return col(owner, name)
                if isinstance(value, exp.Literal) and not value.is_string:
                    number = Decimal(value.this)
                    return Expression(kind="literal", value=int(number) if number == number.to_integral_value() else float(number))
                if isinstance(value, exp.Null): return Expression(kind="literal", value=None)
                if isinstance(value, exp.Boolean): return Expression(kind="literal", value=value.this)
                if isinstance(value, exp.Literal) and value.is_string and allow_non_numeric:
                    return Expression(kind="literal", value=value.this)
                comparisons = {exp.EQ: "eq", exp.NEQ: "ne", exp.GT: "gt", exp.GTE: "ge", exp.LT: "lt", exp.LTE: "le", exp.And: "and", exp.Or: "or"}
                if type(value) in comparisons:
                    return Expression(kind="binary", op=comparisons[type(value)], args=[convert(value.this, True), convert(value.expression, True)])
                if isinstance(value, exp.Not): return Expression(kind="unary", op="not", args=[convert(value.this, True)])
                if isinstance(value, exp.Is) and isinstance(value.expression, exp.Null):
                    return Expression(kind="unary", op="is_null", args=[convert(value.this, True)])
                if isinstance(value, exp.Neg): return Expression(kind="unary", op="neg", args=[convert(value.this)])
                if isinstance(value, exp.Case) and value.this is None:
                    result = convert(value.args.get("default") or exp.Null(), allow_non_numeric)
                    for branch in reversed(value.args.get("ifs", [])):
                        result = Expression(kind="conditional", op="case_when", args=[convert(branch.this, True), convert(branch.args["true"], allow_non_numeric), result])
                    return result
                operators = {exp.Add: "add", exp.Sub: "sub", exp.Mul: "mul", exp.Div: "div"}
                if type(value) in operators:
                    return Expression(kind="binary", op=operators[type(value)], args=[convert(value.this), convert(value.expression)])
                aggregates = {exp.Sum: "sum", exp.Avg: "avg", exp.Count: "count", exp.Min: "min", exp.Max: "max"}
                if type(value) in aggregates:
                    operand = value.this
                    distinct = isinstance(operand, exp.Distinct)
                    if distinct:
                        if len(operand.expressions) != 1: raise ValueError("Metric DISTINCT requires one explicit operand")
                        operand = operand.expressions[0]
                    return Expression(kind="aggregate", op=aggregates[type(value)],
                        distinct=distinct, args=[] if isinstance(operand, exp.Star) else [convert(operand, isinstance(value, (exp.Count, exp.Min, exp.Max)))])
                raise ValueError("Formula uses an unsupported or non-scalar expression")
            try:
                dialect = schema.get("sql", {}).get("databases", {}).get(source.source_id, {}).get("dialect")
                expression = convert(parse_formula(match[2], dialect)) if match else convert(exp.column(physical_name))
                if not used and not (expression.kind == "aggregate" and expression.op == "count"):
                    raise ValueError("Metric has no inspected source operands")
                involved = {owner for owner, _ in used} or {ref}
                if len(involved) > 1:
                    adjacency = {key: set() for key in sources}
                    addresses = {(s.kind, s.source_id, s.table): key for key, (s, _) in sources.items()}
                    edges = []
                    for dbid, database in schema.get("sql", {}).get("databases", {}).items():
                        edges += [(('sql', str(dbid), edge['from_table']), ('sql', str(dbid), edge['to_table']))
                                  for edge in database.get("relationships", [])]
                    for edge in schema.get("verified_relationships", []):
                        edges.append(tuple(tuple(edge[end]["source"][key] for key in ('kind', 'source_id', 'table')) for end in ('left', 'right')))
                    for left, right in edges:
                        if left in addresses and right in addresses:
                            adjacency[addresses[left]].add(addresses[right]); adjacency[addresses[right]].add(addresses[left])
                    reached, pending = set(), [min(involved)]
                    while pending:
                        key = pending.pop()
                        if key not in reached:
                            reached.add(key); pending.extend(adjacency[key] - reached)
                    if not involved <= reached: raise ValueError("Metric operands lack a verified relationship path")
                info = fields.get(physical_name, {}) if physical_name else {}
                if not isinstance(info, dict): info = {}
                aggregation = info.get("aggregation")
                if isinstance(aggregation, str): aggregation = aggregation.casefold()
                row_expression = expression.model_dump(mode="json", exclude_defaults=True)
                if expression.kind != "aggregate":
                    operations = {"sum": "sum", "total": "sum", "average": "avg", "avg": "avg", "mean": "avg",
                                  "count": "count", "minimum": "min", "min": "min", "maximum": "max", "max": "max"}
                    target = " ".join(word for word in _words(label) if not optional_total or word != "total")
                    operation_question = re.sub(r"\b(?:above|below)[ -](?:average|mean)\b", "relative comparison", question, flags=re.I)
                    explicit = {op for word, op in operations.items() if re.search(
                        r"\b" + word + r"\s+(?:of\s+)?" + re.escape(target) + r"\b", " ".join(_words(operation_question)), re.I)}
                    if len(explicit) == 1: aggregation = explicit.pop()
                if expression.kind != "aggregate" and aggregation:
                    if aggregation not in {"sum", "avg", "count", "min", "max"}: raise ValueError("Unsupported metadata aggregation")
                    expression = Expression(kind="aggregate", op=aggregation, args=[expression])
                if any(value.kind == "aggregate" and any(child.kind in {"aggregate", "window"}
                        for arg in value.args for child in arg.walk()) for value in expression.walk()):
                    raise ValueError("Metric dependency requires separate aggregation grains; nested aggregates are unsupported")
                allowed = info.get("allowed_aggregations")
                if expression.kind == "aggregate" and allowed is not None and (
                        not isinstance(allowed, list) or ("count_distinct" if expression.op == "count" and expression.distinct else expression.op) not in allowed):
                    raise ValueError("Metric operands violate source aggregation constraints")
                if optional_total:
                    aggregates = [value.op for value in expression.walk() if value.kind == "aggregate"]
                    base_label = " ".join(word for word in _words(label) if word != "total")
                    if not aggregates or any(op != "sum" for op in aggregates) or re.search(
                            r"\b(?:avg|average|mean|minimum|min|maximum|max|count)\s+(?:of\s+)?" + re.escape(base_label) + r"\b",
                            " ".join(_words(question)), re.I):
                        continue  # A display qualifier cannot authorize a different aggregation.
                def units(value):
                    if value.kind == "column":
                        details = sources[value.ref][1]["columns"][value.name]
                        return metric_unit_dimensions(details.get("unit")) if isinstance(details, dict) else None
                    if value.kind == "literal": return {}
                    args = [units(arg) for arg in value.args]
                    if value.kind == "conditional":
                        branches = [(arg, unit) for arg, unit in zip(value.args[1:], args[1:]) if arg.kind != "literal"]
                        if not branches: return {}
                        if len(branches) == 2 and branches[0][1] != branches[1][1]:
                            raise ValueError("Metric operands have incompatible verified conditional units")
                        return branches[0][1]
                    if value.op in {"eq", "ne", "gt", "ge", "lt", "le", "and", "or", "not"}: return {}
                    if value.op == "neg": return args[0]
                    if value.op == "count": return {"count": 1}
                    if value.kind == "aggregate": return args[0]
                    if any(arg is None for arg in args): return None
                    if value.op in {"add", "sub"}:
                        if args[0] != args[1]:
                            if value.args[0].kind == "literal": return args[1]
                            if value.args[1].kind == "literal": return args[0]
                            raise ValueError("Metric operands have incompatible verified units")
                        return args[0]
                    result = dict(args[0])
                    for key, power in args[1].items():
                        result[key] = result.get(key, 0) + (-power if value.op == "div" else power)
                    return {key: power for key, power in result.items() if power}
                output_unit = units(expression)
                if match and info.get("unit") and output_unit is not None and metric_unit_dimensions(info["unit"]) != output_unit:
                    raise ValueError("Metric output disagrees with the inspected output unit")
                grains = {owner: [name for name, details in sources[owner][1]["columns"].items() if isinstance(details, dict)
                                 and details.get("primary_key", details.get("pk", False))] or None for owner in sorted(involved)}
                primary = min(involved)
                candidates.append({"requested_metric": label, "resolution_type": "inferred" if inferred_component[0] else origin if match else "physical_measure",
                    "semantic_state": "INFERRED" if inferred_component[0] else "VERIFIED",
                    "dependencies": sorted(component_evidence),
                    "assumptions": sorted(component_assumptions | ({text} if origin == "inferred" else set())),
                    "source": sources[primary][0].model_dump(mode="json"), "source_ref": primary,
                    "source_bindings": {owner: sources[owner][0].model_dump(mode="json") for owner in sorted(involved)},
                    "expression": expression.model_dump(mode="json", exclude_defaults=True),
                    "computed_column": physical_name if match and info.get("computed") else None,
                    "row_expression": row_expression,
                    "aggregation": expression.op if expression.kind == "aggregate" else None,
                    "input_grain": grains, "output_grain": None, "unit_dimensions": output_unit,
                    "null_policy": {"arithmetic": "propagate", "aggregate": "ignore"},
                    "source_fields": [{"source_ref": owner, "name": name, **({key: sources[owner][1]["columns"][name][key] for key in
                        ("type", "unit", "description", "nullable", "primary_key", "pk") if key in sources[owner][1]["columns"][name]}
                        if isinstance(sources[owner][1]["columns"][name], dict) else {"type": sources[owner][1]["columns"][name]})}
                                      for owner, name in sorted(used)],
                    "definition": text, "definition_id": identifier,
                    "verification_requirements": ["expression_identity", "numeric_types", "immediate_lineage", "grain", "join_cardinality", "units"]})
            except (ValueError, TypeError, sqlglot.errors.ParseError) as exc:
                if isinstance(exc, ValueError) and str(exc).startswith(("Formula operand", "Formula uses", "Metric operands", "Metric output", "Qualified operand", "Formula database", "Metric dependency", "Metric DISTINCT")):
                    reasons.append(str(exc))
                continue
        candidates = list({json.dumps([c["source_bindings"], c["expression"]], sort_keys=True): c for c in candidates}.values())
        if len(candidates) == 1:
            result = candidates[0]
            result["id"] = "metric_" + hashlib.sha256(json.dumps([result['source'], text], sort_keys=True).encode()).hexdigest()[:16]
            resolved.append(result)
        elif match and len(candidates) > 1:
            rejected.append({"requested_metric": label, "definition": text, "reasons": ["Metric bindings are ambiguous across inspected source scopes"]})
        elif reasons and (match or any("source aggregation constraints" in reason for reason in reasons)):
            rejected.append({"requested_metric": label, "definition": text, "reasons": sorted(set(reasons))})
    unique = {}
    for metric in resolved:
        key = json.dumps([metric["source"], metric["requested_metric"], metric["expression"]], sort_keys=True)
        if metric["computed_column"] or key not in unique: unique[key] = metric
    if failures is not None:
        valid = {metric["definition"] for metric in unique.values()}
        failures.extend({json.dumps(item, sort_keys=True): item for item in rejected if item["definition"] not in valid}.values())
    return list(unique.values())


def metric_resolution_contracts(evidence, failures, schema):
    """Describe existing resolver results without granting additional authority."""
    from agent.verification.constraint_registry import SemanticMetricResolution
    groups = {}
    for metric in evidence:
        scope = json.dumps(sorted(metric["source_bindings"].values(), key=lambda value: json.dumps(value, sort_keys=True)), sort_keys=True)
        key = (tuple(word for word in _words(metric["requested_metric"]) if word not in {"total", "sum"}),
               "ontology" if metric.get("concept_id") else scope)
        groups.setdefault(key, []).append(metric)
    outcomes = []
    for metrics in groups.values():
        ambiguous = (len({json.dumps([metric["source_bindings"], metric["expression"]], sort_keys=True) for metric in metrics}) > 1
                     or any(metric.get("concept_ambiguous") for metric in metrics))
        for metric in metrics:
            inferred = metric.get("semantic_state") == "INFERRED"
            state = "AMBIGUOUS" if ambiguous else "INFERRED" if inferred else "VERIFIED"
            outcomes.append(SemanticMetricResolution(requested_metric=metric["requested_metric"],
                outcome="AMBIGUOUS" if ambiguous else "RESOLVED_INFERRED" if inferred else "RESOLVED_VERIFIED",
                semantic_state=state, source_scope=metric["source_bindings"], candidate_expression=metric["expression"],
                physical_bindings=metric["source_fields"], evidence=[metric["definition_id"], metric["definition"]],
                dependencies=metric.get("dependencies", []),
                assumptions=metric.get("assumptions", [metric["definition"]] if inferred else []),
                candidate_id=metric["id"], concept_id=metric.get("concept_id"), formula_template=metric.get("formula_template"),
                display_formula=re.split(r"\bmeans\b|\bis defined as\b|=", metric["definition"], maxsplit=1, flags=re.I)[-1].strip(),
                aggregation=metric.get("aggregation"), input_grain=metric.get("input_grain", {}),
                output_grain=metric.get("output_grain") or [], ontology_version=metric.get("ontology_version"),
                missing_information=metric.get("missing_information", []),
                execution_authorized=not ambiguous and (not inferred or schema.get("allow_inferred_metrics") is True
                                                        or schema.get("auto_authorize_inferred") is True
                    or metric["id"] in schema.get("authorized_inferred_metrics", []))).model_dump(mode="json"))
    for failure in failures:
        state = "AMBIGUOUS" if any(any(marker in reason.casefold() for marker in
            ("ambiguous definitions", "bindings are ambiguous", "ambiguous inspected bindings", "ambiguous physical and conceptual bindings"))
            for reason in failure["reasons"]) else "UNSUPPORTED"
        outcomes.append(SemanticMetricResolution(requested_metric=failure["requested_metric"],
            outcome=state, semantic_state=state, evidence=failure["reasons"], concept_id=failure.get("concept_id"),
            missing_information=failure["reasons"]).model_dump(mode="json"))
    return outcomes


def metric_resolution_schema(question, schema):
    """Expose reproducible source evidence to planning and independent verification."""
    derived_ids = schema.get("_metric_resolution_definition_ids", [])
    if derived_ids:
        schema = deepcopy(schema)
        schema["verified_definitions"] = {key: value for key, value in (schema.get("verified_definitions") or {}).items()
                                          if key not in derived_ids}
    failures = []
    evidence = metric_resolution_evidence(question, schema, failures)
    denied = []
    if schema.get("inferred_definitions") and schema.get("allow_inferred_metrics") is not True:
        denied = [metric for metric in metric_resolution_evidence(question, dict(schema, allow_inferred_metrics=True))
                  if metric.get("semantic_state") == "INFERRED"]
    from metadata.ontology import enabled, candidates, context, compatible_evidence
    if enabled() and context(question):
        # A compound metric may mention its operands (for example, "clicks"
        # inside "click-through rate"). Keep those operands as evidence for
        # the compound candidate, not as separate requested metrics.
        aliases = [set(_words(alias)) for _, _, alias in context(question)]
        from agent.reasoning.deterministic_planner import words as raw_words
        question_terms = raw_words(question)
        def is_explicit_label(value):
            label = raw_words(value.get("requested_metric", ""))
            return bool(label) and any(question_terms[i:i + len(label)] == label
                                       for i in range(len(question_terms) - len(label) + 1))
        def requested_metric(value):
            return set(_words(value.get("requested_metric", "")))
        evidence = [metric for metric in evidence
                    if not any(requested_metric(metric) < alias for alias in aliases) or is_explicit_label(metric)]
        denied = [metric for metric in denied
                  if not any(requested_metric(metric) < alias for alias in aliases) or is_explicit_label(metric)]
        evidence, incompatible = compatible_evidence(question, evidence)
        denied, incompatible_denied = compatible_evidence(question, denied)
        failures += incompatible + incompatible_denied
        proposed, missing = candidates(question, schema, evidence + denied)
        selected = [metric for metric in proposed if metric["id"] in schema.get("authorized_inferred_metrics", [])]
        selected_labels = {metric["requested_metric"] for metric in selected}
        proposed = [metric for metric in proposed if metric["requested_metric"] not in selected_labels or metric in selected]
        for metric in proposed:
            metric["concept_ambiguous"] = sum(alias.title() == metric["requested_metric"] for _, _, alias in context(question)) > 1 and metric not in selected
        contracts = metric_resolution_contracts(proposed, [], schema)
        authorized = {item["candidate_id"] for item in contracts if item["execution_authorized"]}
        evidence += [metric for metric in proposed if metric["id"] in authorized]
        denied += [metric for metric in proposed if metric["id"] not in authorized]
        failures += [failure for failure in missing if failure["requested_metric"] not in selected_labels]
    stale_keys = ("metric_resolutions", "metric_resolution_failures", "metric_resolution_outcomes", "_metric_resolution_definition_ids")
    if not evidence and not failures and not denied:
        if not any(key in schema for key in stale_keys): return schema
        return {key: value for key, value in schema.items() if key not in stale_keys}
    result = deepcopy(schema)
    result["metric_resolutions"] = evidence
    result["metric_resolution_failures"] = failures
    result["metric_resolution_outcomes"] = metric_resolution_contracts(evidence + denied, failures, schema)
    definitions = dict(result.get("verified_definitions") or {})
    added_ids = []
    for metric in evidence:
        if metric["resolution_type"] not in {"registered", "physical_measure", "inferred"}:
            definitions[metric["id"]] = metric["definition"]
            added_ids.append(metric["id"])
    result["verified_definitions"] = definitions
    result["_metric_resolution_definition_ids"] = added_ids
    return result


def metric_expression_identity(plan, expression, source=None, seen=frozenset(), computed=None):
    """Expand only actual graph definitions; preserve operators and aggregation stages."""
    if expression.kind == "column":
        if source is not None:
            address = source if "kind" in source else source[expression.ref]
            identity = ("field", address["kind"], address["source_id"], address["table"], expression.name)
            if computed and identity in computed and identity not in seen:
                value, bindings = computed[identity]
                return metric_expression_identity(plan, value, bindings, seen | {identity}, computed)
            return identity
        key = (expression.ref, expression.name)
        if key in seen: return None
        node = next((n for n in plan.nodes if n.id == expression.ref), None)
        if node is None: return None
        if node.source:
            return metric_expression_identity(plan, expression, node.source.model_dump(mode="json"), seen, computed)
        named = next((e for e in node.expressions if e.name == expression.name), None)
        if named:
            return metric_expression_identity(plan, named.expression, seen=seen | {key}, computed=computed)
        if not node.expressions and len(node.inputs) == 1:
            from agent.reasoning.analytical_ir import col
            return metric_expression_identity(plan, col(node.inputs[0], expression.name), seen=seen | {key}, computed=computed)
        return None
    if expression.kind == "literal": return ("literal", _token(expression.value), expression.unit)
    return (expression.kind, expression.op, expression.distinct, expression.unit,
            tuple(metric_expression_identity(plan, arg, source, seen, computed) for arg in expression.args))


def aggregate_definition_bindings(question, schema, used_definitions=()):
    """Resolve applicable simple formulas to inspected sources, without a plan.

    Shared by proposal context and verification so a planner receives the same
    authoritative metric binding that its resulting graph must satisfy.
    """
    import sqlglot
    from sqlglot import exp
    from agent.reasoning.requirements import source_catalog
    from agent.reasoning.deterministic_planner import source_aliases
    from agent.compilation.operator_registry import AGGREGATE_NAMES
    if re.search(r"\b(?:raw|individual|record-level|row-level)\b", question, re.I):
        return  # Explicit question-level granularity takes precedence.
    for identifier, text in (schema.get("verified_definitions") or {}).items():
        start = re.search(r"\b(?:means|defined as|is)\s+((?:" + "|".join(sorted(AGGREGATE_NAMES, key=len, reverse=True)) + r")\s*\()", text, re.I)
        if not start:
            continue
        depth, end = 0, None
        for position in range(start.start(1), len(text)):
            if text[position] == "(": depth += 1
            elif text[position] == ")":
                depth -= 1
                if depth == 0:
                    end = position + 1
                    break
        if end is None or re.match(r"\s*(?:[+*/-]|divided\b|times\b|plus\b|minus\b)", text[end:], re.I):
            continue  # Do not misinterpret one term of a compound formula.
        labels = {_words(identifier)[-1]} if _words(identifier) else set()
        for label in re.split(r"\bor\b|/", text[:start.start()], flags=re.I):
            words = _words(label)
            if words: labels.add(words[-1])
        labels -= {"metric", "definition", "formula", "measure", "value", "average", "avg", "sum", "count", "total"}
        bound = identifier in used_definitions
        if not bound and not metric_label_matches(labels, question):
            continue
        try:
            aggregate = sqlglot.parse_one(text[start.start(1):end])
        except sqlglot.errors.SqlglotError:
            continue
        argument = aggregate.this if isinstance(aggregate, exp.AggFunc) else None
        distinct = isinstance(argument, exp.Distinct)
        if distinct:
            argument = argument.expressions[0] if len(argument.expressions) == 1 else None
        if not isinstance(argument, exp.Column) or not argument.table:
            continue
        owners = [(source, metadata) for source, metadata in source_catalog(schema)
                  if _words(argument.table) in {_words(" ".join(alias)) for alias in source_aliases(source, metadata)}
                  and argument.name in metadata.get("columns", {})]
        if not argument.table:
            owners = [(source, metadata) for source, metadata in source_catalog(schema)
                      if any(metric["definition"] == text and metric["source"] == source.model_dump(mode="json")
                             and metric["expression"].get("kind") == "aggregate"
                             and (metric["expression"].get("args") or [{}])[0].get("name") == argument.name
                             for metric in schema.get("metric_resolutions", []))]
        if len(owners) != 1:
            yield Diagnostic(constraint="business_definition", status=Status.UNRESOLVED,
                reason="A relevant verified metric formula cannot be bound to one current source",
                evidence=[f"Definition: {identifier}"], repair="Refresh or scope the verified business definition against the current physical schema"), labels
            continue
        source, _ = owners[0]
        operator = AGGREGATE_NAMES.get(aggregate.sql_name(), aggregate.sql_name().casefold())
        from agent.verification.constraint_registry import AggregateBinding
        yield AggregateBinding(definition=identifier, source=source, column=argument.name,
                               operator=operator, distinct=distinct), labels


def _verify_aggregate_definitions(ctx, predicates):
    question = ctx.question
    reachable = ancestors(ctx.plan, ctx.plan.output)
    indexed = {n.id: n for n in ctx.plan.nodes}
    used = {definition for node in ctx.plan.nodes if node.id in reachable for definition in node.definitions}
    for binding, labels in aggregate_definition_bindings(question, ctx.schema, used):
        if isinstance(binding, Diagnostic):
            yield binding
            continue
        source, identifier = binding.source, binding.definition
        operator, distinct = binding.operator, binding.distinct
        provenance = {(source.kind, source.source_id, source.table, binding.column)}
        outputs = set()
        for node in ctx.plan.nodes:
            if node.id not in reachable: continue
            for named in node.expressions:
                value = named.expression
                if value.kind != "aggregate" or value.op != operator or value.distinct != distinct or len(value.args) != 1:
                    continue
                operand = value.args[0]
                info = ctx.shapes.get(operand.ref).fields.get(operand.name) if operand.kind == "column" and operand.ref in ctx.shapes else None
                identity = column_identity(ctx.plan, operand.ref, operand.name) if operand.kind == "column" else None
                raw = indexed.get(identity[0]) if identity else None
                if info and info.provenance == provenance and raw and raw.kind == "source":
                    outputs.add((node.id, named.name))
        if not outputs:
            yield Diagnostic(constraint="defined_metric", status=Status.INVALID,
                reason="The analytical graph omits the aggregate required by an applicable verified metric definition",
                evidence=[f"Definition: {identifier}", f"Required expression: {operator}({source.table}.{binding.column})",
                          f"Authorized source: {source.source_id}"],
                aggregate_binding=binding,
                repair="Implement the declared metric formula, not a raw-record substitute; retain its inspected entity/dimension grain")
            continue
        from agent.verification.entity_grain import requested_entity_sources, verify_entity_grain
        entities = requested_entity_sources(ctx.schema, question)
        if entities:
            yield from verify_entity_grain(ctx, entities)
            from agent.verification.temporal_verifier import temporal_metric_period_fields
            period_fields = temporal_metric_period_fields(ctx, binding)
            if not any(not list(verify_entity_grain(replace(ctx, plan=ctx.plan.model_copy(update={"output": node})), entities,
                                                  additional_group_fields=period_fields)) for node, _ in outputs):
                yield Diagnostic(constraint="entity_grain", status=Status.INVALID,
                    reason="The declared metric is not calculated at the explicitly requested entity grain",
                    evidence=[f"Definition: {identifier}"], repair="Calculate the metric by a complete inspected entity key before applying the requested entity-level condition")
        for match, comparison, token in _numeric_facts(question):
            phrase = re.split(r"\b(?:and|with|where|having|whose|but)\b|[;]", question[:match.start()], flags=re.I)[-1]
            matched = {identity for op, value, identity in predicates if op == comparison and value == token and identity in outputs}
            grain_matches = not entities or any(not list(verify_entity_grain(replace(ctx, plan=ctx.plan.model_copy(update={"output": identity[0]})), entities)) for identity in matched)
            if metric_label_matches(labels, phrase) and (not matched or not grain_matches):
                yield Diagnostic(constraint="defined_metric", status=Status.INVALID,
                    reason="A requested metric threshold is applied before, or independently of, its verified aggregate",
                    evidence=[f"Definition: {identifier}", f"Question character span {match.start()}:{match.end()}"],
                    repair="Compare the computed metric against the requested threshold after aggregation")
