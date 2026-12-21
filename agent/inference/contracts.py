"""Versioned, transport-independent Inference Runtime contract (v1.0.0).

Defines the exact boundary between Atlas AI's Python analytical orchestration
and any underlying model transport (current Python HTTP clients today, or a
future Rust inference service later).

Boundary invariant:
- Python owns auth, intent routing, schema discovery/authorization, SQL prompt
  construction, SQL validation/verification, SQL execution, grounding checks,
  chart contract validation, dashboards, and persistence.
- The inference transport ONLY executes model calls for the explicitly selected
  provider/model (never silent cross-provider fallback, never executes SQL,
  never accesses datasource credentials).
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import threading
import time
from typing import Any, Iterator, Protocol, runtime_checkable

CONTRACT_VERSION = "1.0.0"

NORMALIZED_ERROR_CATEGORIES = frozenset({
    "authentication",
    "permission",
    "invalid_request",
    "configuration",
    "rate_limit",
    "quota_exhaustion",
    "timeout",
    "network_failure",
    "unavailable_model",
    "temporary_provider_error",
    "malformed_response",
    "truncated_response",
    "empty_response",
    "cancelled",
    "deadline_exceeded",
    "unsupported_capability",
    "unexpected_provider_error",
})


@dataclass(frozen=True)
class TokenUsage:
    """Actual provider-reported token counts. Fields remain None when unreported (never fabricated)."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True)
class InferenceTelemetry:
    """Per-call latency, queueing, and retry telemetry."""

    queue_wait_ms: float = 0.0
    provider_latency_ms: float = 0.0
    ttft_ms: float | None = None
    retry_count: int = 0
    finish_reason: str | None = None
    transport: str = "python_urllib"
    tokens_per_second: float | None = None
    ollama_total_ms: float | None = None
    ollama_load_ms: float | None = None
    ollama_prompt_eval_ms: float | None = None
    ollama_eval_ms: float | None = None


@dataclass(frozen=True)
class InferenceRequest:
    """Versioned model invocation contract."""

    provider: str
    model: str
    messages: tuple[dict[str, str], ...]
    request_id: str
    correlation_id: str = ""
    call_kind: str = "sql_generation"
    temperature: float = 0.0
    max_tokens: int = 4096
    response_format: str = "json"
    stream: bool = False
    connect_timeout_s: float = 10.0
    read_timeout_s: float = 90.0
    deadline_epoch_s: float | None = None
    max_retries: int = 2
    contract_version: str = CONTRACT_VERSION


@dataclass(frozen=True)
class InferenceResponse:
    """Normalized non-streaming response from any inference transport."""

    provider: str
    model: str
    content: str
    parsed_json: dict[str, Any] | None = None
    usage: TokenUsage = field(default_factory=TokenUsage)
    telemetry: InferenceTelemetry = field(default_factory=InferenceTelemetry)
    request_id: str = ""
    correlation_id: str = ""
    contract_version: str = CONTRACT_VERSION


@dataclass(frozen=True)
class InferenceChunk:
    """Normalized streaming delta chunk."""

    delta: str
    done: bool = False
    usage: TokenUsage | None = None
    finish_reason: str | None = None


@runtime_checkable
class InferenceTransport(Protocol):
    """Transport-independent interface satisfied by Python adapters now and Rust HTTP later."""

    contract_version: str

    def generate(self, request: InferenceRequest) -> InferenceResponse: ...

    def stream(self, request: InferenceRequest) -> Iterator[InferenceChunk]: ...

    def cancel(self, request_id: str) -> bool: ...

    def health(self) -> dict[str, Any]: ...


class ProviderConcurrencyGates:
    """Independent per-provider bounded semaphores with cancellable acquisition.

    Prevents unbounded concurrent model calls while ensuring unrelated providers
    (e.g. AMD SQL generation and local Qwen interpretation) never serialize each other.
    """

    def __init__(self, limits: dict[str, int] | None = None) -> None:
        self._lock = threading.Lock()
        self._limits: dict[str, int] = dict(limits or {})
        self._semaphores: dict[str, threading.BoundedSemaphore] = {}
        self._active: dict[str, int] = {}
        self._peak_active: dict[str, int] = {}

    def _default_limit(self, provider: str) -> int:
        from config import ATLAS_AMD_CONCURRENCY, ATLAS_GEMINI_CONCURRENCY, ATLAS_QWEN_CONCURRENCY
        key = provider.strip().lower()
        if key in self._limits:
            return max(1, int(self._limits[key]))
        return {
            "amd": ATLAS_AMD_CONCURRENCY,
            "gemini": ATLAS_GEMINI_CONCURRENCY,
            "qwen": ATLAS_QWEN_CONCURRENCY,
            "ollama": ATLAS_QWEN_CONCURRENCY,
        }.get(key, 4)

    def _gate_for(self, provider: str) -> threading.BoundedSemaphore:
        key = provider.strip().lower()
        with self._lock:
            sem = self._semaphores.get(key)
            if sem is None:
                sem = threading.BoundedSemaphore(self._default_limit(key))
                self._semaphores[key] = sem
                self._active.setdefault(key, 0)
                self._peak_active.setdefault(key, 0)
            return sem

    def stats(self) -> dict[str, dict[str, int]]:
        with self._lock:
            return {
                k: {
                    "active": self._active.get(k, 0),
                    "peak_active": self._peak_active.get(k, 0),
                    "limit": self._default_limit(k),
                }
                for k in self._semaphores
            }

    @contextmanager
    def acquire(self, provider: str, *, timeout_s: float | None = None) -> Iterator[float]:
        """Acquire a concurrency slot for `provider`, polling cancellation every 50ms.

        Yields the elapsed queue wait time in seconds.
        """
        from agent.cancellation import check_cancelled
        from agent.runtime.execution_budget import active_budget

        key = provider.strip().lower()
        sem = self._gate_for(key)
        started = time.perf_counter()
        deadline = (time.monotonic() + timeout_s) if timeout_s is not None else float("inf")
        acquired = False
        try:
            while not acquired:
                check_cancelled()
                budget = active_budget.get()
                if budget is not None:
                    budget.check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out waiting for {key} provider concurrency slot")
                acquired = sem.acquire(timeout=min(0.05, remaining))

            wait_s = time.perf_counter() - started
            with self._lock:
                self._active[key] = self._active.get(key, 0) + 1
                self._peak_active[key] = max(self._peak_active.get(key, 0), self._active[key])

            budget = active_budget.get()
            if budget is not None and wait_s > 0:
                stage_key = f"{key}_queue_wait"
                budget.sub_stages[stage_key] = budget.sub_stages.get(stage_key, 0.0) + wait_s

            yield wait_s
        finally:
            if acquired:
                with self._lock:
                    self._active[key] = max(0, self._active.get(key, 0) - 1)
                sem.release()


_GLOBAL_PROVIDER_GATES = ProviderConcurrencyGates()


def get_provider_gates() -> ProviderConcurrencyGates:
    return _GLOBAL_PROVIDER_GATES


@contextmanager
def provider_slot(provider: str, *, timeout_s: float | None = None) -> Iterator[float]:
    with _GLOBAL_PROVIDER_GATES.acquire(provider, timeout_s=timeout_s) as wait_s:
        yield wait_s
