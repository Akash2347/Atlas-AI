"""Small complete relational grammars bound exclusively to physical identifiers."""
from dataclasses import dataclass
import re

from agent.reasoning.analytical_ir import (
    AnalyticalPlan,
    col,
    Expression,
    NamedExpression,
    Node,
    OutputContract,
    OutputField,
    Requirement,
    SourceReference,
)
from agent.reasoning.clause_coverage import decompose_question


def ranking_policy_questions(question, schema, history=None):
    """Ask about multiple named ranking objectives before any model inference."""
    from agent.reasoning.deterministic_planner import words
    if history or re.search(r"\b(?:then|priority|primary|secondary|tie[- ]?break|weighted|weights?|ratio|combined|lexicographic)\b", question, re.I):
        return []
    match = re.fullmatch(r"(?:rank\s+.+?|(?:find|show|list|give(?:\s+me)?)\s+(?:the\s+)?(?:top|bottom)\s+\d+\s+.+?)\s+(?:based\s+on|using|by)\s+(.+?)[?.]*", question.strip(), re.I)
    if not match:
        return []
    criteria = re.split(r"\s+and\s+", match[1], flags=re.I)
    if len(criteria) < 2 or any(re.search(r"\b(?:show|list|find|return|where|above|below|over|under)\b|[<>=+*/]", value, re.I) for value in criteria):
        return []
    def tokens(value):
        return tuple(t[:-1] if len(t) > 3 and t.endswith("s") else t for t in words(value))
    generic = {"metric", "definition", "formula", "measure", "value", "average", "avg", "sum", "count", "total"}
    aliases = {}
    for identifier, text in (schema.get("verified_definitions") or {}).items():
        if re.search(r"\b(?:rank|sort|order)\b", text, re.I) and re.search(r"\b(?:then|priority|primary|secondary|weighted|weights?|lexicographic)\b", text, re.I):
            return []  # A supplied policy must be interpreted before asking again.
        prefix = re.split(r"\b(?:means|defined as|is)\b", text, maxsplit=1, flags=re.I)[0]
        names = [tokens(identifier)] + [tokens(value) for value in re.split(r"\bor\b|/", prefix, flags=re.I)]
        phrases = set(names)
        for name in names:
            if name and name[-1] not in generic: phrases.add(name[-1:])
            if len(name) > 1: phrases.add(name[-2:])
        aliases[identifier] = phrases - {()}
    bindings = []
    for criterion in criteria:
        target = tokens(criterion)
        matches = [(len(name), identifier) for identifier, names in aliases.items()
                   for name in names for i in range(len(target) - len(name) + 1) if target[i:i + len(name)] == name]
        longest = max((length for length, _ in matches), default=0)
        found = {identifier for length, identifier in matches if length == longest}
        if len(found) != 1:
            return []
        bindings.append(next(iter(found)))
    if len(set(bindings)) != len(bindings):
        return []
    return ["How should the requested ranking metrics be combined or prioritized? Specify an ordering priority or a defined combined score."]


def resolve_value_listing(question, schema, history=None):
    from agent.reasoning.deterministic_planner import PlanningDecision, source_aliases, words, resolve_scope
    from agent.reasoning.requirements import source_catalog, requirement_id
    from agent.verification.plan_verifier import type_family
    if history:
        return PlanningDecision()
    match = re.fullmatch(r"(?:show|list|display)(?:\s+me)?\s+(?:the\s+)?(?:all\s+available|all|available|distinct|unique)\s+(.+?)(?:\s+from\s+(.+))?",
                         question.strip().rstrip("?."), re.I)
    if not match:
        return PlanningDecision()
    def stems(tokens):
        return tuple(token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens)
    target = stems(words(match[1]))
    catalog = source_catalog(schema)
    scoped = resolve_scope(match[2], catalog, schema) if match[2] else catalog
    candidates = []
    for source, metadata in scoped:
        aliases = {stems(alias) for alias in source_aliases(source, metadata)}
        for name, info in (metadata.get("columns") or {}).items():
            column = stems(words(name))
            phrases = {column} | {alias + column for alias in aliases} | {column + alias for alias in aliases}
            if target in phrases:
                candidates.append((source, name, info))
    # Attribute retrieval is one bag projection when one inspected source
    # contains the complete requested field list. Consume the entire phrase.
    if not candidates:
        parts = re.split(r"\s*(?:,|\band\b|\b(?:in|for)\s+(?:each|every)\b|\bby\b)\s*", match[1], flags=re.I)
        if len(parts) < 2 or any(not part for part in parts):
            return PlanningDecision()
        complete = []
        for source, metadata in scoped:
            names = []
            for part in parts:
                fields = [name for name in metadata.get("columns", {}) if stems(words(name)) == stems(words(part))]
                if len(fields) != 1:
                    break
                names.append(fields[0])
            if len(names) == len(parts) and len(set(names)) == len(names):
                complete.append((source, metadata, names))
        if len(complete) != 1:
            return PlanningDecision()
        source, metadata, names = complete[0]
        distinct = bool(re.search(r"\b(?:distinct|unique)\b", question, re.I))
        rid, clauses = requirement_id(question), decompose_question(question)
        requirement = Requirement(id=rid, kind="output", text=question, evidence=question,
            outputs=names, source_clause_ids=[clause.id for clause in clauses])
        fields = [OutputField(name=name, dtype=type_family(metadata["columns"][name].get("type")
            if isinstance(metadata["columns"][name], dict) else metadata["columns"][name]), requirements=[rid]) for name in names]
        plan = AnalyticalPlan(version="2.1", question_clauses=clauses, requirements=[requirement], nodes=[
            Node(id="source", kind="source", source=source),
            Node(id="values", kind="project", inputs=["source"], duplicates="distinct" if distinct else "preserve",
                requirements=[rid], expressions=[NamedExpression(name=name, expression=col("source", name), requirements=[rid]) for name in names])],
            output="values", contract=OutputContract(fields=fields, grain=names if distinct else [], unique_grain=distinct))
        return PlanningDecision(plan=plan, strategy="attribute_projection")
    if len(candidates) != 1:
        return PlanningDecision()
    source, name, info = candidates[0]
    rid = requirement_id(question)
    clauses = decompose_question(question)
    requirement = Requirement(id=rid, kind="dimension", text=question, evidence=question,
        outputs=[name], source_clause_ids=[c.id for c in clauses])
    plan = AnalyticalPlan(version="2.1", question_clauses=clauses, requirements=[requirement],
        nodes=[Node(id="source", kind="source", source=source),
            Node(id="values", kind="project", inputs=["source"], duplicates="distinct", requirements=[rid],
                expressions=[NamedExpression(name=name, expression=col("source", name), requirements=[rid])])],
        output="values", contract=OutputContract(fields=[OutputField(name=name,
            dtype=type_family(info.get("type") if isinstance(info, dict) else info), requirements=[rid])], grain=[name], unique_grain=True))
    return PlanningDecision(plan=plan, strategy="distinct_values", ordering_summary="Listed distinct values from the uniquely resolved physical column; NULL values are preserved.")


@dataclass(frozen=True)
class PresenceRequest:
    entity: SourceReference
    present: SourceReference
    absent: SourceReference


_PRESENCE_GRAMMARS = (re.compile(
    r"(?:find|show|list|which)(?:\s+me)?\s+(?:all\s+)?(?P<entity>.+?)\s+"
    r"(?:(?:that|which)\s+)?(?:have|has|with)\s+(?P<present>.+?)\s+"
    r"(?:(?:but|and)\s+(?:(?:have|has)\s+)?no|(?:but\s+|and\s+)?without)\s+(?P<absent>.+)", re.I),)


def presence_request(question, schema):
    """Bind a complete membership expression to exact physical source aliases."""
    from agent.reasoning.deterministic_planner import source_aliases, words
    from agent.reasoning.requirements import source_catalog
    if any(character in question for character in "\"'`[]"):
        return None  # Quoted identifiers/values need the full interpretation path.
    matches = [match for grammar in _PRESENCE_GRAMMARS
               if (match := grammar.fullmatch(question.strip().rstrip("?."))) is not None]
    if len(matches) != 1:
        return None
    match, catalog = matches[0], list(source_catalog(schema))
    def stems(tokens):
        return tuple(token[:-1] if len(token) > 3 and token.endswith("s") else token for token in tokens)
    aliases = [(source, {stems(alias) for alias in source_aliases(source, metadata)}) for source, metadata in catalog]
    entities = [(source, names) for source, names in aliases if stems(words(match["entity"])) in names]
    if len(entities) != 1:
        return None
    entity, qualifiers = entities[0]
    def bind(phrase):
        tokens = stems(words(phrase))
        variants = [tokens]
        if tokens and tokens[0] in {"recorded", "matching", "any"}:
            variants.append(tokens[1:])
        if tokens and tokens[-1] in {"record", "row", "entry"}:
            variants.append(tokens[:-1])
        for variant in variants:
            exact = [source for source, names in aliases if source != entity and variant in names]
            if exact:
                return exact[0] if len(exact) == 1 else None
            # An explicitly named entity may qualify a related physical name.
            qualified = [source for source, names in aliases if source != entity and any(
                name[:len(prefix)] == prefix and name[len(prefix):] == variant and len(name) > len(prefix)
                for name in names for prefix in qualifiers)]
            if qualified:
                return qualified[0] if len(qualified) == 1 else None
        return None
    present, absent = bind(match["present"]), bind(match["absent"])
    if present is None or absent is None or present == absent:
        return None
    return PresenceRequest(entity, present, absent)


def resolve_presence_query(question, schema, history=None):
    from agent.reasoning.deterministic_planner import PlanningDecision, verified_keys
    from agent.reasoning.requirements import source_catalog, requirement_id
    from agent.reasoning.schema_repairs import lookup_column_maps
    from agent.verification.plan_verifier import type_family
    if history:
        return PlanningDecision()
    request = presence_request(question, schema)
    if request is None:
        return PlanningDecision()
    references = [request.entity, request.present, request.absent]
    if any(source.kind != request.entity.kind or source.kind == "sql" and source.source_id != request.entity.source_id for source in references):
        return PlanningDecision()
    catalog = {source.model_dump_json(): metadata for source, metadata in source_catalog(schema)}
    metadata = catalog[request.entity.model_dump_json()]
    keys = verified_keys(metadata)
    if not keys:
        return PlanningDecision()
    mappings = []
    for source in references[1:]:
        columns = set(catalog[source.model_dump_json()].get("columns", {}))
        candidates = [mapping for mapping in lookup_column_maps(schema, source, request.entity, columns, include_identity=False)
                      if any(set(mapping.values()) == set(key) and len(mapping) == len(key) for key in keys)]
        if len(candidates) != 1:
            return PlanningDecision()
        mappings.append(candidates[0])
    key = list(keys[0])
    if any(name not in metadata.get("columns", {}) for name in key):
        return PlanningDecision()
    rid = requirement_id(question)
    clauses = decompose_question(question)
    requirement = Requirement(id=rid, kind="missing", text=question, evidence=question, outputs=key,
        source_clause_ids=[clause.id for clause in clauses])
    nodes = [Node(id=identifier, kind="source", source=source, requirements=[rid])
             for identifier, source in zip(("n1", "n2", "n3"), references)]
    current = "n1"
    for identifier, right, kind, mapping in zip(("n4", "n5"), ("n2", "n3"), ("semi", "anti"), mappings):
        predicates = [Expression(kind="binary", op="eq", args=[col(current, owner), col(right, fact)]) for fact, owner in mapping.items()]
        predicate = predicates[0] if len(predicates) == 1 else Expression(kind="binary", op="and", args=predicates)
        # Keep all entity columns through membership joins: an inspected FK
        # may target a different unique key than the displayed primary key.
        nodes.append(Node(id=identifier, kind="join", join_type=kind, inputs=[current, right], predicate=predicate,
            expressions=[NamedExpression(name=name, expression=col(current, name), requirements=[rid]) for name in metadata["columns"]], requirements=[rid]))
        current = identifier
    fields = []
    for name in key:
        info = metadata["columns"][name]
        dtype = type_family(info.get("type") if isinstance(info, dict) else info)
        if dtype == "unknown":
            return PlanningDecision()
        fields.append(OutputField(name=name, dtype=dtype, nullable=not isinstance(info, dict) or info.get("nullable") is not False, requirements=[rid]))
    nodes.append(Node(id="n6", kind="project", inputs=[current], expressions=[NamedExpression(name=name, expression=col(current, name), requirements=[rid]) for name in key], requirements=[rid]))
    plan = AnalyticalPlan(version="2.1", question_clauses=clauses, requirements=[requirement], nodes=nodes, output="n6",
        contract=OutputContract(fields=fields, grain=key, unique_grain=True))
    return PlanningDecision(plan=plan, strategy="presence_absence")


SCHEMA_OPERATORS = (resolve_value_listing, resolve_presence_query)


def resolve_schema_operators(question, schema, history=None):
    from agent.reasoning.deterministic_planner import PlanningDecision
    for operator in SCHEMA_OPERATORS:
        decision = operator(question, schema, history)
        if decision.plan is not None or decision.questions:
            return decision
    return PlanningDecision()
