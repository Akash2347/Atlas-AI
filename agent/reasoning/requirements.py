"""One structured requirements+graph proposal using the existing schema model."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import re
from time import perf_counter

from agent.runtime.execution_budget import active_budget
from agent.runtime.reasoning_cache import fingerprint, ReasoningCache
from config import SCHEMA_CONTEXT_TTL_SECONDS

_PHYSICAL_SCHEMAS = ReasoningCache(capacity=64, ttl=SCHEMA_CONTEXT_TTL_SECONDS)

from agent.reasoning.analytical_ir import (AnalyticalPlan, Node, SourceReference, Requirement,
    OutputContract, OutputField, Expression, NamedExpression, col)
from agent.verification.plan_verifier import type_family
from agent.reasoning.clause_coverage import decompose_question, clause_diagnostics, migrate_legacy_associations, ClauseAssociationError


def requirement_id(text):
    return "req_" + hashlib.sha256(text.strip().encode()).hexdigest()[:12]


def question_clauses(question):
    # Do not split AND inside filters, ranges, identifiers, or arithmetic.
    return [c.text for c in decompose_question(question)]


def source_catalog(schema):
    sources = []
    for dbid, db in ((schema.get("sql") or {}).get("databases") or {}).items():
        for name, metadata in (db.get("tables") or {}).items():
            sources.append((SourceReference(kind="sql", source_id=str(dbid), table=name), metadata))
    for name, metadata in (schema.get("excel") or {}).items():
        sources.append((SourceReference(kind="excel", source_id=name, table=name), metadata))
    return sources


def physical_schema(schema):
    """Serialize authoritative metadata once, without samples or advisory prose."""
    key = fingerprint(schema)
    cached = _PHYSICAL_SCHEMAS.get(key)
    if cached is not None:
        budget = active_budget.get()
        if budget:
            budget.resource_metrics["planning_schema_cache_hits"] = budget.resource_metrics.get("planning_schema_cache_hits", 0) + 1
        return cached
    physical = {"sql": {"databases": {}}, "excel": {}, "verified_definitions": schema.get("verified_definitions") or {}}
    def unique(values):
        return list({json.dumps(value, sort_keys=True): value for value in values}.values())
    physical["verified_relationships"] = unique(schema.get("verified_relationships", []))
    if schema.get("temporal_metadata"):
        physical["temporal_metadata"] = schema["temporal_metadata"]
    for dbid, db in ((schema.get("sql") or {}).get("databases") or {}).items():
        tables = {}
        for name, table in (db.get("tables") or {}).items():
            columns = table.get("columns", {})
            tables[name] = {
                **({"description": table["description"]} if table.get("description") else {}),
                **({"row_grain": table["row_grain"]} if table.get("row_grain") else {}),
                "columns": {c: ({key: info[key] for key in ("type", "unit", "description", "aggregation", "allowed_aggregations", "computed", "aliases", "grain") if key in info}
                    if any(key in info for key in ("unit", "description", "aggregation", "allowed_aggregations", "computed", "aliases", "grain")) else info.get("type"))
                    if isinstance(info, dict) else info for c, info in columns.items()},
                "primary_key": [c for c, info in columns.items() if isinstance(info, dict) and info.get("pk", info.get("primary_key", False))],
                "primary_key_unique": table.get("primary_key_is_unique", True),
                "not_null": [c for c, info in columns.items() if isinstance(info, dict) and info.get("nullable") is False],
                "unique_keys": unique([key.get("column_names", []) for key in (table.get("unique_constraints") or []) if not key.get("is_filtered")]),
                "unique_keys_status": table.get("unique_constraints_status", "unavailable" if table.get("unique_constraints", []) is None else "verified")}
        physical["sql"]["databases"][dbid] = {"dialect": db.get("dialect"), "tables": tables, "relationships": unique(db.get("relationships", []))}
    for name, table in (schema.get("excel") or {}).items():
        physical["excel"][name] = {**{key: table[key] for key in ("description", "row_grain") if key in table}, "columns": {c: {"type": info.get("type") if isinstance(info, dict) else info,
            **({"nullable": info["nullable"]} if isinstance(info, dict) and "nullable" in info else {}),
            **({key: info[key] for key in ("unit", "description", "aggregation", "allowed_aggregations", "computed", "aliases", "grain") if key in info} if isinstance(info, dict) else {})}
            for c, info in (table.get("columns") or {}).items()},
            "unique_constraints": unique(table.get("unique_constraints") or [])}
    _PHYSICAL_SCHEMAS.put(key, physical)
    return physical


def normalize_grouping_wire(payload):
    """Lossless normalization of explicit model grouping expressions to IR aliases.

    No grouping or metric is guessed: only a supplied immediate-input column
    with a matching requested output field may become a missing projection.
    The strict IR and all schema constraints still run afterwards.
    """
    contract = {f.get("name"): f for f in payload.get("contract", {}).get("fields", []) if isinstance(f, dict)}
    normalized = 0
    for node in payload.get("nodes", []):
        if node.get("kind") != "aggregate" or len(node.get("inputs", [])) != 1:
            continue
        expressions = node.setdefault("expressions", [])
        for index, grouping in enumerate(node.get("group_by", [])):
            if not isinstance(grouping, dict):
                continue
            expression = Expression.model_validate(grouping)
            matching = [e["name"] for e in expressions if e.get("expression") == grouping]
            if len(matching) == 1:
                node["group_by"][index] = matching[0]
            elif expression.kind == "column" and expression.ref == node["inputs"][0] and expression.name in contract and not any(e.get("name") == expression.name for e in expressions):
                expressions.insert(index, {"name": expression.name, "expression": grouping,
                                          "requirements": contract[expression.name].get("requirements", [])})
                node["group_by"][index] = expression.name
            else:
                continue  # Strict validation rejects the unresolved representation.
            normalized += 1
    return normalized


def normalize_expression_wire(payload):
    """Normalize explicit operator syntax without adding units or operands."""
    from agent.compilation.operator_registry import ARITY, UNARY, AGGREGATES, valid_signature
    count = 0
    def visit(value):
        nonlocal count
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            for item in list(value.values()):
                visit(item)
            if (value.get("kind") == "date" and value.get("op") is None and isinstance(value.get("value"), str)
                    and not any(value.get(key) for key in ("ref", "name", "args", "unit", "partition_by", "order_by"))):
                from datetime import datetime
                try:
                    datetime.fromisoformat(value["value"])
                except ValueError:
                    pass  # Relative date words still need an executable interpretation.
                else:
                    value["kind"] = "literal"  # A supplied constant, not a date operation.
                    count += 1
            operator = value.get("op")
            if not isinstance(operator, str):
                return
            if (value.get("kind") == "binary" and operator in AGGREGATES
                    and isinstance(value.get("args"), list) and valid_signature("aggregate", operator, len(value["args"]))
                    and not any(value.get(key) for key in ("partition_by", "order_by", "unit", "ref", "name"))
                    and value.get("frame_start") is None and value.get("frame_end", 0) == 0):
                value["kind"] = "aggregate"
                count += 1
            if operator in UNARY and value.get("kind") == "binary" and isinstance(value.get("args"), list) and len(value["args"]) == 1:
                value["kind"] = "unary"
                count += 1
            if operator not in {"date_trunc", "date_part", "date_add", "date_diff", "date_parse"}:
                return
            if value.get("kind") not in {"date", "aggregate", "unary", "binary"} or any(
                    value.get(key) for key in ("partition_by", "order_by", "distinct")):
                return
            args = value.get("args", [])
            if not isinstance(args, list):
                return
            if operator != "date_parse" and len(args) == ARITY[operator] + 1:
                units = [(i, str(arg.get("value", "")).casefold().removesuffix("s"))
                    for i, arg in enumerate(args) if isinstance(arg, dict) and arg.get("kind") == "literal"]
                units = [(i, unit) for i, unit in units if unit in {"day", "week", "month", "quarter", "year", "hour", "minute"}]
                if len(units) == 1 and value.get("unit") in (None, units[0][1]):
                    index, unit = units[0]
                    value["unit"] = unit
                    value["args"] = args[:index] + args[index + 1:]
                    count += 1
            if value["kind"] != "date":
                value["kind"] = "date"
                count += 1
    visit(payload)
    return count


def normalize_output_reference(payload):
    """Bind an undeclared output only to the sole sink matching its contract."""
    nodes = payload.get("nodes", [])
    if not isinstance(nodes, list) or not nodes or not all(isinstance(n, dict) and isinstance(n.get("id"), str)
            and isinstance(n.get("inputs", []), list) for n in nodes):
        return 0
    indexed = {n["id"]: n for n in nodes}
    output = payload.get("output")
    if not isinstance(output, (str, type(None))) or len(indexed) != len(nodes) or output in indexed:
        return 0
    dependencies = [dep for n in nodes for dep in n.get("inputs", [])]
    if not all(isinstance(dep, str) and dep in indexed for dep in dependencies):
        return 0
    sinks = set(indexed) - set(dependencies)
    if len(sinks) != 1:
        return 0
    sink = next(iter(sinks))
    node, visited = indexed[sink], set()
    while not node.get("expressions"):
        if node["id"] in visited or node.get("kind") not in {"sort", "limit", "filter", "compare", "output"} or len(node.get("inputs", [])) != 1:
            return 0
        visited.add(node["id"])
        node = indexed[node["inputs"][0]]
    contract = payload.get("contract")
    if not isinstance(node["expressions"], list) or not isinstance(contract, dict) or not isinstance(contract.get("fields"), list):
        return 0
    fields = [e.get("name") for e in node["expressions"] if isinstance(e, dict)]
    expected = [f.get("name") for f in contract["fields"] if isinstance(f, dict)]
    if not all(isinstance(name, str) for name in fields + expected):
        return 0
    grouping = node.get("group_by", []) if node.get("kind") == "aggregate" else []
    if not isinstance(grouping, list) or not all(isinstance(name, str) for name in grouping):
        return 0
    # A declared grouping key is a logical output even when its projection is
    # missing. Bind the sole graph sink, then let typed schema/grain repair
    # validate and expose that already declared key. No output is executed here.
    if not expected or len(fields) != len(set(fields)) or set(fields) | set(grouping) != set(expected):
        return 0
    payload["output"] = sink
    return 1  # Strict graph/requirement/schema verification still follows.

def normalize_contract_aliases(payload):
    """Align a single unmatched contract alias to the sole unmatched graph output."""
    nodes = payload.get("nodes", [])
    contract = payload.get("contract")
    output_id = payload.get("output")
    if not isinstance(nodes, list) or not isinstance(contract, dict) or not isinstance(output_id, str):
        return 0
    indexed = {n["id"]: n for n in nodes if isinstance(n, dict) and isinstance(n.get("id"), str)}
    if output_id not in indexed or any(output_id in n.get("inputs", []) for n in nodes if isinstance(n, dict)):
        return 0
    node, visited = indexed[output_id], set()
    while not node.get("expressions"):
        if node["id"] in visited or node.get("kind") not in {"sort", "limit", "filter", "compare", "output"} or len(node.get("inputs", [])) != 1:
            return 0
        visited.add(node["id"])
        nxt = node["inputs"][0]
        if nxt not in indexed:
            return 0
        node = indexed[nxt]
    expressions = node.get("expressions")
    fields = contract.get("fields")
    if not isinstance(expressions, list) or not isinstance(fields, list) or len(expressions) != len(fields):
        return 0
    actual_names = [e.get("name") for e in expressions if isinstance(e, dict)]
    expected_names = [f.get("name") for f in fields if isinstance(f, dict)]
    if len(actual_names) != len(expressions) or len(expected_names) != len(fields):
        return 0
    if len(set(actual_names)) != len(actual_names) or len(set(expected_names)) != len(expected_names):
        return 0
    missing_in_output = [name for name in expected_names if name not in actual_names]
    extra_in_output = [name for name in actual_names if name not in expected_names]
    if len(missing_in_output) != 1 or len(extra_in_output) != 1:
        return 0
    old_name, new_name = missing_in_output[0], extra_in_output[0]
    for field in fields:
        if field.get("name") == old_name:
            field["name"] = new_name
    if isinstance(contract.get("grain"), list):
        contract["grain"] = [new_name if g == old_name else g for g in contract["grain"]]
    for req in payload.get("requirements", []):
        if isinstance(req, dict) and isinstance(req.get("outputs"), list):
            req["outputs"] = [new_name if o == old_name else o for o in req["outputs"]]
    return 1

def _legacy_deterministic_plan(question, schema, *, allow_named_count=False):
    """Intentionally narrow complete grammar: never consume only part of a question."""
    text = question.strip().rstrip("?.").strip()
    text = re.sub(r"^(?:calculate|compute)\s+(?:the\s+)?", "", text, flags=re.I)
    matches = []
    from agent.reasoning.deterministic_planner import source_aliases, verified_keys
    for source, metadata in source_catalog(schema):
        aliases = {re.escape(source.table)} | {
            r"[\s_]*".join(re.escape(word) for word in alias)
            for alias in source_aliases(source, metadata)}
        table = "(?:" + "|".join(sorted(aliases, key=len, reverse=True)) + ")"
        columns = metadata.get("columns") or {}
        operation = None
        field = None
        groups = []
        suffix = r"(?:\s+(?:grouped\s+by|by)\s+(?P<groups>.+))?"
        count_match = re.fullmatch(rf"(?:count (?:all )?(?:rows|records) (?:in|from)|how many (?:rows|records) (?:are )?in)\s+[`\"\[]?{table}[`\"\]]?" + suffix, text, re.I)
        if not count_match and allow_named_count and verified_keys(metadata):
            # Count a physically identified, keyed source at explicit column
            # grain. The existing full-column grammar rejects leftover clauses.
            count_match = re.fullmatch(rf"count\s+[`\"\[]?{table}[`\"\]]?\s+(?:grouped\s+by|by)\s+(?P<groups>.+)", text, re.I)
        if count_match:
            operation = "count"
            grouping = count_match.group("groups")
        elif re.fullmatch(rf"(?:show|list|select) (?:all )?(?:rows|records|\*) (?:from|in)\s+[`\"\[]?{table}[`\"\]]?", text, re.I):
            operation = "project"
            grouping = None
        else:
            for name, info in columns.items():
                match = re.fullmatch(rf"(sum|average|avg|min|max|minimum|maximum)(?: of)?\s+[`\"\[]?{re.escape(name)}[`\"\]]?\s+(?:from|in)\s+[`\"\[]?{table}[`\"\]]?" + suffix, text, re.I)
                if match:
                    operation = {"average": "avg", "minimum": "min", "maximum": "max"}.get(match[1].lower(), match[1].lower())
                    field = name
                    grouping = match.group("groups")
                    break
        if operation:
            if grouping:
                # Complete dynamic identifier grammar; no leftover user clause is ignored.
                alternatives = "|".join(re.escape(c) for c in sorted(columns, key=len, reverse=True))
                if not re.fullmatch(rf"(?:{alternatives})(?:\s*(?:,|\band\b)\s*(?:{alternatives}))*", grouping, re.I):
                    continue
                position = 0
                while position < len(grouping):
                    found = [c for c in columns if grouping[position:position + len(c)].casefold() == c.casefold()
                             and (position + len(c) == len(grouping) or re.match(r"\s*(?:,|\band\b)", grouping[position + len(c):], re.I))]
                    if len(found) != 1:
                        groups = []
                        break
                    groups.append(found[0]); position += len(found[0])
                    separator = re.match(r"\s*(?:,|\band\b)\s*", grouping[position:], re.I)
                    if separator:
                        position += len(separator[0])
                if not groups or len(set(groups)) != len(groups):
                    continue
            matches.append((source, metadata, operation, field, groups))
    if len(matches) != 1:
        return None
    source, metadata, operation, field, groups = matches[0]
    rid = requirement_id(question)
    req = Requirement(id=rid, kind="output" if operation == "project" else "metric", text=question, evidence=question)
    nodes = [Node(id="source", kind="source", source=source)]
    if operation == "project":
        expressions = [NamedExpression(name=name, expression=col("source", name), requirements=[rid])
                       for name in metadata["columns"]]
        nodes.append(Node(id="answer", kind="output", inputs=["source"], expressions=expressions, requirements=[rid]))
        fields = [OutputField(name=name, dtype=type_family(info.get("type") if isinstance(info, dict) else info), requirements=[rid])
                  for name, info in metadata["columns"].items()]
    else:
        name = "count" if operation == "count" else operation + "_" + field
        while name in groups:
            name = "_" + name
        expression = Expression(kind="aggregate", op=operation, args=[col("source", field)] if field else [])
        nodes.append(Node(id="answer", kind="aggregate", inputs=["source"],
                          expressions=[NamedExpression(name=c, expression=col("source", c), requirements=[rid]) for c in groups]
                          + [NamedExpression(name=name, expression=expression, requirements=[rid])],
                          group_by=groups, grain=groups, requirements=[rid], nulls="ignore"))
        dtype = "integer" if operation == "count" else "number"
        if operation in {"min", "max"}:
            info = metadata["columns"][field]
            dtype = type_family(info.get("type") if isinstance(info, dict) else info)
        fields = [OutputField(name=c, dtype=type_family(metadata["columns"][c].get("type") if isinstance(metadata["columns"][c], dict) else metadata["columns"][c]), requirements=[rid]) for c in groups]
        fields += [OutputField(name=name, dtype=dtype, requirements=[rid],
                              nullable=operation != "count")]
    req.outputs = [f.name for f in fields]
    clauses = decompose_question(question)
    req.source_clause_ids = [c.id for c in clauses]
    return AnalyticalPlan(version="2.1", question_clauses=clauses, requirements=[req], nodes=nodes, output="answer", contract=OutputContract(fields=fields, grain=groups, unique_grain=bool(groups)))


def deterministic_plan(question, schema):
    from agent.reasoning.deterministic_planner import resolve_deterministic
    return resolve_deterministic(question, schema).plan


def normalize_requirement_semantics(plan):
    """Separate explicit row selections from temporal intervals without adding intent."""
    from agent.reasoning.question_operations import selection_facts
    from agent.reasoning.quantitative_semantics import temporal_facts
    changed = False
    for requirement in plan.requirements:
        if requirement.kind != "time":
            continue
        selections = selection_facts(requirement.text)
        if selections and not temporal_facts(requirement.text) and not re.search(
                r"\b(?:time|date|daily|weekly|monthly|yearly|hourly|calendar|fiscal)\b", requirement.text, re.I):
            requirement.kind = "ranking" if any(fact.ranking for fact in selections) else "output"
            changed = True
    return changed


PROPOSAL_PROMPT = """Return ONE minified AnalyticalPlan v2.1 JSON (no whitespace outside strings), with output and contract last. No SQL, prose, private reasoning, alternatives or repeated subproblems. Omit defaults/empty fields and question_clauses; the server attaches original clauses.
Analyze only the current question and its server-owned clauses. Conversation is supporting context only for explicit follow-ups; never import unrelated historical requirements. Resolve supported metrics using the supplied inspected evidence. Repair structural defects autonomously. Missing semantic evidence remains a declared unresolved definition; never ask the user to construct a plan or invent a formula.
Implement metric_resolutions at the requested grain. metric_resolution_outcomes states execution policy, not structural proof. Inferred metrics require explicit permission; ambiguous/unsupported meanings cannot execute. Model assertions cannot authorize formulas. Propose missing expressions in the existing typed graph; preserve dimensions and outputs.

REQUIREMENTS: Cover every question clause and applicable user context. Requirements have id,kind,text,evidence,source_clause_ids from clauses[].id; evidence is a brief clause/definition citation and may paraphrase. Use req_ IDs (e.g. req_1) for requirements/references. Put business-definition IDs in definitions; clause IDs are separate. Metadata adds no requests.

GRAPH: Use short node IDs n1,n2,... and those exact IDs in inputs, refs and output. Emit physical source nodes first, then operations in topological order. Every input must name an already emitted node; never use self references or forward dependencies. Sources use source:{kind,source_id,table}; other nodes have explicit inputs. Columns are {kind:column,ref:n1,name:field}, where n1 is an immediate input ID. Calculations use {kind:aggregate,op,args} or the typed expression kind. expressions contains {name:alias,expression}. group_by/grain are non-aggregate dimension aliases projected by that node, never metric aliases. Scalar requests have no unrequested grouping. entity_grain_evidence requires complete inspected entity keys, not display names.

JOINS: Use complete inspected keys and inputs:[left,right]. ON uses predicate:{kind:binary,op:eq,args:[left_key,right_key]}; expressions project columns, never the predicate. Carry all later fields. Later references use projected join fields, not ancestors. Do not add duplicate joins to expose missing fields. Aggregate independent facts before joining. Semi/anti joins implement presence/absence and project only left fields. Unfiltered entity reports preserve the entity roster through optional LEFT measure joins. Preserve NULLs/missing rows; no invented zeros.

AGGREGATION LEVELS: Use a separate node for each grain. A group average of entity totals requires entity totals first, then AVG of those totals by the group key; AVG of raw observations has different weights. Carry every grouping key as a projected output. Compute reference populations before comparison filters. Combine independent grouped results with explicit joins on complete group keys, then compare their available output fields. HAVING is a filter after aggregation. Never nest aggregate/window calls in one expression; use dependency stages. Full-partition window averages use frame_start:null,frame_end:null; ordered row frames require a verified unique order.

OUTPUT: Set output to the final executable nodes[].id, never "contract", "contract.fields" or a column alias. contract.fields includes requested labels,metrics,dtype,requirements. Preserve filters, dates, grain, comparisons, ordering, windows and requested limits; add no analytical cap. Sort nodes require order_by:[{expression:{kind:column,ref:n2,name:metric_alias},descending:true}]; use false for ascending. Sort computed metrics at their producing output, not raw inputs. Node definitions references declared plan.definitions IDs, never output aliases. Distinct-value listings use project duplicates:distinct without extra metrics. Ordinary previews may use inspected keys; key order is not chronology.

EVIDENCE: Question, user context, verified metadata, then unambiguous schema. Never invent columns, relationships, formulas, weights, thresholds, units or periods. Metadata definitions use exact id,origin:metadata,text:"",evidence:"verified metadata". Do not request supplied definitions. Material unknowns use origin:unresolved and concise grouped questions. Exploratory is the only policy; disclose low-risk presentation choices. Text dates require declared YYYY-MM-DD parsing.

REPAIR: Repair affected nodes/descendants; preserve other operations and every clause/literal. also_affects_nodes share the diagnostic. Compute defined metrics BEFORE thresholds at complete entity grain. Never echo the rejected graph unchanged. reconstruction_context requests a different complete graph because the rejected graph omitted executable operations; preserve its requirements and grounded definitions. Return a complete canonical plan."""


class RequirementExtractor:
    def __init__(self, provider):
        self.provider = provider
        self.last_normalizations = 0
        self.last_plan = None
        self.metric_resolutions = []
        self.last_proposal = None
        self.proposal_outputs = []
        self.context_diagnostics = []
        self.repair_failures = []
        self.output_exhaustions = 0

    def _capture_proposal(self, raw, *, partial=False):
        import os
        if os.getenv("ATLAS_DEBUG_ERRORS") != "1" or not raw:
            return
        self.proposal_outputs.append(raw)
        # Private operational evidence; never mounted by the HTTP application.
        from pathlib import Path
        from uuid import uuid4
        from config import DB_PATH
        import logging
        budget = active_budget.get()
        try:
            directory = Path(DB_PATH).parent / "analysis_proposals"
            directory.mkdir(parents=True, exist_ok=True)
            if len(list(directory.glob("*.json"))) >= max(1, int(os.getenv("ATLAS_DIAGNOSTIC_MAX_FILES", "256"))):
                return
            destination = directory / (uuid4().hex + ".json")
            temporary = destination.with_suffix(".tmp")
            encoded = json.dumps({"request_id": budget.request_id if budget else None,
                "raw_proposal": raw, "partial": partial}, ensure_ascii=False, allow_nan=False)
            if len(encoded.encode("utf8")) > max(1024, int(os.getenv("ATLAS_DIAGNOSTIC_MAX_BYTES", "2097152"))):
                return
            temporary.write_text(encoded, encoding="utf8")
            temporary.replace(destination)
        except (OSError, ValueError) as exc:
            logging.getLogger("atlas.performance").warning("proposal_evidence_unavailable error_type=%s", type(exc).__name__)

    def propose(self, question, schema, history=None, *, previous=None, diagnostics=None, mode="exploratory", clarifications=None):
        from agent.verification.question_constraints import metric_resolution_schema
        schema = metric_resolution_schema(question, schema)
        self.metric_resolutions = schema.get("metric_resolutions", [])
        context_started = perf_counter()
        budget = active_budget.get()
        compact_wire = getattr(self.provider, "compact_planning", False) is True
        mode = "exploratory"
        from agent.planner import QueryPlanner
        if not QueryPlanner._is_contextual_followup(question) and not clarifications and "\nClarification supplied by user: " not in question:
            history = []
        clauses = [c.model_dump() for c in decompose_question(question)]
        from agent.reasoning.planning_context import select_planning_schema
        authorized_schema = schema
        from agent.verification.question_constraints import aggregate_definition_bindings
        from agent.verification.constraint_registry import AggregateBinding
        required_sources = [binding.source for binding, _ in aggregate_definition_bindings(question, schema) if isinstance(binding, AggregateBinding)]
        # Physical candidates are alternatives, not mandatory cross-source
        # dependencies. A selected graph fixes their physical source boundary.
        selected = ([n.source for n in previous.nodes if n.source] if isinstance(previous, AnalyticalPlan) else
            [source for source, _ in source_catalog(select_planning_schema(question, schema, history=history, compact=compact_wire))])
        selected = {source.model_dump_json() for source in selected}
        required_sources += [SourceReference.model_validate(source) for metric in self.metric_resolutions
                             for source in metric["source_bindings"].values() if metric["resolution_type"] != "physical_measure"
                             or SourceReference.model_validate(source).model_dump_json() in selected]
        missing = set()
        if isinstance(previous, AnalyticalPlan):
            required_sources += [n.source for n in previous.nodes if n.source]
            # Only failed physical references justify adding candidate sources.
            # A missing derived alias is a dataflow defect, not a reason to pin
            # an entire relationship component into every subsequent prompt.
            failed = {d.node for d in diagnostics or [] if d.constraint == "schema_reference"}
            catalog = source_catalog(schema)
            from agent.reasoning.schema_repairs import missing_physical_references
            missing = {name for _, name in missing_physical_references(previous, schema, question, nodes=failed)}
            required_sources += [s for s, m in catalog if missing.intersection(m.get("columns", {}))]
        if isinstance(previous, AnalyticalPlan) and not missing:
            from agent.reasoning.planning_context import _select_sources
            schema = _select_sources(schema, {(s.kind, s.source_id, s.table) for s in required_sources})
        else:
            schema = select_planning_schema(question, schema, history=history, required_sources=required_sources,
                compact=compact_wire)
        available = {source.model_dump_json() for source, _ in source_catalog(schema)}
        self.metric_resolutions = [metric for metric in self.metric_resolutions if all(
            SourceReference.model_validate(source).model_dump_json() in available for source in metric["source_bindings"].values())]
        physical = physical_schema(schema)
        sources = {f"s{i}": source.model_dump(mode="json") for i, (source, _) in enumerate(
            sorted(source_catalog(authorized_schema), key=lambda entry: entry[0].model_dump_json()))}
        from agent.reasoning.quantitative_semantics import request_now, quantitative_context
        payload = {"question": question, "clauses": clauses, "schema": physical,
                   "time_context": request_now().isoformat(),
                   "conversation": (history or [])[-8:], "mode": mode}
        if self.metric_resolutions:
            payload["metric_resolutions"] = self.metric_resolutions
        outcomes = [outcome for outcome in schema.get("metric_resolution_outcomes", []) if all(
            SourceReference.model_validate(source).model_dump_json() in available
            for source in outcome["source_scope"].values())]
        if outcomes:
            payload["metric_resolution_outcomes"] = [{key: value[key] for key in
                ("requested_metric", "outcome", "semantic_state", "execution_authorized")} for value in outcomes
                if value["outcome"] != "RESOLVED_VERIFIED" or value["candidate_expression"]["kind"] != "column"]
            if not payload["metric_resolution_outcomes"]:
                payload.pop("metric_resolution_outcomes")
        if schema.get("metric_resolution_failures"):
            payload["metric_resolution_failures"] = schema["metric_resolution_failures"]
        if clarifications:
            from agent.reasoning.ambiguity_resolver import ClarificationResponse
            payload["clarifications"] = [ClarificationResponse.model_validate(item).model_dump(mode="json") for item in clarifications]
        quantities = quantitative_context(question, schema)
        if quantities["quantities"] or quantities["temporal"]:
            payload["quantitative_context"] = {name: [{key: value for key, value in fact.items() if value is not None and key != "text"}
                for fact in quantities[name]] for name in ("quantities", "temporal")}
        bindings = [binding.model_dump(mode="json", exclude_defaults=True)
                    for binding, _ in aggregate_definition_bindings(question, schema) if isinstance(binding, AggregateBinding)]
        if bindings:
            payload["metric_bindings"] = bindings
        periods = re.findall(r"\b(?:this|current|last|past|previous)\s+(?:(?:\d+|one|two|three|four|six|twelve)\s+)?(?:days?|weeks?|months?|years?)\b", question, re.I)
        if periods:
            payload["temporal_evidence"] = {"explicit_periods": periods,
                "typed_date_candidates": [{"source": source.model_dump(mode="json"), "column": name}
                    for source, metadata in source_catalog(schema) for name, info in metadata.get("columns", {}).items()
                    if type_family(info.get("type") if isinstance(info, dict) else info) in {"date", "datetime"}],
                "instruction": "Represent requested periods with executable date predicates or a date-ordered comparison. A previous-period alias is not a date condition. Different periods of one bound measure use that same measure source, not unrelated facts. Preserve entity keys and calendar-period grain for window comparisons; do not compare all-time totals."}
        from agent.reasoning.calendar_comparison import calendar_operation_scope
        operation = calendar_operation_scope(schema, question) if not history else None
        if operation:
            policy, layout = operation
            payload["calendar_comparison_evidence"] = {
                "metric": policy.metric.model_dump(mode="json", exclude_defaults=True), "unit": policy.unit,
                "comparison": policy.comparison, "entity_keys": list(layout.entity_keys), "fact_keys": list(layout.fact_keys),
                "date_column": layout.date_column,
                "current_range": {"gte": policy.current.isoformat(), "lt": policy.following.isoformat()},
                "previous_range": {"gte": policy.previous.isoformat(), "lt": policy.current.isoformat()},
                "instruction": "Compare these two independently aggregated complete-period metrics at entity grain. Preserve NULLs; do not add unrelated metrics or facts.",
                "disclosure": policy.disclosure}
        from agent.reasoning.question_operations import selection_facts
        from dataclasses import asdict
        selections = selection_facts(question, schema)
        if selections:
            payload["selection_evidence"] = [dict(asdict(fact), operation="partitioned_rank" if fact.per_group
                else "sort_limit" if fact.ranking else "preview") for fact in selections]
        from agent.verification.entity_grain import requested_entity_sources
        from agent.reasoning.deterministic_planner import verified_keys
        entities = requested_entity_sources(schema, question)
        if entities:
            payload["entity_grain_evidence"] = [{"source": source.model_dump(mode="json"),
                "inspected_unique_keys": [list(key) for key in verified_keys(metadata)]}
                for source, metadata in entities]
        from agent.reasoning.question_operations import ranked_dimensions
        dimensions = list(ranked_dimensions(question, schema))
        if dimensions:
            payload["dimension_grain_evidence"] = [{"source": source.model_dump(mode="json"), "column": column,
                "required_grouping": [column]} for _, source, column, _ in dimensions]
        if previous:
            payload["previous_plan"] = previous.model_dump(mode="json", exclude_defaults=True) if isinstance(previous, AnalyticalPlan) else previous
            if isinstance(previous, AnalyticalPlan):
                old = payload["previous_plan"]
                if old.get("question_clauses") == clauses:
                    old.pop("question_clauses")  # Identical server-owned clauses already occur above.
                for definition in old.get("definitions", []):
                    if (definition.get("origin") == "metadata" and definition.get("id") in physical["verified_definitions"]
                            and definition.get("text") == physical["verified_definitions"][definition["id"]]):
                        definition["text"] = ""  # Exact authoritative text remains in the lookup catalog.
        if diagnostics:
            failures = [d.model_dump(mode="json", exclude_none=True, exclude_defaults=True) for d in diagnostics]
            if self.repair_failures:
                payload["prior_repair_failures"] = list(self.repair_failures)
            if failures not in self.repair_failures:
                self.repair_failures.append(failures)
            if isinstance(previous, AnalyticalPlan):
                from agent.verification.plan_verifier import verify_plan
                _, context = verify_plan(previous, schema, question, history)
                payload["repair_context"] = {
                    "required_output_columns": [field.name for field in previous.contract.fields],
                    "operations": {node.id: {
                        "inputs": node.inputs,
                        "available_columns": {dep: sorted(context.shapes[dep].fields) for dep in node.inputs},
                        "output_columns": sorted(context.shapes[node.id].fields),
                        "grouping_keys": node.group_by,
                        "expression_categories": {named.name: named.expression.category for named in node.expressions},
                        "lineage": {name: sorted(info.provenance) for name, info in context.shapes[node.id].fields.items()},
                        "consumers": [n.id for n in previous.nodes if node.id in n.inputs],
                    } for node in previous.topological() if any(d.node == node.id for d in diagnostics)},
                }
            # Repeated expressions can produce the same diagnostic. Send each
            # complete fact once, omitting null/default wire fields. Evidence,
            # requirement associations and distinct failures are retained.
            unique = {}
            previous_nodes = {n.id: n for n in previous.nodes} if isinstance(previous, AnalyticalPlan) else {}
            for diagnostic in diagnostics:
                value = diagnostic.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
                node = previous_nodes.get(diagnostic.node)
                repeated = f"Operation {node.id}: {node.kind}; inputs={node.inputs}" if node else None
                duplicate_facts = {repeated, "Checked the final output contract and supplied definitions"}
                binding = diagnostic.aggregate_binding
                if binding is not None:
                    duplicate_facts.update({f"Definition: {binding.definition}",
                        f"Required expression: {binding.operator}({binding.source.table}.{binding.column})",
                        f"Authorized source: {binding.source.source_id}"})
                evidence = [item for item in value.get("evidence", []) if item not in duplicate_facts]
                if evidence: value["evidence"] = evidence
                else: value.pop("evidence", None)
                if value.get("repair") == "Correct the affected operation using physical schema evidence, or provide the missing definition":
                    value.pop("repair")  # Already stated by the canonical repair instructions.
                identity = {k: v for k, v in value.items() if k != "node"} if value.get("node") else value
                key = json.dumps(identity, sort_keys=True)
                if key in unique and value.get("node") and value["node"] != unique[key].get("node"):
                    others = unique[key].setdefault("also_affects_nodes", [])
                    if value["node"] not in others: others.append(value["node"])
                else:
                    unique.setdefault(key, value)
            payload["repair_diagnostics"] = list(unique.values())
            constraints = {d.constraint for d in diagnostics}
            incomplete = ({"schema_reference", "entity_grain", "question_values"} <= constraints
                or {"schema_reference", "time_window"} <= constraints
                    and bool(constraints & {"dependency_validity", "join_relationship"})
                or {"time_window", "join_relationship"} <= constraints)
            if isinstance(previous, AnalyticalPlan) and incomplete:
                # Disconnected temporal comparisons and missing entity/filter
                # operations need a different graph, not another alias edit.
                # Repeating the invalid graph encouraged verbatim repairs.
                # Retain interpretation/definitions and all diagnostics, but
                # request a new candidate from authoritative schema/question.
                rejected = payload.pop("previous_plan")
                payload["reconstruction_context"] = {
                    "reason": "The rejected graph omits required executable dependencies or predicates",
                    "requirements": rejected["requirements"],
                    "definitions": rejected.get("definitions", []),
                    "rejected_operations": rejected["nodes"],
                    "output_contract": rejected["contract"],
                    "instruction": "Build a different complete graph satisfying every diagnostic; do not reproduce the rejected operations"}
        self.last_proposal = None
        from agent.verification.question_constraints import question_filter_hints
        hints = question_filter_hints(question, schema)
        if hints:
            payload["unbound_question_filters"] = hints
        from agent.verification.question_constraints import requested_calendar_grain
        unit = requested_calendar_grain(question)
        if unit:
            payload["calendar_breakdown"] = {"unit": unit, "requires_full_calendar_period": True,
                "typed_date_candidates": [{"source": source.model_dump(mode="json"), "column": name}
                    for source, metadata in source_catalog(schema) for name, info in metadata.get("columns", {}).items()
                    if type_family(info.get("type") if isinstance(info, dict) else info) in {"date", "datetime"}]}
        repairable = set()
        if compact_wire:
            from agent.reasoning.planning_wire import COMPACT_PROMPT, compact_plan, compact_node, proposal_schema, VERSION, PATCH_VERSION
            prompt = COMPACT_PROMPT
            payload["clauses"] = [{"id": index, "text": clause["text"]} for index, clause in enumerate(clauses)]
            if isinstance(previous, AnalyticalPlan):
                if "previous_plan" in payload:
                    payload["previous_plan"] = compact_plan(previous, sources)
                failures = diagnostics or []
                failed = {d.node for d in failures if d.node}
                # Global semantics/contract errors need the full interpretation.
                # A local patch can preserve the entire unaffected graph exactly.
                indexed = {node.id: node for node in previous.nodes}
                # Reuse the same physical/derived distinction for patch scope.
                from agent.reasoning.schema_repairs import missing_physical_references
                failed.update(origin for origin, _ in missing_physical_references(previous, authorized_schema, question,
                    nodes={d.node for d in failures if d.constraint == "schema_reference"}, context=context))
                if failures and all(d.node in indexed for d in failures):
                    from agent.reasoning.graph_builder import affected_nodes
                    repairable = (affected_nodes(previous, failed) | {dep for key in failed for dep in indexed[key].inputs}) - {
                        key for key, node in indexed.items() if node.kind == "source" and key not in failed}
                    if len(repairable) >= len(previous.nodes):
                        repairable = set()
                    else:
                        payload.pop("previous_plan", None)
                        payload.pop("reconstruction_context", None)
                        payload["repairable_nodes"] = sorted(repairable)
                        payload["repair_operations"] = [compact_node(node, sources) for node in previous.topological() if node.id in repairable]
                        payload["repair_requirements"] = previous.model_dump(mode="json", exclude_defaults=True)["requirements"]
                        payload["repair_contract"] = previous.contract.model_dump(mode="json", exclude_defaults=True)
                        from agent.reasoning.graph_builder import ancestors
                        from agent.reasoning.planning_context import _select_sources
                        boundary = {dep for node in previous.nodes if node.id in repairable for dep in node.inputs if dep not in repairable}
                        payload["boundary_schemas"] = {key: {
                            "fields": {name: {"dtype": field.dtype, "nullable": field.nullable,
                                "provenance": sorted(field.provenance)} for name, field in context.shapes[key].fields.items()},
                            "keys": [sorted(key) for key in context.shapes[key].keys],
                        } for key in sorted(boundary)}
                        dependencies = set().union(*(ancestors(previous, key) for key in failed))
                        physical_sources = {node.source.model_dump_json() for node in previous.nodes if node.id in dependencies and node.source}
                        selected = {(source.kind, source.source_id, source.table) for source, _ in source_catalog(authorized_schema)
                                    if source.model_dump_json() in physical_sources}
                        # Physical-reference failures may already have expanded
                        # candidates/bridges beyond the rejected graph ancestry.
                        if not any(d.constraint == "schema_reference" for d in failures):
                            schema = _select_sources(authorized_schema, selected)
                        payload["schema"] = physical_schema(schema)
            grammar = proposal_schema(patch=bool(repairable), node_ids=tuple(node.id for node in previous.nodes) if repairable else ())
            payload["reply_format"] = PATCH_VERSION if repairable else VERSION
            def annotate_sources(physical):
                for identifier, source in sources.items():
                    table = (physical.get("sql", {}).get("databases", {}).get(source["source_id"], {}).get("tables", {}).get(source["table"])
                             if source["kind"] == "sql" else physical.get("excel", {}).get(source["source_id"]))
                    if table is not None: table["ref"] = identifier
            def candidate_catalog(selected):
                included = {(source.kind, source.source_id, source.table) for source, _ in source_catalog(selected)}
                catalog = {"sql": {}, "excel": {}}
                for key, source in sources.items():
                    if (source["kind"], source["source_id"], source["table"]) in included: continue
                    if source["kind"] == "sql":
                        catalog["sql"].setdefault(source["source_id"], {})[key] = source["table"]
                    else:
                        catalog["excel"][key] = source["source_id"]
                if catalog["sql"] or catalog["excel"]:
                    catalog["instruction"] = "These discovered s# addresses omit column metadata. Reference missing dependencies explicitly for schema expansion; do not invent business definitions."
                    return catalog
            annotate_sources(payload["schema"])
            candidates = candidate_catalog(schema)
            if candidates: payload["source_candidates"] = candidates
            # Stable schema first permits provider KV-prefix reuse for unchanged
            # metadata. Question/history/repair state remain strictly per request.
            payload = {"schema": payload.pop("schema"), **payload}
        else:
            prompt, grammar = PROPOSAL_PROMPT, AnalyticalPlan.model_json_schema()
        from agent.llm_provider import ModelOutputTruncated
        from agent.llm_provider import analysis_context_budget, ModelContextExceeded
        from agent.runtime.structured_output import ModelOutputRepetition
        def encode():
            return json.dumps(payload, default=str, separators=(",", ":"))
        from config import ATLAS_PLANNING_MAX_TOKENS, ATLAS_REPAIR_MAX_TOKENS
        allowance = (ATLAS_REPAIR_MAX_TOKENS if repairable else ATLAS_PLANNING_MAX_TOKENS) if compact_wire else None
        if compact_wire and self.output_exhaustions:
            from config import ATLAS_REASONING_MAX_TOKENS
            allowance = max(allowance, ATLAS_REASONING_MAX_TOKENS)
            payload["output_capacity"] = allowance
        request = encode()
        capacity = analysis_context_budget(prompt, request, max_output_tokens=allowance)
        if capacity["reason"] != "fits":
            compact = select_planning_schema(question, authorized_schema, history=history,
                                             required_sources=required_sources, compact=True)
            # Keep whole tables and all shortest relationship paths, never cut
            # columns out of a table or remove an operation from a repair graph.
            payload["schema"] = physical_schema(compact)
            if compact_wire: annotate_sources(payload["schema"])
            included = {s.model_dump_json() for s, _ in source_catalog(compact)}
            omitted = [s.model_dump(mode="json") for s, _ in source_catalog(authorized_schema) if s.model_dump_json() not in included]
            if compact_wire:
                candidates = candidate_catalog(compact)
                if candidates: payload["source_candidates"] = candidates
                else: payload.pop("source_candidates", None)
            elif omitted:
                payload["source_candidates"] = {"omitted_sources": omitted,
                    "instruction": "If a required field or relationship is missing, reference its discovered source. Resolution diagnostics expand context before execution; never invent columns or definitions."}
            request = encode()
            capacity = analysis_context_budget(prompt, request, max_output_tokens=allowance)
        self.context_diagnostics.append(capacity)
        if budget:
            budget.record_stage("planning_context_preparation", perf_counter() - context_started)
        if capacity["reason"] != "fits":
            raise ModelContextExceeded(
                f"Planning context requires {capacity['required_tokens']} tokens; configured capacity is "
                f"{capacity['configured_context_window']} ({capacity['input_token_estimate']} input, "
                f"{capacity['input_headroom_tokens']} input headroom, {capacity['reserved_output_tokens']} reserved output, "
                f"128 safety). No required schema was truncated.", capacity)
        try:
            raw = self.provider.generate_analysis(prompt, request, grammar)
        except (ModelOutputTruncated, ModelOutputRepetition) as exc:
            if isinstance(exc, ModelOutputTruncated): self.output_exhaustions += 1
            self._capture_proposal(exc.partial_output, partial=True)
            raise
        self._capture_proposal(raw)
        with budget.stage("structured_output_parsing") if budget else nullcontext():
            return self._parse_proposal(raw, question, authorized_schema, history, clauses, mode,
                                        sources=sources, previous=previous, repairable=repairable)

    def _parse_proposal(self, raw, question, schema, history, clauses, mode, *, sources, previous, repairable):
        payload = json.loads(raw)
        self.last_proposal = payload if isinstance(payload, dict) else None
        compact = isinstance(payload, dict) and "wire_version" in payload
        patch = compact and payload.get("wire_version") == "atlas.patch.v1"
        if compact:
            from agent.reasoning.planning_wire import expand_plan
            payload = expand_plan(payload, sources, clauses, previous=previous, repairable=repairable)
            self.last_proposal = payload
        self.last_normalizations = (normalize_expression_wire(payload) + normalize_grouping_wire(payload)
            + normalize_output_reference(payload)+ normalize_contract_aliases(payload)) if isinstance(payload, dict) else 0
        if isinstance(payload, dict):
            payload.setdefault("version", "2.1")
            # Clause context is owned by the request, not an optional model echo.
            # Requirement associations still must reference these actual IDs.
            payload["question_clauses"] = clauses
            # The application owns the verification mode. The LLM may omit
            # it, but must never explicitly override the active policy.
            supplied_mode = payload.get("mode")
            if supplied_mode is not None and supplied_mode != mode:
                raise ValueError("Model attempted to change analytical verification mode")
            payload["mode"] = mode
            from agent.reasoning.graph_builder import resolve_duplicate_bindings
            budget = active_budget.get()
            with budget.stage("candidate_repair") if budget else nullcontext():
                bound = resolve_duplicate_bindings(payload, schema, question, history)
            if bound is not None:
                payload = bound.model_dump(mode="json")
                self.last_normalizations += 1
        plan = AnalyticalPlan.model_validate_json(json.dumps(payload))
        from agent.reasoning.ambiguity_resolver import ground_verified_definitions
        plan = ground_verified_definitions(plan, schema, question, history)
        self.last_normalizations += int(normalize_requirement_semantics(plan))
        from agent.reasoning.planning_wire import materialize_columns
        with budget.stage("deterministic_ir_construction") if budget else nullcontext():
            original_ids = {node.id for node in previous.nodes} if patch else set()
            mutable = repairable | {node.id for node in plan.nodes if node.id not in original_ids} if patch else None
            plan = materialize_columns(plan, schema, question, history, mutable=mutable, sources=sources)
        self.last_plan = plan
        # The model cannot switch strict/exploratory policy.
        if plan.mode != mode:
            raise ValueError("Model attempted to change analytical verification mode")
        if plan.version == "2.0":
            plan.version = "2.1"  # Fresh proposals must supply explicit associations.
        problems = clause_diagnostics(plan, question)
        if problems:
            raise ClauseAssociationError(plan, problems)
        # Normalize requirement identities independently of the model's naming choices.
        remap = {r.id: requirement_id(json.dumps([r.kind, sorted(r.source_clause_ids), r.text, sorted(r.outputs)])) for r in plan.requirements}
        if len(set(remap.values())) != len(remap):
            raise ValueError("Duplicate analytical requirements")
        for requirement in plan.requirements:
            requirement.id = remap[requirement.id]
        for node in plan.nodes:
            node.requirements = [remap.get(r, r) for r in node.requirements]
            for expression in node.expressions:
                expression.requirements = [remap.get(r, r) for r in expression.requirements]
        for field in plan.contract.fields:
            field.requirements = [remap.get(r, r) for r in field.requirements]
        for definition in plan.definitions:
            definition.requirements = [remap.get(r, r) for r in definition.requirements]
        return plan
