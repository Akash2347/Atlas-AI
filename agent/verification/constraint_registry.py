from enum import Enum
from typing import Literal

from pydantic import Field, model_validator

from agent.reasoning.analytical_ir import Expression, SourceReference, StrictModel


class SemanticMetricResolution(StrictModel):
    requested_metric: str
    outcome: Literal["RESOLVED_VERIFIED", "RESOLVED_INFERRED", "AMBIGUOUS", "UNSUPPORTED"]
    semantic_state: Literal["VERIFIED", "INFERRED", "AMBIGUOUS", "UNSUPPORTED"]
    source_scope: dict[str, SourceReference] = Field(default_factory=dict)
    candidate_expression: Expression | None = None
    physical_bindings: list[dict] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    execution_authorized: bool = False
    candidate_id: str | None = None
    concept_id: str | None = None
    formula_template: str | None = None
    display_formula: str | None = None
    aggregation: str | None = None
    input_grain: dict = Field(default_factory=dict)
    output_grain: list[str] = Field(default_factory=list)
    ontology_version: str | None = None
    missing_information: list[str] = Field(default_factory=list)


class Status(str, Enum):
    VERIFIED = "VERIFIED"
    INVALID = "INVALID"
    UNRESOLVED = "UNRESOLVED"


class AggregateBinding(StrictModel):
    definition: str
    source: SourceReference
    column: str
    operator: str
    distinct: bool = False


class Diagnostic(StrictModel):
    constraint: str
    status: Status
    node: str | None = None
    requirement: str | None = None
    clause_id: str | None = None
    clause_text: str | None = None
    reason: str
    evidence: list[str] = Field(default_factory=list)
    repair: str | None = None
    expression: str | None = None
    expected: str | None = None
    observed: dict | None = None
    deterministic_repair_possible: bool | None = None
    aggregate_binding: AggregateBinding | None = None
    category: Literal["USER_AMBIGUITY", "SCHEMA_RESOLUTION_FAILURE", "IR_VALIDATION_FAILURE",
        "GRAPH_VALIDATION_FAILURE", "CONTEXT_CAPACITY_FAILURE", "MODEL_OUTPUT_FAILURE",
        "SQL_COMPILATION_FAILURE", "EXECUTION_FAILURE"] | None = None
    repair_kind: str | None = None

    @model_validator(mode="after")
    def classify(self):
        if self.category is None and self.status != Status.VERIFIED:
            category = {"schema_reference": "SCHEMA_RESOLUTION_FAILURE", "dependency_validity": "GRAPH_VALIDATION_FAILURE",
                        "model_output": "MODEL_OUTPUT_FAILURE", "backend_capability": "SQL_COMPILATION_FAILURE"}.get(
                            self.constraint, "IR_VALIDATION_FAILURE")
            object.__setattr__(self, "category", category)
        if self.status != Status.VERIFIED and self.repair_kind is None:
            kind = {"schema_reference": "PHYSICAL_BINDING_INVALID", "grain_consistency": "AGGREGATION_GRAIN_INVALID",
                    "output_contract": "REQUIRED_OUTPUT_MISSING", "requirement_coverage": "REQUIRED_OUTPUT_MISSING",
                    "dependency_validity": "ALIAS_LINEAGE_INVALID", "join_relationship": "RELATIONSHIP_INVALID",
                    "join_cardinality": "RELATIONSHIP_INVALID", "backend_capability": "DIALECT_INVALID",
                    "defined_metric": "DERIVED_EXPRESSION_INVALID"}.get(self.constraint)
            if self.constraint == "business_definition":
                kind = "SEMANTIC_EVIDENCE_MISSING" if self.category == "USER_AMBIGUITY" else "DERIVED_EXPRESSION_INVALID"
            object.__setattr__(self, "repair_kind", kind)
        return self


class VerificationReport(StrictModel):
    diagnostics: list[Diagnostic] = Field(default_factory=list)

    @property
    def verified(self):
        return bool(self.diagnostics) and all(d.status == Status.VERIFIED for d in self.diagnostics)

    @property
    def failures(self):
        return [d for d in self.diagnostics if d.status != Status.VERIFIED]


class ConstraintRegistry:
    def __init__(self):
        self.constraints = {}

    def register(self, name):
        def decorate(fn):
            self.constraints[name] = fn
            return fn
        return decorate

    def verify(self, context):
        report = VerificationReport()
        for name, check in self.constraints.items():
            diagnostics = list(check(context))
            report.diagnostics.extend(diagnostics or [Diagnostic(
                constraint=name, status=Status.VERIFIED, reason="Constraint satisfied",
                evidence=["Checked graph nodes: " + ", ".join(n.id for n in context.plan.topological()),
                          "Verified output fields: " + ", ".join(f.name for f in context.plan.contract.fields)])])
        return report
