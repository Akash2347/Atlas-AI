from dataclasses import dataclass, field
from enum import Enum
from time import perf_counter


class WorkflowState(str, Enum):
    RECEIVED = "RECEIVED"
    SCHEMA_RESOLVED = "SCHEMA_RESOLVED"
    REQUIREMENTS_EXTRACTED = "REQUIREMENTS_EXTRACTED"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    UNRESOLVED = "UNRESOLVED"
    PLAN_GENERATED = "PLAN_GENERATED"
    PLAN_VERIFIED = "PLAN_VERIFIED"
    COMPILATION_COMPLETED = "COMPILATION_COMPLETED"
    QUERY_VERIFIED = "QUERY_VERIFIED"
    EXECUTING = "EXECUTING"
    RESULT_VERIFIED = "RESULT_VERIFIED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


@dataclass
class PlanState:
    callback: object = None
    state: WorkflowState = WorkflowState.RECEIVED
    transitions: list = field(default_factory=list)
    started: float = field(default_factory=perf_counter)

    def move(self, state, detail):
        if self.state in {WorkflowState.COMPLETED, WorkflowState.FAILED, WorkflowState.UNRESOLVED, WorkflowState.AWAITING_CLARIFICATION}:
            raise ValueError("Cannot transition a terminal analysis state")
        self.state = state
        self.transitions.append({"state": state.value, "seconds": perf_counter() - self.started})
        if self.callback:
            phase = "failed" if state == WorkflowState.FAILED else "completed" if state in {WorkflowState.COMPLETED, WorkflowState.UNRESOLVED} else "running"
            self.callback("analysis", phase, detail)
