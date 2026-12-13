"""Versioned compact proposals materialize into the existing AnalyticalPlan v2.1.

Only syntax and mechanically implied metadata are supplied here. Metrics,
relationships, grouping stages and predicates remain explicit model decisions.
"""
from copy import deepcopy
from functools import lru_cache
import re

from agent.compilation.operator_registry import (
    AGGREGATES,
    ARITY,
    BINARY,
    BOOLEANS,
    COMPARISONS,
    KINDS,
    UNARY,
)
from agent.reasoning.analytical_ir import AnalyticalPlan, col, NamedExpression

VERSION = "atlas.compact.v1"
PATCH_VERSION = "atlas.patch.v1"
DATE_OPERATORS = KINDS["date"]
UNIT_OPERATORS = {"date_part", "date_trunc", "date_add", "date_diff"}
CALENDAR_UNITS = ("second", "minute", "hour", "day", "week", "month", "quarter", "year")


class CompactPlanError(ValueError):
    pass


def expand_expression(value):
    if isinstance(value, str):
        raise CompactPlanError('Bare string expressions are ambiguous; use [node_id, exact_column_name] for columns or {"kind":"literal","value":...} for string constants')
    if not isinstance(value, (dict, list)):
        return {"kind": "literal", "value": value}
    if isinstance(value, dict):
        result = deepcopy(value)
        for name in ("args", "partition_by"):
            if isinstance(result.get(name), list):
                result[name] = [expand_expression(arg) for arg in result[name]]
        for order in result.get("order_by", []) if isinstance(result.get("order_by", []), list) else []:
            if isinstance(order, dict) and "expression" in order:
                order["expression"] = expand_expression(order["expression"])
        return result  # Explicit date/window and legacy typed syntax.
    if not value or not isinstance(value[0], str):
        raise CompactPlanError("Compact expressions require a node reference or canonical operator")
    operator = value[0]
    if operator in DATE_OPERATORS:
        args, result = value[1:], {"kind": "date", "op": operator}
        if operator in UNIT_OPERATORS:
            if not args or args[0] not in CALENDAR_UNITS:
                raise CompactPlanError("Compact calendar operations require an explicit calendar unit before their operands")
            result["unit"], args = args[0], args[1:]
        result["args"] = [expand_expression(arg) for arg in args]
        return result
    if operator not in AGGREGATES | BINARY | UNARY | KINDS["conditional"] and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", operator):
        if len(value) != 2 or not isinstance(value[1], str):
            raise CompactPlanError("Compact columns require [node_id, exact_column_name]")
        return {"kind": "column", "ref": operator, "name": value[1]}
    kind = "aggregate" if operator in AGGREGATES else "binary" if operator in BINARY else "unary" if operator in UNARY else "conditional" if operator in KINDS["conditional"] else None
    if kind is None:
        raise CompactPlanError("Unsupported compact operator: " + operator)
    return {"kind": kind, "op": operator, "args": [expand_expression(arg) for arg in value[1:]]}


def compact_expression(value):
    value = value.model_dump(mode="json", exclude_defaults=True) if hasattr(value, "model_dump") else deepcopy(value)
    if value["kind"] == "column":
        if value["ref"] in AGGREGATES | BINARY | UNARY | DATE_OPERATORS:
            return value  # Legacy node IDs may collide with operator names.
        return [value["ref"], value["name"]]
    if value["kind"] == "literal":
        return value if isinstance(value.get("value"), str) or set(value) - {"kind", "value"} else value.get("value")
    if value["kind"] in {"aggregate", "binary", "unary", "conditional"} and set(value) <= {"kind", "op", "args"}:
        return [value["op"], *[compact_expression(arg) for arg in value.get("args", [])]]
    if value["kind"] == "date" and set(value) <= {"kind", "op", "args", "unit"}:
        unit = [value["unit"]] if value.get("unit") in CALENDAR_UNITS else []
        if (value["op"] in UNIT_OPERATORS) == bool(unit):
            return [value["op"], *unit, *[compact_expression(arg) for arg in value.get("args", [])]]
    return value


def expand_node(node, sources=None):
    node = deepcopy(node)
    if isinstance(node.get("source"), str) and sources is not None:
        if node["source"] not in sources:
            raise CompactPlanError("Unknown discovered source reference: " + node["source"])
        node["source"] = sources[node["source"]]
    if isinstance(node.get("expressions"), dict):
        expressions = []
        for name, value in node["expressions"].items():
            bound = isinstance(value, dict) and "expression" in value
            expressions.append({"name": name, "expression": expand_expression(value["expression"] if bound else value),
                "requirements": value.get("requirements", []) if bound else node.get("requirements", [])})
        node["expressions"] = expressions
    if "predicate" in node and node["predicate"] is not None:
        node["predicate"] = expand_expression(node["predicate"])
    for order in node.get("order_by", []) if isinstance(node.get("order_by", []), list) else []:
        if isinstance(order, dict) and "expression" in order:
            order["expression"] = expand_expression(order["expression"])
    if node.get("kind") == "aggregate":
        # group_by denotes output aliases, even when the model quotes the
        # physical name of an explicitly renamed grouping expression.
        projected = node.get("expressions", [])
        aliases = {value["name"] for value in projected if isinstance(value, dict) and "name" in value}
        mapping = {}
        for name in node.get("group_by", []):
            matches = [value["name"] for value in projected if isinstance(value, dict)
                and isinstance(value.get("expression"), dict) and value["expression"].get("kind") == "column"
                and value["expression"].get("ref") in node.get("inputs", [])
                and value["expression"].get("name") == name]
            if name not in aliases and len(matches) == 1: mapping[name] = matches[0]
        node["group_by"] = [mapping.get(name, name) for name in node.get("group_by", [])]
        node["grain"] = [mapping.get(name, name) for name in node.get("grain", node["group_by"])]
    return node


def compact_node(node, sources):
    node = node.model_dump(mode="json", exclude_defaults=True) if hasattr(node, "model_dump") else deepcopy(node)
    if node.get("source"):
        matches = [key for key, value in sources.items() if value == node["source"]]
        if len(matches) == 1:
            node["source"] = matches[0]
    if node.get("expressions"):
        node["expressions"] = {named["name"]: {"expression": compact_expression(named["expression"]),
            "requirements": named["requirements"]} if named.get("requirements") and named["requirements"] != node.get("requirements", [])
            else compact_expression(named["expression"]) for named in node["expressions"]}
    if node.get("predicate"):
        node["predicate"] = compact_expression(node["predicate"])
    for order in node.get("order_by", []):
        order["expression"] = compact_expression(order["expression"])
    if node.get("kind") == "aggregate" and node.get("grain", []) == node.get("group_by", []):
        node.pop("grain", None)
    return node


def compact_plan(plan, sources):
    result = plan.model_dump(mode="json", exclude_defaults=True) if hasattr(plan, "model_dump") else deepcopy(plan)
    result["wire_version"] = VERSION
    result.pop("version", None)
    clauses = result.pop("question_clauses", [])
    ordinals = {clause["id"]: index for index, clause in enumerate(clauses)}
    for requirement in result.get("requirements", []):
        requirement.pop("evidence", None)
        requirement["source_clause_ids"] = [ordinals.get(key, key) for key in requirement.get("source_clause_ids", [])]
    result["nodes"] = [compact_node(node, sources) for node in result["nodes"]]
    for field in result["contract"]["fields"]:
        field.pop("dtype", None)  # Re-inferred from authoritative input types.
    return result


def expand_plan(payload, sources, clauses, *, previous=None, repairable=()):
    if not isinstance(payload, dict) or payload.get("wire_version") not in {VERSION, PATCH_VERSION}:
        raise CompactPlanError("Expected an explicit supported planning wire_version")
    result = deepcopy(payload)
    version = result.pop("wire_version")
    nodes = result.get("nodes")
    if not isinstance(nodes, list) or not all(isinstance(node, dict) for node in nodes):
        raise CompactPlanError("Compact proposals require a nodes array")
    if not all(isinstance(node.get("id"), str) for node in nodes):
        raise CompactPlanError("Every compact operation requires an explicit string ID")
    result["nodes"] = [expand_node(node, sources) for node in nodes]
    declared = {node["id"] for node in result["nodes"]}
    if version == PATCH_VERSION and isinstance(previous, AnalyticalPlan):
        declared.update(node.id for node in previous.nodes)
    required = {key for node in result["nodes"] for key in (node.get("inputs", []) if isinstance(node.get("inputs", []), list) else [])
                if isinstance(key, str) and key in sources and key not in declared}
    if isinstance(result.get("output"), str) and result["output"] in sources and result["output"] not in declared:
        required.add(result["output"])
    if any(node["id"] in sources and node.get("kind") != "source" for node in result["nodes"]):
        raise CompactPlanError("Discovered source references are reserved for source operations")
    result["nodes"][:0] = [{"id": key, "kind": "source", "source": sources[key]} for key in sorted(required)]
    if version == PATCH_VERSION:
        if not isinstance(previous, AnalyticalPlan) or set(result) != {"nodes"}:
            raise CompactPlanError("A targeted repair can only replace declared operations")
        original = previous.model_dump(mode="json")
        indexed = {node["id"]: node for node in original["nodes"]}
        replacements = [node.get("id") for node in result["nodes"]]
        if len(set(replacements)) != len(replacements) or any(key in indexed and key not in repairable for key in replacements):
            raise CompactPlanError("Targeted repair attempted to replace an unaffected or duplicate operation")
        for node in result["nodes"]:
            indexed[node["id"]] = node
        if len(indexed) > 96:
            raise CompactPlanError("Targeted repair exceeds the analytical graph capacity")
        original["nodes"] = list(indexed.values())
        return original
    result["version"] = "2.1"
    if not isinstance(result.get("requirements"), list):
        raise CompactPlanError("A compact plan requires structured requirements")
    contract = result.get("contract")
    if not isinstance(contract, dict) or not isinstance(contract.get("fields"), list) or not all(
            isinstance(field, dict) and isinstance(field.get("name"), str) and isinstance(field.get("requirements"), list)
            for field in contract["fields"]):
        raise CompactPlanError("A compact plan requires named output fields and requirement associations")
    lookup = {clause["id"]: clause["text"] for clause in clauses}
    for requirement in result.get("requirements", []):
        if not isinstance(requirement, dict):
            raise CompactPlanError("Requirements must be structured objects")
        references = requirement.get("source_clause_ids", [])
        if isinstance(references, list):
            references = [clauses[key]["id"] if type(key) is int and 0 <= key < len(clauses) else key for key in references]
            requirement["source_clause_ids"] = references
        if not isinstance(references, list) or not references or any(not isinstance(key, str) or key not in lookup for key in references):
            raise CompactPlanError("Requirements must reference current server-owned question clauses")
        text = " ".join(lookup[key] for key in references)
        requirement.setdefault("text", text)
        requirement.setdefault("evidence", text)
        requirement.setdefault("outputs", [field["name"] for field in result.get("contract", {}).get("fields", [])
            if requirement.get("id") in field.get("requirements", [])])
    return result


def materialize_columns(plan, schema, question="", history=None, *, mutable=None, sources=None):
    """Construct only explicitly demanded, uniquely bound relational columns."""
    from agent.verification.plan_verifier import Context, build_shapes, Shape, _join_pairs
    ordered = plan.topological()
    indexed = {node.id: node for node in ordered}
    demanded = {node.id: set() for node in ordered}
    demanded[plan.output].update(field.name for field in plan.contract.fields)
    passthrough = {"filter", "compare", "sort", "limit", "output"}
    for node in reversed(ordered):
        values = [named.expression for named in node.expressions] + ([node.predicate] if node.predicate else []) + [order.expression for order in node.order_by]
        for expression in values:
            for value in expression.walk():
                if value.kind == "column" and value.ref in demanded:
                    demanded[value.ref].add(value.name)
        if node.kind == "aggregate" and len(node.inputs) == 1:
            from agent.reasoning.graph_builder import ancestors
            reachable = ancestors(plan, node.inputs[0])
            for name in node.group_by:
                if name in {e.name for e in node.expressions}:
                    continue
                references = [ref for ref in reachable if name.startswith(ref + ".")]
                demanded[node.inputs[0]].add(name[len(references[0]) + 1:] if len(references) == 1 else name)
        if node.kind == "join" and node.duplicates == "preserve":
            for dependency in node.inputs:
                demanded[dependency].update(demanded[node.id] - {e.name for e in node.expressions})
        elif node.kind in passthrough and not node.expressions and len(node.inputs) == 1:
            demanded[node.inputs[0]].update(demanded[node.id])
    context = Context(plan, schema, question, history or [])
    build_shapes(context)
    from agent.reasoning.grouping import normalize_grouping
    if normalize_grouping(plan, context, mutable=mutable):
        context = Context(plan, schema, question, history or [])
        build_shapes(context)
    for node in ordered:
        if mutable is not None and node.id not in mutable:
            continue
        additions = []
        names = {named.name for named in node.expressions}
        from agent.reasoning.schema_repairs import canonical_column_name
        expressions = [e.expression for e in node.expressions] + ([node.predicate] if node.predicate else []) + [o.expression for o in node.order_by]
        rebound = False
        for expression in expressions:
            for value in expression.walk():
                if value.kind == "column" and value.ref not in node.inputs and sources and value.ref in sources:
                    owners = [dep for dep in node.inputs if indexed[dep].source
                        and indexed[dep].source.model_dump(mode="json") == sources[value.ref]]
                    if len(owners) == 1:
                        value.ref, rebound = owners[0], True
                if value.kind == "column" and value.ref in node.inputs:
                    bound = canonical_column_name(value.name, context.shapes.get(value.ref, Shape()).fields)
                    if bound is not None and bound != value.name:
                        value.name, rebound = bound, True
        if node.kind == "join" and len(node.inputs) == 2 and node.duplicates == "preserve":
            for name in sorted(demanded[node.id] - names):
                sides = node.inputs[:1] if node.join_type in {"semi", "anti"} else node.inputs
                owners = [key for key in sides if name in context.shapes.get(key, Shape()).fields]
                if len(owners) == 2 and node.join_type in {"inner", "left", "right"} and any(
                        all(column.name == name for column in pair) and {column.ref for column in pair} == set(owners)
                        for pair in _join_pairs(node.predicate)):
                    owners = [node.inputs[1] if node.join_type == "right" else node.inputs[0]]
                if len(owners) == 1:
                    additions.append(NamedExpression(name=name, expression=col(owners[0], name), requirements=list(node.requirements)))
        grouped = normalize_grouping(plan, context, mutable={node.id}) if node.kind == "aggregate" else set()
        if additions or rebound or grouped:
            node.expressions.extend(additions)
            context = Context(plan, schema, question, history or [])
            build_shapes(context)
    from agent.reasoning.schema_repairs import restore_declared_output_columns, materialize_contract_projection, normalize_grouping_dependencies
    if normalize_grouping(plan, context, mutable=mutable):
        context = Context(plan, schema, question, history or [])
        build_shapes(context)
    if normalize_grouping_dependencies(plan, context, sources=sources, mutable=mutable):
        context = Context(plan, schema, question, history or [])
        build_shapes(context)
    if restore_declared_output_columns(plan, context, mutable=mutable):
        context = Context(plan, schema, question, history or [])
        build_shapes(context)
    if materialize_contract_projection(plan, context):
        context = Context(plan, schema, question, history or [])
        build_shapes(context)
    output = next(node for node in plan.nodes if node.id == plan.output)
    for field in plan.contract.fields:
        associations = set(output.requirements) | {req for named in output.expressions if named.name == field.name for req in named.requirements}
        if field.dtype == "unknown" and associations and field.name in context.shapes.get(plan.output, Shape()).fields:
            field.dtype = context.shapes[plan.output].fields[field.name].dtype
    return plan


@lru_cache(maxsize=1)
def _proposal_schema():
    schema = AnalyticalPlan.model_json_schema()
    definitions = schema["$defs"]
    expression = {"anyOf": [{"type": kind} for kind in ("number", "boolean", "null")]}
    expression["anyOf"].append({"type": "array", "prefixItems": [
        {"type": "string", "pattern": r"^(n[0-9]{1,3}|s[0-9]+)$"}, {"type": "string"}], "minItems": 2, "maxItems": 2})
    for operator in sorted(AGGREGATES | BINARY | UNARY | KINDS["conditional"]):
        arity = ARITY[operator]
        counts = arity if isinstance(arity, tuple) else (arity,)
        expression["anyOf"].append({"type": "array", "prefixItems": [{"const": operator, "type": "string"}] +
            [{"$ref": "#/$defs/CompactExpression"}] * max(counts), "minItems": min(counts) + 1, "maxItems": max(counts) + 1})
    for operator in sorted(DATE_OPERATORS):
        prefix = [{"const": operator, "type": "string"}]
        if operator in UNIT_OPERATORS: prefix.append({"type": "string", "enum": list(CALENDAR_UNITS)})
        size = len(prefix) + ARITY[operator]
        expression["anyOf"].append({"type": "array", "prefixItems": prefix +
            [{"$ref": "#/$defs/CompactExpression"}] * ARITY[operator], "minItems": size, "maxItems": size})
    # Typed object syntax remains available for windows, date units and DISTINCT.
    typed = deepcopy(definitions["Expression"])
    typed["oneOf"] = [branch for branch in typed["oneOf"] if branch["properties"]["kind"]["const"] in {"literal", "column", "date", "window", "aggregate"}]
    for branch in typed["oneOf"]:
        if branch["properties"]["kind"]["const"] == "column":
            branch["properties"]["ref"] = {"type": "string", "pattern": r"^(n[0-9]{1,3}|s[0-9]+)$"}
    definitions["TypedExpression"] = typed
    expression["anyOf"].append({"$ref": "#/$defs/TypedExpression"})
    definitions["CompactExpression"] = expression
    predicate = {"anyOf": [{"type": "boolean"}]}
    for operator in sorted(COMPARISONS | BOOLEANS):
        arity = ARITY[operator]
        operand = "CompactPredicate" if operator in BOOLEANS else "CompactExpression"
        predicate["anyOf"].append({"type": "array", "prefixItems": [{"const": operator, "type": "string"}] +
            [{"$ref": "#/$defs/" + operand}] * arity, "minItems": arity + 1, "maxItems": arity + 1})
    typed_predicates = deepcopy(definitions["Expression"]["oneOf"])
    for branch in typed_predicates:
        kind = branch["properties"]["kind"]["const"]
        allowed = set(branch["properties"].get("op", {}).get("enum", [])) & (COMPARISONS | BOOLEANS)
        if kind in {"binary", "unary"} and allowed:
            branch["properties"]["op"]["enum"] = sorted(allowed)
            predicate["anyOf"].append(branch)
    definitions["CompactPredicate"] = predicate
    definitions["BoundExpression"] = {"type": "object", "additionalProperties": False,
        "properties": {"expression": {"$ref": "#/$defs/CompactExpression"},
            "requirements": {"type": "array", "items": {"type": "string", "pattern": r"^req_[A-Za-z0-9_]+$"}}},
        "required": ["expression", "requirements"]}
    branches = []
    for branch in definitions["Node"]["oneOf"]:
        for kind in branch["properties"]["kind"]["enum"]:
            concrete = deepcopy(branch)
            concrete["properties"]["kind"]["enum"] = [kind]
            if kind != "aggregate": concrete["properties"]["group_by"].update(maxItems=0)
            branches.append(concrete)
    definitions["Node"]["oneOf"] = branches
    for branch in definitions["Node"]["oneOf"]:
        properties = branch["properties"]
        properties["id"] = {"type": "string", "pattern": r"^n[0-9]{1,3}$"}
        properties.pop("grain", None)
        properties.pop("cardinality", None)
        properties["inputs"]["items"] = {"type": "string", "pattern": r"^(n[0-9]{1,3}|s[0-9]+)$"}
        if "source" in branch["properties"]["kind"]["enum"]:
            properties["source"] = {"type": "string", "pattern": r"^s[0-9]+$"}
        else:
            branch["required"].append("requirements")
            properties["requirements"]["minItems"] = 1
        if properties["kind"]["enum"] == ["aggregate"]:
            branch["required"].append("group_by")
        if "expressions" in branch["required"]:
            properties["expressions"] = {"type": "object", "minProperties": 1, "maxProperties": 256,
                "additionalProperties": {"anyOf": [{"$ref": "#/$defs/CompactExpression"},
                    {"$ref": "#/$defs/BoundExpression"}]}}
            if "join" in properties["kind"]["enum"]:
                branch["required"].remove("expressions")
                properties["expressions"].pop("minProperties", None)
        else:
            properties["expressions"] = {"type": "object", "maxProperties": 0}
        if "predicate" in branch["required"]:
            properties["predicate"] = {"$ref": "#/$defs/CompactPredicate"}
    definitions["Order"]["properties"]["expression"] = {"$ref": "#/$defs/CompactExpression"}
    # Canonical window expressions contain canonical Order objects as well.
    # The decoder expands any compact order terms before canonical validation.
    requirement = definitions["Requirement"]
    requirement["properties"].pop("evidence")
    requirement["properties"].pop("outputs")
    requirement["required"].remove("evidence")
    requirement["properties"]["source_clause_ids"]["items"] = {"type": "integer", "minimum": 0}
    definitions["OutputField"]["properties"].pop("dtype")
    schema["properties"].pop("version")
    schema["properties"].pop("question_clauses")
    schema["properties"]["wire_version"] = {"type": "string", "const": VERSION}
    schema["properties"]["nodes"]["minItems"] = 0
    schema["properties"]["output"] = {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_]{0,63}$"}
    schema["required"].append("wire_version")
    # Complete oneOf branches already contain these constraints; avoid sending
    # a second full copy and definitions unreachable from the proposal grammar.
    for name in ("Expression", "TypedExpression"):
        definitions[name] = {"oneOf": definitions[name]["oneOf"]}
        for branch in definitions[name]["oneOf"]:
            if branch["properties"]["kind"]["const"] == "column":
                branch["properties"]["ref"] = {"type": "string", "pattern": r"^(n[0-9]{1,3}|s[0-9]+)$"}
    reached = set()
    def references(value):
        if isinstance(value, dict):
            reference = value.get("$ref", "")
            if reference.startswith("#/$defs/"):
                name = reference.split("/")[2]
                if name not in reached:
                    reached.add(name)
                    references(definitions[name])
            for key, child in value.items():
                if key != "$defs": references(child)
        elif isinstance(value, list):
            for child in value: references(child)
    references(schema)
    schema["$defs"] = {name: value for name, value in definitions.items() if name in reached}
    return schema


def proposal_schema(*, patch=False, node_ids=()):
    schema = deepcopy(_proposal_schema())
    if node_ids:
        references = {"anyOf": [{"type": "string", "pattern": r"^(n[0-9]{1,3}|s[0-9]+)$"},
                                {"type": "string", "enum": sorted(node_ids)}]}
        for branch in schema["$defs"]["Node"]["oneOf"]:
            branch["properties"]["id"] = deepcopy(references)
            branch["properties"]["inputs"]["items"] = deepcopy(references)
        for branch in schema["$defs"]["CompactExpression"]["anyOf"]:
            if branch.get("type") == "array" and "pattern" in branch["prefixItems"][0]:
                branch["prefixItems"][0] = deepcopy(references)
        for definition in (schema["$defs"]["Expression"], schema["$defs"]["TypedExpression"]):
            for branch in definition["oneOf"]:
                if branch["properties"]["kind"]["const"] == "column":
                    branch["properties"]["ref"] = deepcopy(references)
    if patch:
        schema["properties"] = {"wire_version": {"type": "string", "const": PATCH_VERSION},
            "nodes": schema["properties"]["nodes"]}
        schema["required"] = ["wire_version", "nodes"]
    return schema


COMPACT_PROMPT = """Return one minified analytical plan or operation patch matching reply_format. No SQL, narration or reasoning text.
metric_resolutions supplies independently bound source equations/measures, fields, units and null policy. Implement supported resolutions without asking users to redefine them. Bind their operands through actual immediate inputs and retain the requested grouping. Source descriptions and computed expressions are evidence; unverified semantic hints and your own assertions are not definitions.
Clarifications update only their declared targets. Source scope is routing metadata, never a requirement. Metric/time definitions retain the original analytical clauses.
Use the existing relational Node kinds. Use discovered s0,s1,... directly in inputs/columns; the server creates their source nodes. Emit only dependent operations n1,n2,... in topological order. Explicit source nodes are supported for aliases/self-joins. Every input/ref is immediate upstream.
Expression syntax: column [node_id,exact_name]; numeric/boolean/null literal a JSON scalar; string literal {kind:literal,value:text}; operator [op,arg,...] with canonical lowercase op and arity. A bare column name is never an expression. sum/avg/count/min/max are aggregates. Date/window/DISTINCT expressions may use canonical typed objects. expressions is {output_alias:expression}; node requirements applies to its outputs. Use short internal aliases m1,m2,... . Contract names must already be produced; use an explicit expression for renames.
Calendar syntax: [date_part,unit,column], [date_trunc,unit,column], [date_add,unit,column,count], [date_diff,unit,end,start]. Units are explicit strings, such as year or month. Date extraction is never a statistical aggregate. Other date operators use [op,arg,...].
Requirements contain only id,kind,text (short semantic label),source_clause_ids (integer clause IDs from context). The server restores canonical clause IDs, quoted evidence and displayed outputs from contract associations. Reference every clause. Every non-source node supplies requirements. Contract fields contain requested names and requirement IDs; omit inferred dtype, defaults, max_rows and repeated grain. Each aggregate explicitly supplies group_by ([] only for a genuinely global metric). Requested dimensions must be projected grouping fields or come through a verified lookup join; a global aggregate destroys raw dimensions. Omit pass-through group expressions only when their names exactly match input fields. Use explicit expressions for renamed grouping fields. The server supplies those projections, grain and types. DISTINCT changes metric weighting: use it only when explicitly required by the question or verified definition.
Requirement kinds describe operations: output for record retrieval/row limits, filter for restrictions, ranking for ordering, metric for aggregates, dimension for grouping, calculation/comparison for derived comparisons, time for temporal semantics. Last N records is ordered row selection, never an N-day interval. Temporal ordering/grouping does not imply a date filter. Preserve per-expression associations with {expression:...,requirements:[...]} when they differ from the operation's associations.
Joins require inputs,predicate,join_type; omit expressions for unambiguous pass-through fields. The server projects fields demanded by consumers through uniquely proved input bindings. Supply expressions only for renames or ambiguous names. A final projection to the declared contract is automatic; do not generate redundant output/project nodes.
Use one operation per necessary grain. Entity metrics precede averages of entity metrics. Raw-observation averages have different weights. Compute independent reference populations before filters; join them explicitly on complete inspected group keys before comparisons. Preserve entity keys, labels, missing rows and NULLs. Never invent definitions, filters, dates, limits or joins. Independent fact sources aggregate before joining; use inspected relationship paths. Scalar/window/aggregate stages remain separate. Full-partition windows use null frame_start/frame_end.
Sort the requested metric in the requested direction; apply only requested limits. Reuse equivalent operations; do not enumerate alternatives or build repeated projection/join chains. output is the final node ID; contract describes exactly its fields. Analyze only the current question and server-owned clauses; conversation supports explicit follow-ups and must not add unrelated historical requirements. Resolve supported metrics from inspected evidence and repair structure autonomously. Genuine missing business definitions use declared unresolved definitions, never requests for user clarification or invented formulas. Every proposal and repair will undergo full deterministic verification.
For atlas.patch.v1, return only wire_version and changed nodes. Retain existing unaffected operations; alter only repairable IDs or add required connected dependencies. Use supplied schemas and exact failed rules; never repeat an unchanged rejected graph."""
