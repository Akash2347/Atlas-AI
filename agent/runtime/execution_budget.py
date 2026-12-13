from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import logging
import os
from time import monotonic, perf_counter
from uuid import uuid4

from agent.cancellation import check_cancelled


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in ("total", "available", "page_total", "page_available",
                                          "virtual_total", "virtual_available", "extended")]


def memory_snapshot():
    """Optional Windows telemetry; no process contents or enforcement threshold."""
    if os.name != "nt":
        return {}
    status = _MemoryStatus()
    status.length = ctypes.sizeof(status)
    try:
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return {"available_ram_bytes": status.available, "ram_load_percent": status.load}
    except (AttributeError, OSError):
        pass
    return {}


class BudgetExceeded(ValueError):
    def __init__(self, message, *, code="ANALYSIS_DEADLINE", stage=None):
        self.code, self.stage = code, stage
        super().__init__(message)


@dataclass
class ExecutionBudget:
    max_reasoning_calls: int = 3
    max_sql_calls: int = 1
    max_active_candidates: int = 3
    timeout_seconds: float | None = None
    max_repairs: int = 3
    started: float = field(default_factory=monotonic)
    reasoning_calls: int = 0
    sql_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    token_usage_available: bool = False
    model_seconds: float = 0.0
    execution_reserve_seconds: float = 10.0
    min_repair_seconds: float = 15.0
    min_model_seconds: float = 0.05
    stages: dict[str, float] = field(default_factory=dict)
    sub_stages: dict[str, float] = field(default_factory=dict)
    sub_stage_statuses: dict[str, str] = field(default_factory=dict)
    model_metrics: list[dict] = field(default_factory=list)
    sql_proposals: list[dict] = field(default_factory=list)
    current_stage: str = "received"
    failure_stage: str | None = None
    request_id: str = field(default_factory=lambda: uuid4().hex)
    model_operation_timeout_seconds: float = 900.0
    operation_deadlines: list[tuple[str, float]] = field(default_factory=list)
    structural_candidate_attempts: int = 0
    resource_metrics: dict = field(default_factory=dict)
    reference_timestamp: datetime = field(default_factory=lambda: datetime.now().astimezone())
    repair_metrics: dict = field(default_factory=dict)
    provider_wait_seconds: float = 0.0
    provider_calls: int = 0

    @classmethod
    def configured(cls):
        import config
        return cls(config.ATLAS_REASONING_MAX_CALLS, config.ATLAS_SQL_GENERATION_MAX_CALLS,
                   config.ATLAS_MAX_ACTIVE_CANDIDATES, None,
                   execution_reserve_seconds=config.ATLAS_EXECUTION_RESERVE_SECONDS,
                   min_repair_seconds=config.ATLAS_MIN_REPAIR_SECONDS, min_model_seconds=config.ATLAS_MIN_MODEL_SECONDS,
                   model_operation_timeout_seconds=config.ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS)

    @property
    def deadline(self):
        return self.started + self.timeout_seconds if self.timeout_seconds is not None else float("inf")

    @property
    def remaining(self):
        return max(0.0, self.deadline - monotonic())

    @property
    def model_deadline(self):
        return min(self.deadline - self.execution_reserve_seconds, monotonic() + self.model_operation_timeout_seconds)

    def can_start_model(self, *, repair=False):
        estimate = self.min_repair_seconds if repair else self.min_model_seconds
        if repair and self.model_metrics:
            estimate = max(estimate, self.model_metrics[-1].get("wall_seconds", 0.0))
        return self.remaining > self.execution_reserve_seconds + estimate

    def ensure_model_capacity(self, *, repair=False):
        self.check()
        if not self.can_start_model(repair=repair):
            raise BudgetExceeded("Insufficient planning time remains while preserving verification and execution time",
                                 code="REPAIR_BUDGET_INSUFFICIENT" if repair else "PLANNING_BUDGET_INSUFFICIENT",
                                 stage=self.current_stage)

    @contextmanager
    def stage(self, name):
        self.check()
        previous, self.current_stage = self.current_stage, name
        start = perf_counter()
        status = "SUCCESS"
        try:
            yield
        except BaseException:
            status = "FAILED"
            self.failure_stage = name
            raise
        finally:
            elapsed = perf_counter() - start
            self.record_stage(name, elapsed, status=status)
            self.current_stage = previous

    def record_stage(self, name, seconds, *, status="SUCCESS"):
        self.stages[name] = self.stages.get(name, 0.0) + seconds
        resources = memory_snapshot()
        if resources:
            self.resource_metrics["minimum_available_ram_bytes"] = min(
                self.resource_metrics.get("minimum_available_ram_bytes", resources["available_ram_bytes"]), resources["available_ram_bytes"])
            self.resource_metrics["peak_ram_load_percent"] = max(
                self.resource_metrics.get("peak_ram_load_percent", 0), resources["ram_load_percent"])
        import config
        if config.ATLAS_PERFORMANCE_LOGGING:
            logging.getLogger("atlas.performance").info(
                "[ATLAS][REQ:%s][%s] %.3fs status=%s",
                self.request_id, name.upper(), seconds, status)

    @contextmanager
    def substage(self, name):
        self.check()
        start = perf_counter()
        state = {"status": "SUCCESS"}
        try:
            yield state
        except BaseException:
            state["status"] = "FAILED"
            raise
        finally:
            elapsed = perf_counter() - start
            self.sub_stages[name] = self.sub_stages.get(name, 0.0) + elapsed
            self.sub_stage_statuses[name] = state["status"]
            import config
            if config.ATLAS_PERFORMANCE_LOGGING:
                logging.getLogger("atlas.performance").info(
                    "[ATLAS][REQ:%s][%s] %.3fs status=%s",
                    self.request_id, name.upper(), elapsed, state["status"])

    def check(self):
        check_cancelled()
        for name, deadline in self.operation_deadlines:
            if monotonic() >= deadline:
                raise BudgetExceeded("The external operation reached its configured time safeguard", code="OPERATION_TIMEOUT", stage=name)
        if self.remaining <= 0:
            raise BudgetExceeded("Analysis exceeded its request deadline", stage=self.current_stage)

    @contextmanager
    def operation(self, name, timeout_seconds):
        self.check()
        self.operation_deadlines.append((name, monotonic() + timeout_seconds))
        try:
            yield
            self.check()
        finally:
            self.operation_deadlines.pop()

    def consume(self, kind="reasoning"):
        self.check()
        field_name, maximum = (("sql_calls", self.max_sql_calls) if kind == "sql"
                               else ("reasoning_calls", self.max_reasoning_calls))
        if getattr(self, field_name) >= maximum:
            raise BudgetExceeded(f"{kind} model-call budget exhausted", code="MODEL_CALL_LIMIT", stage=self.current_stage)
        setattr(self, field_name, getattr(self, field_name) + 1)


active_budget: ContextVar[ExecutionBudget | None] = ContextVar("atlas_budget", default=None)


@contextmanager
def budgeted_lock(lock, budget):
    acquired = False
    try:
        with budget.stage("workspace_queue"):
            while not acquired:
                budget.check()
                acquired = lock.acquire(timeout=min(0.1, max(0.001, budget.remaining)))
        yield
    finally:
        if acquired:
            lock.release()
