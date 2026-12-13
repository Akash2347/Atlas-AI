"""Conservative language-level operation facts, independent of business vocabulary."""
from dataclasses import dataclass
import re

from agent.verification.constraint_registry import Diagnostic, Status


@dataclass(frozen=True)
class SelectionFact:
    count: int
    ranking: bool
    per_group: bool
    dimension_text: str
    descending: bool | None = None
    position: str | None = None


_NUMBER_WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split(), range(1, 21)))
_TENS = dict(zip("thirty forty fifty sixty seventy eighty ninety".split(), range(30, 100, 10)))
_SCALES = {"thousand": 10**3, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_SMALL = r"(?:(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?|" + "|".join(_NUMBER_WORDS) + ")"
_HUNDREDS = r"(?:(?:one|two|three|four|five|six|seven|eight|nine)\s+hundred(?:\s+(?:and\s+)?" + _SMALL + r")?|" + _SMALL + ")"
_SCALED = _HUNDREDS + r"(?:\s+(?:" + "|".join(_SCALES) + r"))?"
_COUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+|" + _SCALED + r"(?:\s+(?:and\s+)?" + _SCALED + r")*)"


def _selection_count(text):
    parts = text.casefold().replace("-", " ").split()
    if text.replace(",", "").isdecimal():
        return int(text.replace(",", ""))
    total, group = 0, 0
    for part in parts:
        if part == "hundred": group *= 100
        elif part in _SCALES:
            total += group * _SCALES[part]
            group = 0
        else: group += _NUMBER_WORDS.get(part, _TENS.get(part, 0))
    return total + group


def selection_facts(question, schema=None):
    facts = []
    per_group = bool(re.search(r"\b(?:within|in|for)\s+(?:each|every)\b|\bper\s+", question, re.I))
    for match in re.finditer(r"\b(top|bottom|first|last)\s+(" + _COUNT + r")\b", question, re.I):
        tail = question[match.end():]
        if match[1].casefold() in {"first", "last"} and re.match(
                r"\s+(?:calendar\s+)?(?:seconds?|minutes?|hours?|days?|weeks?|months?|quarters?|years?)\b", tail, re.I):
            continue  # A temporal interval is not a row selection.
        if re.match(r"\s*(?:%|percent\b)", tail, re.I):
            continue  # A population fraction is not a literal row count.
        dimension = re.split(r"\b(?:based on|by|according to|ordered|sorted|from|in|within)\b", tail, maxsplit=1, flags=re.I)[0]
        ranking = match[1].lower() in {"top", "bottom"}
        direction = match[1].lower() == "top" if ranking else None
        if ranking and re.search(r"\b(?:lowest|least|smallest|worst)\b", dimension, re.I):
            direction = False
        facts.append(SelectionFact(_selection_count(match[2]), ranking, per_group, dimension.strip(), direction,
                                   match[1].casefold() if not ranking else None))
    for match in re.finditer(r"\b(" + _COUNT + r")\s+(highest|lowest|largest|smallest|best|worst|most|least)[-\s]", question, re.I):
        dimension = re.split(r"\b(?:based on|by|according to|ordered|sorted|from|in|within)\b", question[match.end():], maxsplit=1, flags=re.I)[0]
        facts.append(SelectionFact(_selection_count(match[1]), True, per_group, dimension.strip(), match[2].lower() in {"highest", "largest", "best", "most"}))
    for match in re.finditer(r"\b(" + _COUNT + r")\s+([^?.;]+?)\s+with\s+(?:the\s+)?(highest|lowest|largest|smallest|best|worst|most|least)\b", question, re.I):
        facts.append(SelectionFact(_selection_count(match[1]), True, per_group, match[2].strip(),
                                   match[3].casefold() in {"highest", "largest", "best", "most"}))
    # Singular extremum questions request one winner without spelling a count.
    # Multiple objectives require separate interpretation, not an invented score.
    extreme_words = r"highest|lowest|largest|smallest|best|worst|most|least"
    implicit = re.match(r"^\s*(?:which|what)\s+(.+?)\s+(?:has|is|had|was|generated|produced)\s+(?:the\s+)?(" + extreme_words + r")\b", question, re.I)
    if not facts and implicit and len(re.findall(r"\b(?:" + extreme_words + r")\b", question, re.I)) == 1:
        facts.append(SelectionFact(1, True, per_group, implicit[1], implicit[2].lower() in {"highest", "largest", "best", "most"}))
    grouped = re.match(r"^\s*(?:show|find|list|give(?:\s+me)?)\s+(?:the\s+)?(" + extreme_words + r")[-\s](.+?)\s+(?:in|within|for)\s+(?:each|every)\b", question, re.I)
    if not facts and grouped and schema is not None:
        candidate = SelectionFact(1, True, True, grouped[2], grouped[1].casefold() in {"highest", "largest", "best", "most"})
        from agent.verification.entity_grain import ranking_entities
        if list(ranking_entities(schema, [candidate])):
            facts.append(candidate)
    if not facts:
        for match in re.finditer(r"\b(most|least)-[^\W\d_]+\s+([^?.;]+)", question, re.I):
            dimension = re.split(r"\b(?:in|within|for|by)\b", match[2], maxsplit=1, flags=re.I)[0]
            facts.append(SelectionFact(1, True, per_group, dimension.strip(), match[1].casefold() == "most"))
    return list(dict.fromkeys(facts))


def _words(text):
    # Used only to match physical metadata names to an explicit requested label.
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word for word in re.findall(r"[^\W_]+", text.casefold())}


def partition_fields(ctx, node_id, question):
    """Resolve one explicit partition label against existing logical fields."""
    match = re.search(r"\b(?:(?:within|in|for)\s+(?:each|every)|per)\s+([^?.;]+?)[?.;]*$", question, re.I)
    if not match:
        return []
    from agent.reasoning.deterministic_planner import words
    target = words(match[1])
    shape = ctx.shapes[node_id]
    matches = [name for name, info in shape.fields.items() if words(name) == target
               or any(words(origin[3]) == target for origin in info.provenance)]
    return matches if len(matches) == 1 else []


def ranked_dimensions(question, schema):
    """Bind an exact ranking subject to one inspected dimension column."""
    from agent.reasoning.requirements import source_catalog
    from agent.verification.entity_grain import ranking_entities
    for fact in selection_facts(question, schema):
        if not fact.ranking or fact.per_group or list(ranking_entities(schema, [fact])):
            continue
        matches = [(source, name, metadata) for source, metadata in source_catalog(schema)
                   for name in metadata.get("columns", {}) if _words(name) == _words(fact.dimension_text)]
        if len(matches) == 1:
            yield fact, *matches[0]


def verify_ranked_dimension_grain(ctx):
    from agent.reasoning.graph_builder import column_identity
    from agent.reasoning.deterministic_planner import verified_keys
    indexed = {node.id: node for node in ctx.plan.nodes}
    ordering = final_order(ctx.plan)
    metrics = ([(ordering[0].expression.ref, ordering[0].expression.name)] if ordering and ordering[0].expression.kind == "column"
               else [(ctx.plan.output, name) for name in aggregate_output_names(ctx.plan)])
    for _, source, column, metadata in ranked_dimensions(ctx.question, ctx.schema):
        for reference, name in metrics:
            identity = column_identity(ctx.plan, reference, name)
            node = indexed.get(identity[0]) if identity else None
            if not node or node.kind != "aggregate":
                continue
            origins = []
            for named in node.expressions:
                if named.name not in node.group_by:
                    continue
                value = named.expression
                origin = column_identity(ctx.plan, value.ref, value.name) if value.kind == "column" else None
                producer = indexed.get(origin[0]) if origin else None
                origins.append((producer.source, origin[1]) if producer and producer.kind == "source" else None)
            wanted = (source, column)
            unique = any(set(key) == {column} for key in verified_keys(metadata))
            if wanted not in origins or any(origin != wanted and not (unique and origin and origin[0] == source) for origin in origins):
                yield Diagnostic(constraint="question_operations", status=Status.INVALID, node=node.id,
                    reason="The ranked aggregate does not have the explicitly requested dimension grain",
                    evidence=[f"Requested dimension: {source.table}.{column}"],
                    repair="Group the ranked metric by the requested inspected dimension; do not rank another entity and then display its dimension")


def aggregate_output_names(plan):
    indexed = {n.id: n for n in plan.nodes}
    def aggregate(node_id, name, visited=None):
        visited = set(visited or ())
        key = (node_id, name)
        if key in visited or node_id not in indexed:
            return False
        visited.add(key)
        node = indexed[node_id]
        expression = next((e.expression for e in node.expressions if e.name == name), None)
        if expression is None and len(node.inputs) == 1:
            return aggregate(node.inputs[0], name, visited)
        if expression and expression.kind == "column":
            return aggregate(expression.ref, expression.name, visited)
        return bool(expression and expression.kind == "aggregate")
    return [f.name for f in plan.contract.fields if aggregate(plan.output, f.name)]


def final_order(plan):
    indexed = {n.id: n for n in plan.nodes}
    node = indexed[plan.output]
    while True:
        if node.order_by:
            return node.order_by
        if len(node.inputs) != 1 or node.kind in {"aggregate", "join"}:
            return []
        node = indexed[node.inputs[0]]


def preserved_winner_order(ctx):
    """An inspected unique-key lookup may enrich one already selected winner.

    A final ORDER BY is immaterial for at most one row. Prove that bound from
    the actual ranked LIMIT and every intervening relational operation.
    """
    from agent.reasoning.graph_builder import ancestors, column_identity
    from agent.verification.plan_verifier import _join_pairs
    indexed = {n.id: n for n in ctx.plan.nodes}
    reachable = ancestors(ctx.plan, ctx.plan.output)
    def preserves(node_id, selected):
        if node_id == selected:
            return True
        node = indexed[node_id]
        if node.kind == "join":
            pairs = _join_pairs(node.predicate)
            if node.join_type in {"semi", "anti"}:
                return preserves(node.inputs[0], selected)
            for side, other, allowed in ((0, 1, {"inner", "left"}), (1, 0, {"inner", "right"})):
                columns = {e.name for pair in pairs for e in pair if e.ref == node.inputs[other]}
                if node.join_type in allowed and any(key <= columns for key in ctx.shapes[node.inputs[other]].keys):
                    if preserves(node.inputs[side], selected):
                        return True
            return False
        return node.kind in {"filter", "compare", "project", "derive", "sort", "limit", "output"} and len(node.inputs) == 1 and preserves(node.inputs[0], selected)
    for node in ctx.plan.nodes:
        if node.id not in reachable or node.limit != 1 or not preserves(ctx.plan.output, node.id):
            continue
        ordering = final_order(ctx.plan.model_copy(update={"output": node.id}))
        if not ordering or ordering[0].expression.kind != "column":
            continue
        value = ordering[0].expression
        identity = column_identity(ctx.plan, value.ref, value.name)
        producer = indexed.get(identity[0]) if identity else None
        metric = next((e for e in producer.expressions if e.name == identity[1]), None) if producer else None
        if metric and metric.expression.kind == "aggregate":
            return ordering
    return []


def verify_question_operations(ctx):
    yield from verify_ranked_dimension_grain(ctx)
    from agent.verification.result_verifier import proven_row_bound
    cap, bound = ctx.plan.contract.max_rows, proven_row_bound(ctx.plan)
    requested = [f.count for f in selection_facts(ctx.question, ctx.schema) if not f.per_group]
    if requested:
        bound = min(requested) if bound is None else min(bound, min(requested))
    if ctx.question and cap is not None and (bound is None or cap < bound):
        yield Diagnostic(constraint="question_operations", status=Status.INVALID,
            reason="An output row cap lacks a requested or proven bound",
            repair="Remove the unrequested output row cap; preserve analytical selection and use delivery pagination")
    from agent.reasoning.graph_builder import ancestors
    reachable = ancestors(ctx.plan, ctx.plan.output)
    operations = [n for n in ctx.plan.nodes if n.id in reachable]
    match = re.search(r"\b(?:sort(?:ed)?|order(?:ed)?)\s+by\s+(.+?)[?.!]*$", ctx.question, re.I)
    if match:
        from agent.reasoning.deterministic_planner import parse_order
        from agent.verification.question_constraints import metric_expression_identity
        indexed = {node.id: node for node in ctx.plan.nodes}
        node = indexed[ctx.plan.output]
        while not node.order_by and len(node.inputs) == 1 and node.kind not in {"aggregate", "join"}:
            node = indexed[node.inputs[0]]
        alternatives = [(node.order_by, ctx.shapes[node.id].fields, node.id, node.id)]
        from agent.reasoning.quantitative_semantics import quantitative_context
        if not node.order_by and any(fact["role"] in {"ordinal", "offset"} for fact in quantitative_context(ctx.question, ctx.schema)["quantities"]):
            from agent.reasoning.graph_builder import column_identity
            used = {column_identity(ctx.plan, value.ref, value.name) for operation in operations if operation.predicate
                    for value in operation.predicate.walk() if value.kind == "column"}
            alternatives = [(named.expression.order_by, ctx.shapes[operation.inputs[0]].fields, operation.inputs[0], operation.id)
                for operation in operations if len(operation.inputs) == 1 for named in operation.expressions
                if (operation.id, named.name) in used and named.expression.kind == "window"
                and named.expression.op == "row_number" and not named.expression.partition_by]
        comparisons = [(actual, parse_order(match[1].strip(), fields, reference), owner)
                       for actual, fields, reference, owner in alternatives]
        recognized = [(actual, expected, owner) for actual, expected, owner in comparisons if expected]
        if recognized and not any([(metric_expression_identity(ctx.plan, o.expression), o.descending) for o in actual[:len(expected)]] == [
                (metric_expression_identity(ctx.plan, o.expression), o.descending) for o in expected] for actual, expected, _ in recognized):
            yield Diagnostic(constraint="question_operations", status=Status.INVALID, node=recognized[0][2],
                reason="Output ordering differs from the explicit requested order",
                repair="Order the requested existing output aliases in their specified direction")
    from agent.verification.entity_grain import verify_entity_grain, ranking_entities, requested_entity_sources
    entities = [(source, metadata) for _, source, metadata in ranking_entities(ctx.schema, selection_facts(ctx.question, ctx.schema))]
    if any(n.kind == "aggregate" for n in operations):
        for entry in requested_entity_sources(ctx.schema, ctx.question):
            if entry not in entities:
                entities.append(entry)
    yield from verify_entity_grain(ctx, entities)
    from agent.verification.entity_grain import verify_requested_domain
    yield from verify_requested_domain(ctx)
    # "All records" has an explicit completeness meaning. A delivery page is
    # outside the graph and must never become a model-invented analytical cap.
    complete_records = re.search(r"\ball\s+(?:matching\s+)?(?:records|rows|entries)\b", ctx.question, re.I)
    if complete_records and not selection_facts(ctx.question, ctx.schema):
        node = next(n for n in ctx.plan.nodes if n.id == ctx.plan.output)
        indexed = {n.id: n for n in ctx.plan.nodes}
        while True:
            if node.limit is not None:
                yield Diagnostic(constraint="question_operations", status=Status.INVALID, node=node.id,
                    reason="An analytical row cap contradicts the request for all matching records",
                    repair="Remove the unrequested analytical limit; use result pagination outside the analytical graph")
            if len(node.inputs) != 1 or node.kind in {"aggregate", "join"}:
                break
            node = indexed[node.inputs[0]]
    scalar = re.match(r"^(?:what is|what's|calculate|compute)\s+(?:the\s+)?(?:overall\s+)?(?:average|mean|total|sum|minimum|maximum|min|max)\b", ctx.question.strip(), re.I)
    grouped_question = re.search(r"\b(?:by|per|each|every|across|grouped|monthly|yearly|daily|weekly)\b|\bover\s+time\b", ctx.question, re.I)
    output_shape = ctx.shapes.get(ctx.plan.output)
    if scalar and not grouped_question and output_shape and frozenset() not in output_shape.keys:
        yield Diagnostic(constraint="question_operations", status=Status.INVALID,
            reason="The question requests a scalar aggregate but the plan introduces an unrequested grouping grain",
            repair="Return the requested aggregate at global grain; do not group by identifiers unless the question requests a breakdown")
    ranking = bool(re.search(r"\brank\b", ctx.question, re.I) or any(f.ranking for f in selection_facts(ctx.question, ctx.schema)))
    metric_orders = set()
    from agent.reasoning.graph_builder import column_identity
    indexed = {n.id: n for n in ctx.plan.nodes}
    for term in final_order(ctx.plan):
        value = term.expression
        identity = column_identity(ctx.plan, value.ref, value.name) if value.kind == "column" else None
        producer = indexed.get(identity[0]) if identity else None
        field = next((e for e in producer.expressions if e.name == identity[1]), None) if producer else None
        if field and field.expression.kind == "aggregate": metric_orders.add(identity)
    priorities = r"\b(?:then|tie[- ]?break|followed by|primary|secondary|lexicographic)\b"
    policy = any(d.id in n.definitions and re.search(r"\b(?:rank|sort|order)\b", d.text, re.I) and re.search(priorities, d.text, re.I)
                 for n in ctx.plan.nodes for d in ctx.plan.definitions if d.origin in {"question", "context", "metadata"})
    if ranking and len(metric_orders) > 1 and re.search(r"\band\b|\bboth\b", ctx.question, re.I) and not re.search(priorities, ctx.question, re.I) and not policy:
        yield Diagnostic(constraint="business_definition", status=Status.UNRESOLVED,
            category="USER_AMBIGUITY",
            reason="How should the requested metrics be combined or prioritized for ranking?",
            repair="Specify ordering priority or an explicit combined-score definition; a model-selected priority is not evidence")
    for fact in selection_facts(ctx.question, ctx.schema):
        windows = [e for node in operations for named in node.expressions for e in named.expression.walk()
                   if e.kind == "window" and e.op in {"rank", "dense_rank", "row_number"}]
        limits = [node.limit for node in operations if node.limit is not None]
        ranked = {(node.id, named.name) for node in operations for named in node.expressions
            if named.expression.kind == "window" and named.expression.op == "row_number"
            and bool(named.expression.partition_by) == fact.per_group
            and (not fact.per_group or len(node.inputs) == 1
                 and len(partition_fields(ctx, node.inputs[0], ctx.question)) == 1
                 and [(e.ref, e.name) for e in named.expression.partition_by if e.kind == "column"]
                    == [(node.inputs[0], name) for name in partition_fields(ctx, node.inputs[0], ctx.question)]
                 and len(named.expression.partition_by) == 1)}
        from agent.verification.question_constraints import _predicate_facts, _token
        guaranteed, _ = _predicate_facts(ctx)
        bounded_ranks = {identity for op, value, identity in guaranteed if identity in ranked and (
            op == "le" and value == _token(fact.count) or op == "lt" and value == _token(fact.count + 1)
            or op == "eq" and fact.count == 1 and value == _token(1))}
        partition_selection = bool(bounded_ranks)
        if fact.ranking and re.search(r"\b(?:most|least)[-\s]+sold\b", ctx.question, re.I):
            from agent.verification.question_constraints import metric_resolution_evidence, metric_expression_identity
            from agent.reasoning.analytical_ir import Expression, col
            from agent.reasoning.requirements import source_catalog
            targets = {}
            for metric in metric_resolution_evidence(ctx.question + " total units sold", ctx.schema):
                labels = _words(metric["requested_metric"])
                if "sold" in labels and labels & {"unit", "quantity", "qty"}:
                    identity = metric_expression_identity(ctx.plan, Expression.model_validate(metric["expression"]), metric["source_bindings"])
                    targets[identity] = metric["requested_metric"]
            if not targets:
                for source, metadata in source_catalog(ctx.schema):
                    for name, info in metadata.get("columns", {}).items():
                        if not isinstance(info, dict): continue
                        labels = _words(info.get("description", ""))
                        from agent.verification.plan_verifier import type_family
                        if "sold" in labels and labels & {"unit", "quantity", "qty"} and type_family(info.get("type")) in {"integer", "number"}:
                            expression = Expression(kind="aggregate", op="sum", args=[col("quantity", name)])
                            targets[metric_expression_identity(ctx.plan, expression, source.model_dump(mode="json"))] = name
            if len(targets) != 1:
                yield Diagnostic(constraint="business_definition", status=Status.UNRESOLVED, category="USER_AMBIGUITY",
                    reason="Which inspected quantity measure establishes the requested sold-unit ranking?",
                    repair="Identify a source quantity meaning or verified sold-unit definition; transaction counts and text maxima are not evidence of units sold")
            else:
                orders = [named.expression.order_by[0] for node in operations for named in node.expressions
                          if (node.id, named.name) in bounded_ranks and named.expression.order_by]
                if not fact.per_group and not orders: orders = final_order(ctx.plan)[:1]
                if not any(metric_expression_identity(ctx.plan, order.expression) in targets for order in orders):
                    yield Diagnostic(constraint="question_operations", status=Status.INVALID,
                        reason="Sold-unit ranking does not order the evidence-bound quantity measure",
                        evidence=["Required quantity: " + next(iter(targets.values()))],
                        repair="Aggregate the source quantity and rank that aggregate within the requested partition")
        for node in operations:
            for named in node.expressions:
                if ((node.id, named.name) in bounded_ranks and fact.ranking and fact.descending is not None
                        and named.expression.order_by and named.expression.order_by[0].descending != fact.descending):
                    yield Diagnostic(constraint="question_operations", status=Status.INVALID, node=node.id,
                        reason="Rank window ordering direction contradicts the explicitly requested ranking",
                        repair="Preserve highest/lowest direction inside the selection window as well as in output ordering")
        if fact.per_group and not partition_selection or not fact.per_group and fact.count not in limits and not partition_selection:
            yield Diagnostic(constraint="question_operations", status=Status.INVALID,
                reason=f"The explicit requested selection of {fact.count} rows {'per group ' if fact.per_group else ''}has no matching executable limit/rank filter",
                repair="Preserve the requested selection with an explicit typed limit, or partitioned rank and rank predicate")
        ordering = final_order(ctx.plan)
        if fact.position == "last" and not ordering and not any(value.order_by for value in windows):
            yield Diagnostic(constraint="question_operations", status=Status.INVALID,
                reason="The requested last records have no executable ordering",
                repair="Use the requested ordering or an inspected unique key; a row limit alone cannot establish last records")
        if not ordering and fact.count == 1 and not fact.per_group:
            ordering = preserved_winner_order(ctx)
        if fact.ranking and not ordering and not windows:
            yield Diagnostic(constraint="question_operations", status=Status.INVALID,
                reason="The requested ranking has no executable metric ordering", repair="Add ordering on the verified requested metric")
        elif fact.ranking and ordering and fact.descending is not None and ordering[0].descending != fact.descending:
            yield Diagnostic(constraint="question_operations", status=Status.INVALID,
                reason="The output ordering direction contradicts the explicitly requested ranking", repair="Preserve highest/lowest direction on the requested metric")
        if not fact.ranking or not fact.dimension_text:
            continue
        requested = _words(fact.dimension_text)
        candidates = set()
        metadata = list((ctx.schema.get("excel") or {}).values())
        for db in ((ctx.schema.get("sql") or {}).get("databases") or {}).values():
            metadata.extend((db.get("tables") or {}).values())
        for table in metadata:
            for name, info in (table.get("columns") or {}).items():
                from agent.verification.plan_verifier import type_family
                if _words(name) <= requested and type_family(info.get("type") if isinstance(info, dict) else info) == "string":
                    candidates.add(name)
        shape = ctx.shapes.get(ctx.plan.output)
        projected = {entry[3] for field in shape.fields.values() for entry in field.provenance} if shape else set()
        for name in sorted(candidates - projected):
            from agent.verification.requirement_coverage import missing_field_diagnostic
            missing = missing_field_diagnostic(ctx, name, constraint="question_operations")
            yield Diagnostic(constraint="question_operations", status=Status.INVALID, node=missing.node,
                reason=f"Explicitly requested ranking label {name} is absent from the verified output",
                evidence=missing.evidence,
                repair="Include the discovered label, using only verified relationships when a join is required")
