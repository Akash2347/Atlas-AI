"""Versioned relational IR. All external/model fields are validated and bounded."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from agent.compilation.operator_registry import (
    ARITY,
    expression_category,
    KINDS,
    valid_signature,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_assignment=True)


DataType = Literal["number", "integer", "string", "boolean", "date", "datetime", "time", "unknown"]
Operator = Literal[*tuple(ARITY)]
REQUIREMENT_ID_PATTERN = r"^req_[A-Za-z0-9_]+$"
NODE_REFERENCE_PATTERN = r"^n[0-9]{1,3}$"


def _requirement_references(schema):
    schema["items"] = {"type": "string", "pattern": REQUIREMENT_ID_PATTERN}


def _node_reference(schema):
    for value in schema.get("anyOf", [schema]):
        if value.get("type") == "string":
            value["pattern"] = NODE_REFERENCE_PATTERN


def _node_references(schema):
    schema["items"] = {"type": "string", "pattern": NODE_REFERENCE_PATTERN}


def _expression_proposal_schema(schema):
    """Constrain kind, signature and operands together at generation time."""
    common = deepcopy(schema)
    branches = []
    for kind in ("column", "literal", *KINDS):
        groups = {}
        for operator in KINDS.get(kind, ()):
            arity = ARITY[operator]
            bounds = arity if isinstance(arity, tuple) else (arity, arity)
            groups.setdefault((min(bounds), max(bounds)), []).append(operator)
        for bounds, operators in (groups.items() if groups else [((0, 0), [])]):
            branch = deepcopy(common)
            props = branch["properties"]
            props["kind"] = {"type": "string", "const": kind}
            props["args"].update(minItems=bounds[0], maxItems=bounds[1])
            required = {"kind"}
            if operators:
                props["op"] = {"type": "string", "enum": sorted(operators)}
                required.update(("op", "args"))
            else:
                props["op"] = {"type": "null"}
                required.update(("ref", "name") if kind == "column" else ("value",))
            if kind != "window":
                for name in ("partition_by", "order_by"):
                    props[name].update(maxItems=0)
                props["frame_start"] = {"type": "null"}
                props["frame_end"] = {"type": "integer", "const": 0}
            if kind != "literal": props["literal_type"] = {"type": "null"}
            if kind not in {"aggregate", "window"}:
                props["distinct"] = {"type": "boolean", "const": False}
            branch["required"] = sorted(required)
            branches.append(branch)
    # Retain the vocabulary at properties for existing schema consumers.
    schema["oneOf"] = branches


class Expression(StrictModel):
    model_config = ConfigDict(json_schema_extra=_expression_proposal_schema)
    kind: Literal["column", "literal", "binary", "unary", "aggregate", "date", "window", "conditional"]
    ref: str | None = Field(default=None, json_schema_extra=_node_reference)
    name: str | None = None
    value: str | int | float | bool | None = None
    literal_type: Literal["date", "datetime", "time", "string"] | None = None
    op: Operator | None = None
    args: list[Expression] = Field(default_factory=list, max_length=16)
    distinct: bool = False
    unit: Literal["day", "week", "month", "quarter", "year", "hour", "minute", "second", "ratio", "percent", "percentage_point"] | None = None
    partition_by: list[Expression] = Field(default_factory=list, max_length=32)
    order_by: list[Order] = Field(default_factory=list, max_length=32)
    # Explicit ROWS frame, inclusive offsets; None means unbounded.
    frame_start: int | None = None
    frame_end: int | None = 0

    @model_validator(mode="after")
    def structure(self):
        if self.unit is not None and self.kind not in {"date", "literal"}:
            raise PydanticCustomError("operator_signature", "Units belong to temporal operations or duration literals")
        if self.kind == "date" and self.unit in {"ratio", "percent", "percentage_point"}:
            raise PydanticCustomError("operator_signature", "Calendar operations require calendar/time units")
        if self.literal_type is not None:
            if self.kind != "literal" or not isinstance(self.value, str):
                raise PydanticCustomError("literal_type", "Typed temporal/string literals require a literal string value")
            from datetime import date, datetime, time
            if self.literal_type != "string":
                try:
                    {"date": date, "datetime": datetime, "time": time}[self.literal_type].fromisoformat(self.value)
                except ValueError as exc:
                    raise PydanticCustomError("literal_type", "Temporal literal is not a valid ISO value") from exc
        if self.kind == "literal" and isinstance(self.value, float):
            import math
            if not math.isfinite(self.value):
                raise PydanticCustomError("literal_type", "Numeric literals must be finite")
        if self.kind == "column" and (not self.ref or not self.name):
            raise ValueError("Column expressions require ref and name")
        if self.kind not in {"column", "literal"} and not self.op:
            raise ValueError("Operation expressions require op")
        if self.kind in {"column", "literal"} and self.args:
            raise ValueError("Leaf expressions cannot contain arguments")
        if self.kind not in {"column", "literal"} and not valid_signature(self.kind, self.op, len(self.args)):
            raise PydanticCustomError("operator_signature", "Invalid operator signature: {kind}.{operator} with {arity} arguments",
                                      {"kind": self.kind, "operator": self.op, "arity": len(self.args)})
        if self.kind != "window" and (self.partition_by or self.order_by or self.frame_start is not None or self.frame_end != 0):
            raise PydanticCustomError("operator_signature", "Window clauses require a window expression")
        if self.kind in {"column", "literal"} and self.op is not None:
            raise PydanticCustomError("operator_signature", "Leaf expressions cannot declare an operator")
        if self.distinct and self.kind not in {"aggregate", "window"}:
            raise PydanticCustomError("operator_signature", "DISTINCT requires an aggregate or aggregate window")
        return self

    @property
    def category(self):
        return expression_category(self.kind, self.op)

    def walk(self):
        yield self
        for arg in self.args + self.partition_by + [s.expression for s in self.order_by]:
            yield from arg.walk()


class Order(StrictModel):
    expression: Expression
    descending: bool = False
    nulls: Literal["first", "last"] = "last"


class NamedExpression(StrictModel):
    name: str = Field(min_length=1, max_length=256)
    expression: Expression
    requirements: list[str] = Field(default_factory=list, json_schema_extra=_requirement_references)


class SourceReference(StrictModel):
    kind: Literal["sql", "excel"]
    source_id: str
    table: str


class QuestionClause(StrictModel):
    id: str = Field(pattern=r"^clause_[a-f0-9]{16}$")
    text: str = Field(min_length=1)


def _require_clause_associations(schema):
    # New model proposals must provide provenance. Keep the Python default for
    # readable historical plans/direct IR constructors, which are migrated or
    # rejected by the full context-aware verifier before they can execute.
    schema["required"] = sorted(set(schema.get("required", [])) | {"source_clause_ids"})


class Requirement(StrictModel):
    model_config = ConfigDict(json_schema_extra=_require_clause_associations)
    # Proposal grammar reserves req_ IDs; readable historical IR is remapped by
    # the extractor or checked against its original references before execution.
    id: str = Field(json_schema_extra={"pattern": REQUIREMENT_ID_PATTERN})
    kind: Literal["metric", "dimension", "filter", "comparison", "time", "ranking", "missing", "calculation", "output", "definition"]
    text: str = Field(min_length=1)
    evidence: str = Field(min_length=1)
    outputs: list[str] = Field(default_factory=list)
    # Distinct namespace from requirement IDs. Evidence may be a paraphrase.
    source_clause_ids: list[str] = Field(default_factory=list, max_length=128,
        description="Copy exact clauses[].id values. These are clause_ plus 16 hexadecimal characters, never requirement IDs.",
        # The full context-aware validator reports unknown IDs as structured
        # clause diagnostics, including wrong namespaces. The canonical output
        # grammar also prevents generating a requirement ID in this field.
        json_schema_extra={"minItems": 1, "items": {"type": "string", "pattern": r"^clause_[a-f0-9]{16}$"}})


class Definition(StrictModel):
    id: str
    text: str
    evidence: str
    origin: Literal["question", "context", "metadata", "schema", "assumption", "unresolved"]
    requirements: list[str] = Field(default_factory=list, json_schema_extra=_requirement_references)


def _node_proposal_schema(schema):
    """Expose executable operation shapes to constrained model generation.

    Python keeps repairable/legacy node envelopes readable. The canonical
    proposal grammar expresses the same structural constraints checked before
    execution, instead of making calculations and dependencies optional for
    every node kind. Complete branches avoid unsupported sibling-schema merges.
    """
    common = deepcopy(schema)
    branches = []
    shapes = [(["source"], ["source"]),
        (["aggregate", "project", "derive"], ["inputs", "expressions"]),
        (["filter", "compare"], ["inputs", "predicate"]),
        (["join"], ["inputs", "predicate", "expressions"]),
        (["sort"], ["inputs", "order_by"]),
        (["output"], ["inputs"]),
        (["limit"], ["inputs", "limit"])]
    for kinds, required in shapes:
        branch = deepcopy(common)
        properties = branch["properties"]
        properties["kind"] = {"type": "string", "enum": kinds}
        branch["required"] = sorted(set(branch.get("required", [])) | set(required))
        if "source" not in kinds:
            count = 2 if "join" in kinds else 1
            properties["inputs"].update(minItems=count, maxItems=count)
            properties["source"] = {"type": "null"}
        else:
            properties["inputs"].update(maxItems=0)
            properties["source"] = next(part for part in properties["source"]["anyOf"] if part.get("type") != "null")
            properties["expressions"].update(maxItems=0)
            properties["order_by"].update(maxItems=0)
            properties["predicate"] = {"type": "null"}
            properties["limit"] = {"type": "null"}
            for policy in ("duplicates", "nulls", "missing"):
                properties[policy] = {"type": "string", "enum": ["preserve"]}
        if "expressions" in required:
            properties["expressions"]["minItems"] = 1
        if "order_by" in required:
            properties["order_by"]["minItems"] = 1
        if "predicate" in required:
            properties["predicate"] = next(part for part in properties["predicate"]["anyOf"] if part.get("type") != "null")
        if "aggregate" not in kinds:
            properties["group_by"].update(maxItems=0)
        if "join" in kinds:
            properties["join_type"] = {"type": "string", "enum": ["inner", "left", "right", "full", "semi", "anti"]}
            # Generate joins in relational normal form. Computed values use a
            # following derive/project node; legacy executable IR still reads
            # arbitrary typed expressions. This prevents ON predicates from
            # being emitted in place of projected entity keys.
            projection = NamedExpression.model_json_schema()
            projection.pop("$defs", None)
            projection["properties"]["expression"] = {
                "type": "object", "additionalProperties": False,
                "properties": {"kind": {"type": "string", "const": "column"},
                               "ref": {"type": "string", "minLength": 1, "pattern": NODE_REFERENCE_PATTERN},
                               "name": {"type": "string", "minLength": 1}},
                "required": ["kind", "ref", "name"],
            }
            properties["expressions"]["items"] = projection
        if "limit" in kinds:
            properties["limit"] = {"type": "integer", "minimum": 1}
        for name in required:
            properties[name].pop("default", None)
        branches.append(branch)
    schema.clear()
    schema.update(title="Node", oneOf=branches)


class Node(StrictModel):
    model_config = ConfigDict(json_schema_extra=_node_proposal_schema)
    # Proposal-only grammar keeps references short and distinct from metadata.
    # Runtime validation preserves valid identifiers from stored legacy plans.
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$", json_schema_extra={"pattern": NODE_REFERENCE_PATTERN})
    kind: Literal["source", "filter", "project", "aggregate", "join", "derive", "compare", "output", "sort", "limit"]
    inputs: list[str] = Field(default_factory=list, max_length=2, json_schema_extra=_node_references)
    source: SourceReference | None = None
    expressions: list[NamedExpression] = Field(default_factory=list, max_length=256)
    predicate: Expression | None = None
    group_by: list[str] = Field(default_factory=list, max_length=32,
        description="Names of nonaggregate entries in this node.expressions. Project every grouping field; never use node IDs.")
    order_by: list[Order] = Field(default_factory=list, max_length=32)
    limit: int | None = Field(default=None, ge=1)
    join_type: Literal["inner", "left", "right", "full", "semi", "anti"] = "inner"
    # Declared semantics are checked against inspected keys, never trusted alone.
    cardinality: Literal["one_to_one", "many_to_one", "one_to_many", "many_to_many", "unknown"] = "unknown"
    grain: list[str] = Field(default_factory=list,
        description="Output column aliases identifying this node's row grain; for an aggregate copy group_by.")
    nulls: Literal["preserve", "ignore", "zero"] = "preserve"
    duplicates: Literal["preserve", "distinct"] = "preserve"
    missing: Literal["preserve", "drop", "error"] = "preserve"
    requirements: list[str] = Field(default_factory=list, json_schema_extra=_requirement_references)
    definitions: list[str] = Field(default_factory=list,
        description="References to declared plan.definitions[].id, never output column aliases. Omit when no definition is used.")


class OutputField(StrictModel):
    name: str
    dtype: DataType = "unknown"
    nullable: bool = True
    requirements: list[str] = Field(min_length=1, json_schema_extra=_requirement_references)


class OutputContract(StrictModel):
    fields: list[OutputField] = Field(min_length=1, max_length=256)
    grain: list[str] = Field(default_factory=list)
    unique_grain: bool = False
    min_rows: int = Field(default=0, ge=0)
    max_rows: int | None = Field(default=None, ge=0)


class AnalyticalPlan(StrictModel):
    # 2.0 remains readable for persisted history; new proposals use 2.1.
    version: Literal["2.0", "2.1"] = "2.0"
    question_clauses: list[QuestionClause] = Field(default_factory=list, max_length=128)
    requirements: list[Requirement] = Field(min_length=1, max_length=128)
    definitions: list[Definition] = Field(default_factory=list, max_length=128)
    nodes: list[Node] = Field(min_length=1, max_length=96)
    output: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$",
        description="ID of the final executable node from nodes[].id; never contract, fields, a column alias, or a metadata key.",
        json_schema_extra={"pattern": NODE_REFERENCE_PATTERN})
    contract: OutputContract
    mode: Literal["exploratory"] = "exploratory"

    @field_validator("mode", mode="before")
    @classmethod
    def migrate_legacy_mode(cls, value):
        # Stored/API v2.0 policy labels remain readable; only one policy executes.
        return "exploratory" if value == "strict" else value

    @model_validator(mode="after")
    def references(self):
        ids = [n.id for n in self.nodes]
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate node identifiers: " + ", ".join(sorted({key for key in ids if ids.count(key) > 1})))
        if self.output not in ids:
            raise ValueError("Unknown output node: " + self.output)
        for group in (self.requirements, self.definitions):
            if len({r.id for r in group}) != len(group):
                raise ValueError("Duplicate requirement/definition identifiers")
        self.topological()
        return self

    def topological(self) -> list[Node]:
        indexed = {n.id: n for n in self.nodes}
        visited, active, ordered, trail = set(), set(), [], []

        def visit(key):
            if key not in indexed:
                raise PydanticCustomError("graph_dependency_missing", "Unknown dependency: {dependency} required by {consumer}",
                                         {"dependency": key, "consumer": trail[-1] if trail else "plan"})
            if key in active:
                raise PydanticCustomError("graph_dependency_cycle", "Analytical dependency cycle: {path}",
                                         {"path": " -> ".join(trail[trail.index(key):] + [key])})
            if key in visited:
                return
            active.add(key)
            trail.append(key)
            for dep in indexed[key].inputs:
                visit(dep)
            active.remove(key)
            trail.pop()
            visited.add(key)
            ordered.append(indexed[key])

        for key in sorted(indexed):
            visit(key)
        return ordered

    def canonical(self) -> str:
        payload = self.model_dump(mode="json")
        payload["nodes"] = sorted(payload["nodes"], key=lambda n: n["id"])
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.canonical().encode()).hexdigest()


Expression.model_rebuild()


def col(ref: str, name: str) -> Expression:
    return Expression(kind="column", ref=ref, name=name)


def literal(value) -> Expression:
    return Expression(kind="literal", value=value)
