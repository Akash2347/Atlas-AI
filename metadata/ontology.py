"""Domain templates propose meanings; the existing resolver validates physical formulas."""
from __future__ import annotations

from copy import deepcopy
import itertools
import json
import logging
import re

from pydantic import Field

from agent.reasoning.analytical_ir import SourceReference, StrictModel
from agent.reasoning.deterministic_planner import words
from agent.reasoning.requirements import source_catalog
from agent.runtime.reasoning_cache import fingerprint
from agent.verification.constraint_registry import AggregateBinding
from agent.verification.question_constraints import aggregate_definition_bindings

LOG = logging.getLogger("atlas.performance")


def runtime_diagnostics():
    from config import ATLAS_FINANCIAL_ONTOLOGY_CONFIG_SOURCE
    return {"enabled": enabled(), "configuration_source": ATLAS_FINANCIAL_ONTOLOGY_CONFIG_SOURCE,
            "packs": [{"id": p["pack_id"], "version": p["version"]} for p in packs()]}


def metric_intelligence_diagnostics():
    return {"enabled": enabled(), "configuration_source": __import__("config").ATLAS_FINANCIAL_ONTOLOGY_CONFIG_SOURCE,
            "packs": [{"id": p["pack_id"], "version": p["version"]} for p in all_packs()]}


class OperandBinding(StrictModel):
    role: str
    source: SourceReference
    column: str
    expression_sql: str | None = None
    derived: bool = False
    evidence_refs: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class GroundingProposal(StrictModel):
    concept_id: str
    template_id: str
    candidate_expression: str = Field(min_length=1, max_length=16384)
    bindings: list[OperandBinding] = Field(min_length=1, max_length=8)
    assumptions: list[str] = Field(min_length=1, max_length=16)
    evidence_refs: list[str] = Field(min_length=1, max_length=16)


class GroundingResponse(StrictModel):
    proposals: list[GroundingProposal] = Field(default_factory=list, max_length=8)


def all_packs():
    # Packs are deployment-owned code, never uploaded metadata or model output.
    from metadata.metric_intelligence import registry
    return list(registry().packs())


def packs():
    # Compatibility view for the existing financial configuration/API.
    return all_packs()


def context(question):
    terms = words(question)
    source_listing = bool(re.search(r"\b(?:records?|rows?|entries?)\b.*\b(?:from|in)\b", question, re.I))
    matches = []
    for pack in all_packs():
        for concept in pack["concepts"]:
            for alias in concept["aliases"]:
                alias_terms = words(alias)
                if source_listing and len(alias_terms) == 1:
                    continue
                matches.extend((pack, concept, alias, i, i + len(alias_terms))
                    for i in range(len(terms)) if terms[i:i + len(alias_terms)] == alias_terms)
    found = [(pack, concept, alias) for pack, concept, alias, start, end in matches
             if not any(other_start <= start and end <= other_end and other_end - other_start > end - start
                        for _, _, _, other_start, other_end in matches)]
    return list({concept["id"]: (pack, concept, alias) for pack, concept, alias in found}.values())


def enabled():
    from config import ATLAS_FINANCIAL_ONTOLOGY_ENABLED
    return ATLAS_FINANCIAL_ONTOLOGY_ENABLED


def schema_fingerprint(schema):
    def physical(value):
        if isinstance(value, dict):
            return {key: physical(item) for key, item in value.items() if key not in {"semantic_hints", "sample_rows"}}
        if isinstance(value, list):
            return [physical(item) for item in value]
        return value
    return fingerprint(physical({key: schema.get(key, {}) for key in ("sql", "excel")}))


def _compatible_units(dimensions, expected, pack):
    return len(dimensions) == len(expected) and all(
        any(term in pack["units"].get(family, []) and power == exponent for family, exponent in expected.items())
        for term, power in dimensions.items())


def compatible_evidence(question, evidence):
    valid, failures = [], []
    for metric in evidence:
        incompatible = [(pack, concept) for pack, concept, alias in context(question)
            if set(words(alias)) <= set(words(metric["requested_metric"])) and metric.get("unit_dimensions") is not None
            and not _compatible_units(metric["unit_dimensions"], concept["unit_dimensions"], pack)
            and metric["unit_dimensions"] not in concept.get("reported_unit_dimensions", [])]
        if incompatible:
            failures.append({"requested_metric": metric["requested_metric"], "definition": metric["definition"],
                "concept_id": incompatible[0][1]["id"], "reasons": ["Inspected metric units contradict the requested concept: " +
                    json.dumps(metric["unit_dimensions"], sort_keys=True)]})
        else:
            valid.append(metric)
    return valid, failures


def _role_matches(name, info, role):
    from agent.verification.plan_verifier import type_family
    if not isinstance(info, dict):
        info = {"type": info}
    if type_family(info.get("type")) not in set(role.get("value_types", ("integer", "number"))):
        return False
    if info.get("primary_key", info.get("pk", False)) and not role.get("allow_identifier"):
        return False
    terms = set(words(name))
    if terms.intersection(role["exclude"]):
        return False
    aliases = info.get("aliases")
    texts = [name, info.get("description", ""), *(aliases if isinstance(aliases, list) else [])]
    return any(set(words(alias)) <= set(words(text)) for alias in role["aliases"] for text in texts if isinstance(text, str))


def _has_role_evidence(name, info, role, source, schema):
    if _role_matches(name, info, role):
        return True
    from agent.verification.question_constraints import metric_resolution_evidence
    for metric in metric_resolution_evidence(" ".join(role["aliases"]), schema):
        expression = metric["expression"]
        if expression.get("kind") == "aggregate" and expression.get("op") == "sum" and len(expression.get("args", [])) == 1:
            expression = expression["args"][0]
        if (metric["semantic_state"] == "VERIFIED" and expression.get("kind") == "column" and expression.get("name") == name
                and metric["source_bindings"].get(expression.get("ref")) == source.model_dump(mode="json")):
            return True
    return False


def _selected_schema(question, schema):
    from agent.reasoning.planning_context import select_planning_schema, _select_sources
    routed = {("sql", source_id, table) for source_id, database in schema.get("sql", {}).get("databases", {}).items()
              for table in database.get("routing_selected_tables", [])}
    return _select_sources(schema, routed) if routed else select_planning_schema(question, schema)


def _extract_additive_inner(formula: str) -> str | None:
    """Extract inner row expression from an additive SUM(...) template formula."""
    text = formula.strip()
    if not re.match(r"^SUM\s*\(", text, re.I) or not text.endswith(")"):
        return None
    depth = 0
    for idx, ch in enumerate(text):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0 and idx != len(text) - 1:
                return None
    open_idx = text.find("(")
    return text[open_idx + 1:-1].strip() if open_idx != -1 and depth == 0 else None


def _dependency_bindings_for_role(question, schema, pack, concept, role, source, table, qualifier, concept_index, visiting):
    """Resolve a role via declared concept dependencies when no direct column matches."""
    role_spec = pack["roles"][role]
    role_dims = role_spec.get("unit_dimensions")
    if not role_dims:
        return []
    single_schema = deepcopy(schema)
    single_schema["sql"] = (
        {"databases": {source.source_id: {**schema["sql"]["databases"][source.source_id], "tables": {source.table: table}}}}
        if source.kind == "sql" else {"databases": {}}
    )
    single_schema["excel"] = {source.source_id: table} if source.kind == "excel" else {}

    derived_options = []
    for dep_id in concept.get("dependencies", ()):
        if dep_id in visiting or dep_id not in concept_index:
            continue
        dep_pack, dep_concept = concept_index[dep_id]
        if not _compatible_units(dep_concept.get("unit_dimensions", {}), role_dims, pack):
            continue
        dep_alias = dep_concept["aliases"][0]
        for dep_template in dep_concept.get("templates", ()):
            if qualifier and dep_template.get("qualifier") and dep_template["qualifier"] not in qualifier:
                continue
            dep_records = _resolve_template_on_source(
                dep_alias, single_schema, dep_pack, dep_concept, dep_alias, dep_template,
                source, table, qualifier, concept_index, visiting | {dep_id}
            )
            for rec in dep_records:
                dep_formula = re.split(r"\bmeans\b|\bis defined as\b|=", rec["definition"], maxsplit=1, flags=re.I)[-1].strip()
                inner_sql = _extract_additive_inner(dep_formula)
                if not inner_sql:
                    continue
                derived_options.append(OperandBinding(
                    role=role,
                    source=source,
                    column=f"__dep__{dep_id}__{dep_template['id']}",
                    expression_sql=f"({inner_sql})",
                    derived=True,
                    evidence_refs=list(rec.get("evidence_refs", [])),
                    assumptions=[f"{dep_concept['label']} grounded as {dep_formula}", *rec.get("assumptions", [])],
                ))
    return derived_options


def _validate(question, schema, pack, concept, alias, template, bindings, assumptions, evidence_refs, target_source=None):
    """Reuse numeric, unit, expression and relationship checks; never register approval."""
    from sqlglot import exp
    from agent.verification.question_constraints import metric_resolution_evidence, metric_unit_dimensions
    def reject(reason):
        LOG.info("ontology_candidate_validation concept=%s template=%s valid=false reason=%s", concept["id"], template["id"], reason)
        return None
    catalog = {source.model_dump_json(): (source, table) for source, table in source_catalog(schema)}
    if set(bindings) != set(template["operands"]):
        return reject("required_operands_mismatch")
    if bindings:
        sources = {binding.source.model_dump_json() for binding in bindings.values()}
        if len(sources) != 1 or not sources <= catalog.keys():
            return reject("source_or_relationship_not_established")
        operand_signatures = [binding.expression_sql if binding.derived else binding.column for binding in bindings.values()]
        if len(set(operand_signatures)) != len(bindings):
            return reject("distinct_semantic_operands_required")
        source, table = catalog[next(iter(sources))]
    else:
        if target_source is None or target_source.model_dump_json() not in catalog:
            return reject("source_or_relationship_not_established")
        source, table = catalog[target_source.model_dump_json()]
    dialect = schema.get("sql", {}).get("databases", {}).get(source.source_id, {}).get("dialect")
    dialect = "tsql" if dialect == "mssql" else dialect
    fields = table.get("columns", {})
    qualifier = set(words(alias)).intersection(pack.get("qualifiers", []))
    if qualifier and template.get("qualifier") and template["qualifier"] not in qualifier:
        return reject("accounting_basis_mismatch")
    substitutions = {}
    units, grains = set(), set()
    extra_assumptions = []
    for role, binding in bindings.items():
        if binding.derived and binding.expression_sql:
            substitutions[role] = binding.expression_sql
            extra_assumptions.extend(binding.assumptions)
            continue
        if binding.column not in fields:
            return reject("operand_not_inspected")
        info = fields[binding.column]
        info = info if isinstance(info, dict) else {"type": info}
        if set(words(binding.column)).intersection(pack["roles"][role]["exclude"]):
            return reject("misleading_operand_role")
        if any(_role_matches(binding.column, info, pack["roles"][other]) for other in pack["roles"][role].get("incompatible_roles", [])):
            return reject("conflicting_semantic_role")
        if (pack["roles"][role].get("requires_semantic_evidence") or role in template.get("required_role_evidence", [])) and not _has_role_evidence(binding.column, info, pack["roles"][role], source, schema):
            return reject("financial_operand_meaning_not_established")
        basis = set(words(binding.column)).intersection(pack.get("qualifiers", []))
        if qualifier and (basis - qualifier or template.get("requires_qualified_operand") and not qualifier <= basis):
            return reject("operand_accounting_basis_mismatch")
        if info.get("primary_key", info.get("pk", False)) and not pack["roles"][role].get("allow_identifier"):
            return reject("identifier_is_not_a_measure")
        operations = {op.casefold() for op in re.findall(r"\b(?:SUM|AVG|COUNT|MIN|MAX)\s*\(", template["expression"], re.I)}
        if info.get("allowed_aggregations") is not None and not operations <= set(info["allowed_aggregations"]):
            return reject("aggregation_not_allowed")
        aggregation = str(info.get("aggregation", "sum")).lower()
        if aggregation not in {"sum", "total"} and not (aggregation in operations and len(operations) == 1):
            return reject("nonadditive_measure")
        unit = info.get("unit")
        if unit:
            try:
                dimensions = metric_unit_dimensions(unit)
            except ValueError:
                return reject("invalid_unit_metadata")
            if not _compatible_units(dimensions, pack["roles"][role]["unit_dimensions"], pack):
                return reject("operand_units_incompatible")
            if role not in set(template.get("non_result_unit_roles", ("price", "quantity"))):
                units.add(unit)
        if info.get("grain"):
            grains.add(json.dumps(info["grain"], sort_keys=True))
        substitutions[role] = exp.column(binding.column, quoted=True).sql(dialect=dialect)
    if (len(units) > 1 and not template.get("allow_mixed_units")) or len(grains) > 1:
        return reject("incompatible_units_or_grains")
    formula = template["expression"].format(**substitutions)
    definition = alias.title() + " means " + formula
    probe = deepcopy(schema)
    probe["sql"] = {"databases": {source.source_id: {**schema["sql"]["databases"][source.source_id], "tables": {source.table: table}}}} if source.kind == "sql" else {"databases": {}}
    probe["excel"] = {source.source_id: table} if source.kind == "excel" else {}
    probe["verified_definitions"] = {}
    probe["inferred_definitions"] = {"ontology_candidate": definition}
    probe["allow_inferred_metrics"] = True
    records = metric_resolution_evidence(question, probe)
    records = [record for record in records if record["resolution_type"] == "inferred"]
    if len(records) != 1:
        return reject("formula_not_uniquely_validated")
    record = records[0]
    if record["unit_dimensions"] is not None and not _compatible_units(record["unit_dimensions"], concept["unit_dimensions"], pack):
        return reject("result_units_incompatible")
    missing = list(concept["ambiguities"])
    if any(not b.derived and pack["roles"][role].get("unit_dimensions") and not (fields[b.column] if isinstance(fields[b.column], dict) else {}).get("unit")
           for role, b in bindings.items()):
        missing.append("Currency/unit metadata is unavailable.")
    if not table.get("row_grain") and concept.get("requires_row_grain_confirmation", True):
        missing.append("Confirm that bound measures are not duplicated at the inspected row grain.")
    assumptions = list(dict.fromkeys([*concept["assumptions"], template["interpretation"], *extra_assumptions, *assumptions]))
    identifier = "ontology_" + fingerprint([pack["pack_id"], pack["version"], concept["id"], template["id"],
        source.model_dump(mode="json"), {k: v for k, v in table.items() if k not in {"semantic_hints", "sample_rows"}},
        record["expression"], assumptions])[:24]
    zero_operand = not template["operands"]
    state = "VERIFIED" if zero_operand else "INFERRED"
    LOG.info("ontology_candidate_validation concept=%s template=%s valid=true state=%s", concept["id"], template["id"], state)
    return {**record, "id": identifier, "definition_id": identifier, "concept_id": concept["id"],
            "semantic_state": state, "execution_authorized": zero_operand,
            "formula_template": template["expression"], "assumptions": assumptions,
            "evidence_refs": list(dict.fromkeys(evidence_refs)), "missing_information": [] if zero_operand else missing,
            "dependencies": concept["dependencies"], "ontology_version": pack["version"]}


def _resolve_template_on_source(question, schema, pack, concept, alias, template, source, table, qualifier, concept_index, visiting):
    options = []
    for role in template["operands"]:
        direct = [
            OperandBinding(
                role=role,
                source=source,
                column=name,
                evidence_refs=[f"schema:{source.kind}:{source.source_id}:{source.table}:{name}"],
            )
            for name, info in table.get("columns", {}).items()
            if _role_matches(name, info, pack["roles"][role])
            and not (qualifier and (set(words(name)) & set(pack.get("qualifiers", []))) - qualifier)
            and not (qualifier and template.get("requires_qualified_operand") and not qualifier <= set(words(name)))
        ]
        if direct:
            options.append(direct)
        else:
            options.append(_dependency_bindings_for_role(
                question, schema, pack, concept, role, source, table, qualifier, concept_index, visiting
            ))
    results = []
    for combo in itertools.islice(itertools.product(*options), 16):
        signatures = [b.expression_sql if b.derived else b.column for b in combo]
        if len(set(signatures)) != len(combo):
            continue
        bindings = {b.role: b for b in combo}
        evidence = [ref for b in combo for ref in b.evidence_refs]
        value = _validate(question, schema, pack, concept, alias, template, bindings, [], evidence, target_source=source)
        if value:
            results.append(value)
    return results


def candidates(question, schema, existing):
    schema = _selected_schema(question, schema)
    records, failures, ok_aliases = [], [], set()
    concept_index = {c["id"]: (p, c) for p in all_packs() for c in p["concepts"]}
    existing_sources = {json.dumps(item["source"], sort_keys=True) for item in existing if item.get("source")}
    catalog = list(source_catalog(schema))

    for pack, concept, alias in context(question):
        if any(set(words(alias)) <= set(words(item["requested_metric"])) for item in existing):
            continue
        if any(concept.get("physical_aliases") and any(
                set(words(item["requested_metric"])) == set(words(physical_alias))
                for physical_alias in concept["physical_aliases"])
                for item in existing):
            continue
        if any(isinstance(binding, AggregateBinding) and set(words(alias)) <= set(words(re.split(
                r"\bmeans\b|\bis defined as\b|\bis\b|=", schema["verified_definitions"][binding.definition], flags=re.I)[0]))
                for binding, _ in aggregate_definition_bindings(alias, schema)):
            continue  # The existing resolver owns approved formulas with entity-grain suffixes.
        found = []

        for source, table in catalog:
            for template in concept["templates"]:
                if not template["operands"] and existing_sources and source.model_dump_json() not in existing_sources:
                    continue
                qualifier = set(words(alias)).intersection(pack.get("qualifiers", []))
                if qualifier and template.get("qualifier") and template["qualifier"] not in qualifier:
                    continue
                found.extend(_resolve_template_on_source(
                    question, schema, pack, concept, alias, template, source, table, qualifier, concept_index, {concept["id"]}
                ))
        for raw in schema.get("_ontology_proposals", [])[:8]:
            proposal = GroundingProposal.model_validate(raw)
            if proposal.concept_id != concept["id"]:
                continue
            template = next((t for t in concept["templates"] if t["id"] == proposal.template_id), None)
            refs = [f"schema:{b.source.kind}:{b.source.source_id}:{b.source.table}:{b.column}" for b in proposal.bindings]
            if (template and proposal.candidate_expression == template["expression"]
                    and set(proposal.evidence_refs) == set(refs) and len({b.role for b in proposal.bindings}) == len(proposal.bindings)):
                value = _validate(question, schema, pack, concept, alias, template,
                    {b.role: b for b in proposal.bindings}, proposal.assumptions, refs)
                if value:
                    found.append(value)
        key = tuple(words(alias))
        if found:
            unique_found = list({
                json.dumps([r["source_bindings"], r["expression"]], sort_keys=True): r
                for r in found
            }.values())
            records.extend(_prefer_authoritative(unique_found, concept))
            ok_aliases.add(key)
        else:
            failures.append(({"requested_metric": alias.title(), "definition": concept["definition"],
                "concept_id": concept["id"], "reasons": [concept.get("missing_evidence", "Missing compatible semantic operands or accounting basis: " +
                    " or ".join(", ".join(t["operands"]) for t in concept["templates"]))]}, key))
    failures = [f for f, k in failures if k not in ok_aliases]
    return list({record["id"]: record for record in records}.values()), failures


def ground_with_model(provider, question, schema):
    """One conditional proposal call through the existing Qwen transport and budget."""
    from agent.verification.question_constraints import metric_resolution_schema
    from agent.reasoning.requirements import physical_schema
    from agent.reasoning.clause_coverage import decompose_question
    from agent.runtime.execution_budget import active_budget

    resolved = metric_resolution_schema(question, schema)
    outcomes = resolved.get("metric_resolution_outcomes", [])
    LOG.info("ontology_grounding enabled=%s concepts=%s strategy=%s candidate_count=%d", enabled(),
        [c["id"] for _, c, _ in context(question)], "deterministic" if any(o["candidate_expression"] for o in outcomes) else "insufficient_evidence",
        sum(o["candidate_expression"] is not None for o in outcomes))

    if not enabled() or not context(question):
        return schema
    if not outcomes or any(o["candidate_expression"] for o in outcomes):
        return schema

    selected = _selected_schema(question, schema)
    viable = any(bool(template["operands"]) and all(
        not (pack["roles"][role].get("requires_semantic_evidence") or role in template.get("required_role_evidence", [])) or any(
            _has_role_evidence(name, info, pack["roles"][role], source, selected)
            for source, table in source_catalog(selected) for name, info in table.get("columns", {}).items())
        for role in template["operands"]) for pack, concept, _ in context(question) for template in concept["templates"])
    if not viable:
        LOG.info("ontology_grounding strategy=unsupported reason=required_semantic_evidence_missing candidate_count=0")
        return schema
    budget = active_budget.get()
    if budget:
        budget.ensure_model_capacity()
        if not hasattr(provider, "_chat"):
            budget.consume()
    LOG.info("ontology_grounding strategy=conditional_model candidate_count=0")
    raw = provider.generate_analysis(
        "Propose business metric operand grounding only. Ontology formulas are unapproved hypotheses. "
        "Return no proposals when operands are missing. "
        "Select a supplied concept/template; candidate_expression must equal that template expression with semantic placeholders. Bind inspected operands. Supply assumptions and exact schema evidence_refs "
        "(schema:kind:source_id:table:column). Never invent operands, joins, definitions or approval.",
        json.dumps({"question": question, "conversation": [], "clauses": [c.model_dump() for c in decompose_question(question)],
                    "ontology": [concept for _, concept, _ in context(question)],
                    "schema": physical_schema(selected),
                    "trusted_metadata": schema.get("verified_definitions", {})}),
        GroundingResponse.model_json_schema())
    proposals = GroundingResponse.model_validate_json(raw)
    result = dict(schema, _ontology_proposals=[p.model_dump(mode="json") for p in proposals.proposals])
    # Rebinding through metric_resolution_schema is mandatory for every subsequent use.
    metric_resolution_schema(question, result)
    return result


def _prefer_authoritative(found, concept):
    order = {t["expression"]: i for i, t in enumerate(concept["templates"])}
    qualified = {t["expression"] for t in concept["templates"] if t.get("qualifier")}
    rank = lambda r: order.get(r.get("formula_template"), len(order))
    kept, groups = [], {}
    for r in found:
        if r.get("formula_template") in qualified:
            kept.append(r)
        else:
            groups.setdefault(json.dumps(r["source_bindings"], sort_keys=True), []).append(r)
    for group in groups.values():
        best = min(rank(r) for r in group)
        top = [r for r in group if rank(r) == best]
        rest = [r for r in group if rank(r) != best]
        for r in top:  # id was hashed earlier, so authorizations stay stable
            r["assumptions"] = [*r["assumptions"], *(f"Alternative basis not used: {d['definition']}" for d in rest)]
        kept += top
    return kept