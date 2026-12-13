"""Independent coverage of normalized quantities and temporal restrictions."""
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import re

from agent.reasoning.graph_builder import ancestors, column_identity
from agent.reasoning.quantitative_semantics import quantitative_context, temporal_bounds
from agent.verification.constraint_registry import Diagnostic, Status


def verify_quantitative(ctx):
    evidence = quantitative_context(ctx.question, ctx.schema)
    reachable = ancestors(ctx.plan, ctx.plan.output)
    operations = [n for n in ctx.plan.topological() if n.id in reachable]
    yield from verify_group_reference(ctx, operations)
    if not evidence["temporal"] and not any(fact["role"] != "limit" for fact in evidence["quantities"]):
        return  # Existing selection verification already proves fixed row limits.
    from agent.verification.question_constraints import _predicate_facts, _token, _atoms
    guaranteed, present = _predicate_facts(ctx)
    def temporal_identity(value):
        if value.kind == "column": return column_identity(ctx.plan, value.ref, value.name)
        if value.kind == "date" and value.op in {"date_part", "date_trunc", "time_of_day"} and len(value.args) == 1:
            arg = value.args[0]
            if arg.kind == "column": return (value.op, value.unit, column_identity(ctx.plan, arg.ref, arg.name))
        return None
    scoped, _ = _predicate_facts(ctx, atoms=lambda expression, necessary=True: _atoms(expression, ctx.plan, necessary=necessary, identity_fn=temporal_identity))
    literals = [e.value for node in operations for expression in [v.expression for v in node.expressions] + ([node.predicate] if node.predicate else [])
                for e in expression.walk() if e.kind == "literal"] + [node.limit for node in operations if node.limit is not None]
    def failure(reason, fact, *, node=None, category="IR_VALIDATION_FAILURE", constraint="quantitative_coverage"):
        return Diagnostic(constraint=constraint, status=Status.INVALID, node=node or ctx.plan.output,
            reason=reason, expected="Preserve the typed quantitative/temporal requirement",
            observed={"requirement": fact}, evidence=["Original question span: " + repr(fact["span"])], category=category,
            deterministic_repair_possible=False,
            repair="Repair the affected predicate/calculation using the supplied semantic role, exact value and normalized boundaries; retain all other requirements")
    ranges = {}
    for fact in evidence["quantities"]:
        if fact["range_span"]:
            key = tuple(fact["range_span"])
            identities = {origin for op, token, origin in guaranteed if op == fact["operator"] and token == _token(Decimal(fact["normalized_value"])) and origin is not None}
            ranges[key] = ranges.get(key, identities) & identities
    for key, identities in ranges.items():
        if not identities:
            yield failure("Both numeric range boundaries must constrain the same verified value identity", {"span": key})
    for fact in evidence["quantities"]:
        role, number = fact["role"], Decimal(fact["normalized_value"])
        if role in {"unresolved", "arithmetic", "group_size"}:
            def represented(value):
                if isinstance(value, bool) or value is None: return False
                try: return Decimal(str(value)) == number
                except InvalidOperation:
                    try: return Decimal(datetime.fromisoformat(str(value)).year) == number
                    except ValueError: return False
            if not any(represented(value) for value in literals):
                yield failure("A requested numeric value has no verified executable representation", fact)
        elif role == "threshold" and fact["unit"]:
            from agent.compilation.operator_registry import UNIT_SECONDS
            covered = False
            for node in operations:
                for e in node.predicate.walk() if node.predicate else []:
                    if e.op != fact["operator"] or len(e.args) != 2: continue
                    right = e.args[1]
                    if right.kind != "literal" or not isinstance(right.value, (int, float)): continue
                    if (e.op, _token(right.value), column_identity(ctx.plan, e.args[0].ref, e.args[0].name) if e.args[0].kind == "column" else None) not in guaranteed: continue
                    if right.unit in UNIT_SECONDS and Decimal(str(right.value)) * UNIT_SECONDS[right.unit] == number * UNIT_SECONDS[fact["unit"]]:
                        covered = True
            if not covered:
                yield failure("Duration threshold lacks an executable comparison in compatible declared units", fact)
        elif role == "threshold" and fact["operator"] in {"ge", "le"}:
            if not any(op == fact["operator"] and value == _token(number) for op, value, _ in guaranteed):
                yield failure("A numeric range boundary is absent from the executable conditions", fact)
        elif role == "identifier":
            allowed = {_token(fact["value"])}
            if not fact["value"].startswith("0") or len(fact["value"]) == 1: allowed.add(_token(number))
            if not any(value in allowed for _, value, _ in present):
                yield failure("A numeric identifier was omitted or its significant spelling was changed", fact)
        elif role == "precision":
            if not any(e.op == "round" and len(e.args) == 2 and e.args[1].kind == "literal" and e.args[1].value == int(number)
                       for node in operations for named in node.expressions for e in named.expression.walk()):
                yield failure("Requested rounding precision has no executable rounding operation", fact)
        elif role in {"ordinal", "offset"}:
            def row_position(value):
                if value.kind == "column":
                    identity = column_identity(ctx.plan, value.ref, value.name)
                    named = next((v for n in operations if identity and n.id == identity[0] for v in n.expressions if v.name == identity[1]), None)
                    value = named.expression if named else value
                return value.kind == "window" and value.op == "row_number" and not value.partition_by
            def position_identity(value):
                if role == "offset": return "row_position" if row_position(value) else None
                if (value.op == "mod" and len(value.args) == 2 and row_position(value.args[0])
                        and value.args[1].kind == "literal" and value.args[1].value == int(number)):
                    return "ordinal_remainder"
                return None
            positions, _ = _predicate_facts(ctx, atoms=lambda expression, necessary=True: _atoms(expression, ctx.plan, necessary=necessary, identity_fn=position_identity))
            covered = (("eq", _token(0), "ordinal_remainder") in positions if role == "ordinal" else
                ("gt", _token(number), "row_position") in positions or ("ge", _token(number + 1), "row_position") in positions)
            if not covered:
                yield failure("Requested row position needs a guaranteed predicate over a verified global row_number, not a numeric identifier", fact)
        elif role == "percentage":
            unit = "percentage_point" if fact["unit"] == "percentage_point" else "ratio"
            if not any(e.op in {"eq", "ne", "gt", "ge", "lt", "le"} and len(e.args) == 2
                       and e.args[1].kind == "literal" and e.args[1].unit == unit
                       and _token(e.args[1].value) == _token(number)
                       and (e.op, _token(e.args[1].value), column_identity(ctx.plan, e.args[0].ref, e.args[0].name) if e.args[0].kind == "column" else None) in guaranteed
                       for node in operations if node.predicate for e in node.predicate.walk()):
                yield failure("Percentage restriction requires an explicit normalized ratio or percentage-point literal and a verified metric scale", fact)
        elif role == "percentile":
            if not population_percentage(ctx, operations, fact):
                yield failure("Population percentage requires a guaranteed selection over rank and the complete same-population count; unrelated arithmetic or a fixed row limit is insufficient", fact)
    # Comparison policies have their own multi-population temporal verifier.
    comparing = bool(re.search(r"\b(?:compare|compared|versus|year.over.year|month.over.month)\b", ctx.question, re.I))
    from agent.reasoning.calendar_comparison import calendar_change
    calendar_policy = calendar_change(ctx.schema, ctx.question) if comparing else None
    for fact in evidence["temporal"]:
        if fact["issue"]:
            yield Diagnostic(constraint="time_window", status=Status.UNRESOLVED, reason=fact["issue"],
                category="USER_AMBIGUITY" if fact["kind"] in {"fiscal_period", "unresolved"} else "SCHEMA_RESOLUTION_FAILURE",
                expected="An explicit valid calendar interpretation", observed={"temporal_requirement": fact},
                repair="Supply the missing calendar/time interpretation; do not substitute fixed-day approximations")
            continue
        if fact["kind"] == "clock_time":
            prefix = ctx.question[:fact["span"][0]]
            operator = "gt" if re.search(r"\bafter\s*$", prefix, re.I) else "lt" if re.search(r"\bbefore\s*$", prefix, re.I) else "eq"
            covered = any(e.op == operator and len(e.args) == 2 and e.args[1].kind == "literal"
                          and e.args[1].literal_type == "time" and e.args[1].value == fact["start"]
                          and (operator, _token(e.args[1].value), temporal_identity(e.args[0])) in scoped
                          for node in operations if node.predicate for e in node.predicate.walk())
            if not covered: yield failure("Clock-time restriction needs a typed time comparison, not a duration or partial hour", fact)
            continue
        if comparing and fact["kind"] == "calendar_period" and sum(
                value["kind"] == "calendar_period" for value in evidence["temporal"]) > 1:
            continue  # Independent compared periods cannot share one row predicate.
        if (calendar_policy and fact["kind"] == "calendar_period" and fact["relative"] and fact["unit"] == calendar_policy.unit
                and fact["start"] in {calendar_policy.current.isoformat(), calendar_policy.previous.isoformat()}):
            continue  # The calendar-comparison verifier proves both metric scopes.
        possible = {}
        for node in operations:
            for dep in node.inputs:
                for name, info in ctx.shapes[dep].fields.items():
                    if info.dtype in {"date", "datetime"}:
                        identity = column_identity(ctx.plan, dep, name)
                        if identity: possible[identity] = info.dtype
        if not possible:
            yield failure("Temporal restriction has no available typed date/timestamp field", fact, category="SCHEMA_RESOLUTION_FAILURE", constraint="time_window")
            continue
        expected = {}
        for identity, dtype in possible.items():
            try: expected[identity] = temporal_bounds(fact, dtype)
            except ValueError: continue
        if not expected:
            yield failure("The available DATE fields cannot establish an explicit timestamp restriction", fact, category="SCHEMA_RESOLUTION_FAILURE", constraint="time_window")
            continue
        matching = set()
        for identity, bounds in expected.items():
            def contains(operator, value):
                if value is None: return True
                equivalents = {(operator, _token(value))}
                if possible[identity] == "date" and operator in {"ge", "lt"}:
                    previous = (date.fromisoformat(value) - timedelta(days=1)).isoformat()
                    equivalents.add(("gt" if operator == "ge" else "le", _token(previous)))
                return any((op, token) in equivalents and origin == identity for op, token, origin in guaranteed)
            if contains("ge" if bounds["lower_inclusive"] else "gt", bounds["start"]) and contains("le" if bounds["upper_inclusive"] else "lt", bounds["end"]):
                matching.add(identity)
        if matching: continue
        # A typed EXTRACT/year or period truncation equality is equivalent to
        # the complete calendar range; a raw date equality is not.
        equivalent = False
        if fact["kind"] == "calendar_period" and fact["unit"] in {"year", "month", "quarter"}:
            for node in operations:
                for expression in node.predicate.walk() if node.predicate else []:
                    if expression.op != "eq" or len(expression.args) != 2: continue
                    a, b = expression.args
                    if a.kind == "literal": a, b = b, a
                    if a.kind != "date" or b.kind != "literal" or len(a.args) != 1 or a.args[0].kind != "column": continue
                    if ("eq", _token(b.value), temporal_identity(a)) not in scoped: continue
                    if a.op == "date_trunc" and a.unit == fact["unit"] and b.value == fact["start"]:
                        equivalent = True
                    elif a.op == "date_part" and a.unit == "year" and fact["unit"] == "year" and b.value == int(fact["start"][:4]):
                        equivalent = True
        if not equivalent:
            yield failure("The executable temporal predicate does not cover the requested normalized boundaries", fact, constraint="time_window")


def population_percentage(ctx, operations, fact):
    """Prove normalized row_number / COUNT(*) <= fraction on one population."""
    from agent.verification.question_constraints import _predicate_facts, _atoms, _token
    indexed = {n.id: n for n in operations}
    def resolve(value):
        if value.kind != "column": return None, value
        identity = column_identity(ctx.plan, value.ref, value.name)
        node = indexed.get(identity[0]) if identity else None
        named = next((e for e in node.expressions if e.name == identity[1]), None) if node else None
        return node, named.expression if named else value
    descending = bool(re.search(r"\btop\s*$", ctx.question[:fact["span"][0]], re.I))
    def identity(value):
        _, ratio = resolve(value)
        if ratio.op != "div" or len(ratio.args) != 2: return None
        rank_node, rank = resolve(ratio.args[0])
        count_node, count = resolve(ratio.args[1])
        if (rank_node is None or count_node is None or rank_node.id != count_node.id
                or rank.kind != "window" or rank.op != "row_number" or rank.partition_by or not rank.order_by
                or rank.order_by[0].descending != descending
                or count.kind != "window" or count.op != "count" or count.args or count.partition_by or count.order_by
                or count.frame_start is not None or count.frame_end is not None):
            return None
        return "population_fraction", rank_node.id
    guaranteed, _ = _predicate_facts(ctx, atoms=lambda expression, necessary=True: _atoms(expression, ctx.plan, necessary=necessary, identity_fn=identity))
    return any(op == "le" and token == _token(Decimal(fact["normalized_value"])) and origin is not None
               for op, token, origin in guaranteed)


def verify_group_reference(ctx, operations):
    """Prove complete group identity, reference grain, measure and consumption."""
    from agent.reasoning.relative_means import group_reference_requests, group_key_origins
    requests = group_reference_requests(ctx.question)
    groups = {request.group for request in requests}
    if not groups: return
    indexed = {node.id: node for node in operations}
    def identity(value):
        return column_identity(ctx.plan, value.ref, value.name) if value.kind == "column" else None
    def metric(value):
        origin = identity(value)
        node = indexed.get(origin[0]) if origin else None
        named = next((named for named in node.expressions if named.name == origin[1]), None) if node else None
        if named and named.expression.kind == "aggregate":
            expression = named.expression
            return expression.op, expression.distinct, tuple(identity(arg) for arg in expression.args)
        return origin
    def matching_measure(target, reference):
        if len(reference.args) != 1: return False
        argument = reference.args[0]
        target_metric = metric(target)
        if target_metric is not None and target_metric == metric(argument): return True
        if re.search(r"\b(?:mean|average|median)\s+of\s+(?:the\s+)?(?:per[- ]|entity[- ])|\bunweighted\s+(?:mean|average)\b", ctx.question, re.I):
            return False
        # Observation means retain observation weighting; entity-level means
        # must consume the already aggregated entity metric instead.
        return target_metric == (reference.op, reference.distinct, (identity(argument),))
    def requested_measure(target, request):
        from agent.reasoning.requirements import source_catalog
        from agent.reasoning.deterministic_planner import words, verified_keys
        from agent.verification.question_constraints import aggregate_definition_bindings, metric_label_matches
        from agent.verification.constraint_registry import AggregateBinding
        tokens = tuple(word[:-1] if len(word) > 3 and word.endswith("s") else word for word in words(request.target_text))
        candidates = []
        for source, metadata in source_catalog(ctx.schema):
            keys = {name for key in verified_keys(metadata) for name in key}
            for name, info in metadata.get("columns", {}).items():
                alias = tuple(word[:-1] if len(word) > 3 and word.endswith("s") else word for word in words(name))
                if name in keys or not alias: continue
                if any(tokens[index:index + len(alias)] == alias for index in range(len(tokens) - len(alias) + 1)):
                    candidates.append((len(alias), (source.kind, source.source_id, source.table, name)))
        for binding, labels in aggregate_definition_bindings(ctx.question, ctx.schema):
            if isinstance(binding, AggregateBinding) and metric_label_matches(labels, request.target_text):
                candidates.append((len(tokens) + 1, (binding.source.kind, binding.source.source_id, binding.source.table, binding.column)))
        if candidates:
            longest = max(length for length, _ in candidates)
            origins = {origin for length, origin in candidates if length == longest}
            info = ctx.shapes[target.ref].fields.get(target.name)
            if not info or not info.provenance.intersection(origins): return False
        operators = {"average": "avg", "mean": "avg", "total": "sum", "sum": "sum", "median": "median"}
        requested = {operator for word, operator in operators.items() if word in tokens}
        signature = metric(target)
        return not requested or len(requested) != 1 or bool(signature and len(signature) == 3 and signature[0] in requested)
    for group in sorted(groups):
        key_sets = group_key_origins(ctx.schema, group)
        if not key_sets:
            yield Diagnostic(constraint="schema_reference", status=Status.UNRESOLVED, node=ctx.plan.output,
                reason="The requested reference group has no discovered field or inspected key binding",
                expected="Discovered reference-group identity", observed={"group": group},
                category="SCHEMA_RESOLUTION_FAILURE", deterministic_repair_possible=False,
                repair="Expand relevant source metadata or establish an explicit verified group definition/relationship; never substitute another grouping label")
            continue
        def group_grain(expressions):
            fields = [ctx.shapes[value.ref].fields.get(value.name) if value.kind == "column" and value.ref in ctx.shapes else None
                      for value in expressions]
            return any(len(fields) == len(keys) and all(
                sum(bool(info and info.provenance and info.provenance <= origins) for info in fields) == 1 for origins in keys)
                for keys in key_sets)
        references = {}
        for node in operations:
            grouping = [named.expression for name in node.group_by for named in node.expressions if named.name == name]
            for named in node.expressions:
                expression = named.expression
                if expression.op not in {"avg", "median"} or expression.distinct: continue
                if (node.kind == "aggregate" and expression.kind == "aggregate" and node.group_by
                        and len(grouping) == len(node.group_by) and group_grain(grouping)
                        or expression.kind == "window" and not expression.order_by
                        and expression.frame_start is None and expression.frame_end is None and group_grain(expression.partition_by)):
                    references[(node.id, named.name)] = expression
        if not references:
            yield Diagnostic(constraint="grain_consistency", status=Status.INVALID, node=ctx.plan.output,
                reason="Group-relative comparison lacks an independent mean at the requested group grain",
                expected="Reference mean grouped by the complete inspected group identity", observed={"group": group,
                    "key_bindings": [[sorted(origins) for origins in keys] for keys in key_sets]},
                deterministic_repair_possible=False,
                repair="Preserve entity measures, compute the independent reference population at the requested group grain, join by verified keys and compare the two available values")
            continue
        from agent.verification.question_constraints import _predicate_facts
        from agent.verification.temporal_verifier import _atoms
        guaranteed, _ = _predicate_facts(ctx, atoms=lambda e, necessary=True: _atoms(ctx.plan, e, necessary=necessary))
        for request in requests:
            if request.group != group: continue
            found = False
            for node in operations:
                for expression in node.predicate.walk() if node.predicate else []:
                    if expression.op not in {"gt", "lt", "ge", "le"} or len(expression.args) != 2: continue
                    if not all(value.kind == "column" for value in expression.args): continue
                    left, right = [identity(value) for value in expression.args]
                    ref = references.get(right) or references.get(left)
                    direction = expression.op if right in references else {"gt": "lt", "lt": "gt", "ge": "le", "le": "ge"}[expression.op]
                    target = expression.args[0] if right in references else expression.args[1]
                    found |= bool((left in references) != (right in references) and direction == request.comparison
                        and ref and ref.op == request.operator and matching_measure(target, ref)
                        and requested_measure(target, request)
                        and _atoms(ctx.plan, expression) & guaranteed)
            if not found:
                yield Diagnostic(constraint="requirement_coverage", status=Status.INVALID, node=ctx.plan.output,
                    reason="Requested group reference is not consumed by its executable comparison",
                    expected="A guaranteed comparison between matching entity and independent group measures",
                    observed={"group": group, "operator": request.comparison, "reference_outputs": sorted(references)},
                    deterministic_repair_possible=False,
                    repair="Compare the same measure identities at the correct grains after a verified complete group-key join")
