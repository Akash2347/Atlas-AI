"""Python HTTP transport adapter for the Atlas Rust Inference Engine.

Satisfies the versioned InferenceTransport contract (v1.0.0), translates Rust
responses/telemetry into ExecutionBudget & ModelGatewayError, and propagates
explicit request cancellation directly to Rust's /v1/cancel/{request_id}.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Iterator

import httpx

from agent.cancellation import CancelledGeneration, check_cancelled, get_cancel_event
from web_api.error_handling import redact_sensitive
from agent.inference.contracts import (
    CONTRACT_VERSION,
    InferenceChunk,
    InferenceRequest,
    InferenceResponse,
    InferenceTelemetry,
    TokenUsage,
)
from agent.runtime.execution_budget import BudgetExceeded, active_budget

LOG = logging.getLogger("atlas.inference.rust_transport")


def is_rust_transport_enabled() -> bool:
    """Return True when the Rust inference transport should be used.

    Precedence:
    - ATLAS_INFERENCE_TRANSPORT=python -> explicitly forces Python rollback transport.
    - ATLAS_INFERENCE_TRANSPORT=rust   -> explicitly selects Rust transport.
    - Default (unset)                  -> Rust when ATLAS_INFERENCE_TOKEN is configured,
                                          otherwise Python (safe for offline unit tests).
    """
    raw_mode = os.getenv("ATLAS_INFERENCE_TRANSPORT", "").strip().lower()
    if raw_mode == "python":
        return False
    if raw_mode == "rust":
        return True
    return bool(os.getenv("ATLAS_INFERENCE_TOKEN", "").strip())


def _rust_base_url() -> str:
    return os.getenv("ATLAS_INFERENCE_URL", "http://127.0.0.1:8790").strip().rstrip("/")


def _rust_auth_token() -> str:
    return os.getenv("ATLAS_INFERENCE_TOKEN", "").strip()


def _request_to_wire(req: InferenceRequest, *, user_id: str | None = None, chat_id: str | None = None,
                     num_ctx: int | None = None, keep_alive: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contract_version": req.contract_version or CONTRACT_VERSION,
        "request_id": req.request_id,
        "correlation_id": req.correlation_id,
        "provider": req.provider.strip().lower(),
        "model": req.model,
        "operation": "stream" if req.stream else ("generate_json" if req.response_format == "json" else "generate"),
        "call_kind": req.call_kind,
        "messages": [dict(m) for m in req.messages],
        "temperature": float(req.temperature),
        "max_tokens": int(req.max_tokens) if req.max_tokens else None,
        "response_format": req.response_format,
        "stream": bool(req.stream),
        "connect_timeout_s": float(req.connect_timeout_s),
        "read_timeout_s": float(req.read_timeout_s),
        "max_retries": int(req.max_retries),
    }
    if req.deadline_epoch_s is not None:
        payload["deadline_epoch_s"] = float(req.deadline_epoch_s)
    if user_id is not None:
        payload["user_id"] = str(user_id)
    if chat_id is not None:
        payload["chat_id"] = str(chat_id)
    if num_ctx is not None:
        payload["num_ctx"] = int(num_ctx)
    if keep_alive is not None:
        payload["keep_alive"] = str(keep_alive)
    return payload


def _parse_token_usage(raw: Any) -> TokenUsage:
    if not isinstance(raw, dict):
        return TokenUsage()
    p = raw.get("prompt_tokens")
    c = raw.get("completion_tokens")
    t = raw.get("total_tokens")
    return TokenUsage(
        prompt_tokens=int(p) if isinstance(p, int) else None,
        completion_tokens=int(c) if isinstance(c, int) else None,
        total_tokens=int(t) if isinstance(t, int) else None,
    )


def _parse_telemetry(raw: Any) -> InferenceTelemetry:
    if not isinstance(raw, dict):
        return InferenceTelemetry(transport="rust_reqwest")
    return InferenceTelemetry(
        queue_wait_ms=float(raw.get("queue_wait_ms") or 0.0),
        provider_latency_ms=float(raw.get("provider_latency_ms") or 0.0),
        ttft_ms=float(raw["ttft_ms"]) if isinstance(raw.get("ttft_ms"), (int, float)) else None,
        retry_count=int(raw.get("retry_count") or 0),
        finish_reason=raw.get("finish_reason") if isinstance(raw.get("finish_reason"), str) else None,
        transport=str(raw.get("transport") or "rust_reqwest"),
        tokens_per_second=float(raw["tokens_per_second"]) if isinstance(raw.get("tokens_per_second"), (int, float)) else None,
        ollama_total_ms=float(raw["ollama_total_ms"]) if isinstance(raw.get("ollama_total_ms"), (int, float)) else None,
        ollama_load_ms=float(raw["ollama_load_ms"]) if isinstance(raw.get("ollama_load_ms"), (int, float)) else None,
        ollama_prompt_eval_ms=float(raw["ollama_prompt_eval_ms"]) if isinstance(raw.get("ollama_prompt_eval_ms"), (int, float)) else None,
        ollama_eval_ms=float(raw["ollama_eval_ms"]) if isinstance(raw.get("ollama_eval_ms"), (int, float)) else None,
    )


class RustInferenceTransport:
    """Thread-safe HTTP client adapter talking to atlas-inference-engine."""

    contract_version = CONTRACT_VERSION

    def __init__(
        self,
        *,
        base_url: str | None = None,
        auth_token: str | None = None,
        connect_timeout_s: float = 5.0,
        default_read_timeout_s: float = 120.0,
    ) -> None:
        self.base_url = (base_url or _rust_base_url()).rstrip("/")
        self.auth_token = (auth_token if auth_token is not None else _rust_auth_token()).strip()
        self.connect_timeout_s = max(0.5, float(connect_timeout_s))
        self.default_read_timeout_s = max(1.0, float(default_read_timeout_s))
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(self.default_read_timeout_s, connect=self.connect_timeout_s),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )
        # Track active rust sub-request IDs mapped from parent Atlas request_id so
        # POST /api/chat/stop can immediately cancel the exact in-flight Rust operation.
        self._active_lock = threading.Lock()
        self._parent_to_rust_ids: dict[str, set[str]] = {}

    def close(self) -> None:
        self._client.close()

    def _sanitize_detail(self, exc: Exception) -> str:
        detail = redact_sensitive(str(exc))
        if self.auth_token:
            detail = detail.replace(self.auth_token, "[REDACTED]")
        return detail[:240]

    def _headers(self, correlation_id: str = "") -> dict[str, str]:
        if not self.auth_token:
            from agent.gemini_qwen_pipeline import ModelGatewayError
            raise ModelGatewayError(
                "ATLAS_INFERENCE_TOKEN is required when Rust inference transport is enabled",
                provider="runtime",
                model="rust",
                category="configuration",
            )
        headers = {
            "Content-Type": "application/json",
            "X-Atlas-Internal-Token": self.auth_token,
        }
        if correlation_id:
            headers["X-Correlation-Id"] = correlation_id
        return headers

    def _track_active(self, parent_id: str, rust_req_id: str) -> None:
        if not parent_id:
            return
        with self._active_lock:
            self._parent_to_rust_ids.setdefault(parent_id, set()).add(rust_req_id)

    def _untrack_active(self, parent_id: str, rust_req_id: str) -> None:
        if not parent_id:
            return
        with self._active_lock:
            s = self._parent_to_rust_ids.get(parent_id)
            if s is not None:
                s.discard(rust_req_id)
                if not s:
                    self._parent_to_rust_ids.pop(parent_id, None)

    def cancel_for_parent(self, parent_request_id: str) -> list[dict[str, Any]]:
        """Immediately cancel all active Rust operations owned by `parent_request_id`."""
        with self._active_lock:
            rust_ids = list(self._parent_to_rust_ids.get(str(parent_request_id), ()))
        if not rust_ids:
            # Also try cancelling the parent_request_id directly in case IDs match 1:1
            rust_ids = [str(parent_request_id)]
        results = []
        for rid in rust_ids:
            try:
                results.append(self.cancel(rid))
            except Exception:
                pass
        return results

    def _start_cancel_watcher(self, rust_req_id: str) -> tuple[threading.Event, threading.Thread | None]:
        """Bridge Python threading.Event cancellation directly to Rust /v1/cancel/{id}."""
        done = threading.Event()
        cancel_ev = get_cancel_event()
        if cancel_ev is None:
            return done, None

        def _watch():
            while not done.is_set():
                if cancel_ev.wait(timeout=0.03):
                    if not done.is_set():
                        try:
                            self.cancel(rust_req_id)
                        except Exception:
                            pass
                    return

        t = threading.Thread(target=_watch, daemon=True)
        t.start()
        return done, t

    def _raise_from_error_response(self, resp: httpx.Response, provider: str, model: str) -> None:
        from agent.gemini_qwen_pipeline import ModelGatewayError

        try:
            body = resp.json()
        except Exception:
            body = {}
        category = str(body.get("category") or "unexpected_provider_error")
        message = str(body.get("message") or f"{provider} request failed ({category})")
        if category == "cancelled" or resp.status_code == 499:
            raise CancelledGeneration("Generation stopped by the user.")
        if category == "deadline_exceeded":
            raise BudgetExceeded(message, code="ANALYSIS_DEADLINE", stage="model_gateway")
        raise ModelGatewayError(
            message,
            provider=str(body.get("provider") or provider),
            model=str(body.get("model") or model),
            category=category,
            retryable=bool(body.get("retryable", False)),
            status_code=body.get("status_code") if isinstance(body.get("status_code"), int) else resp.status_code,
            provider_code=body.get("provider_code"),
            retry_after=body.get("retry_after_s"),
            attempted_models=tuple(body.get("attempted_models") or ()),
        )

    def _record_budget(self, req: InferenceRequest, parsed: InferenceResponse, wall_s: float) -> None:
        budget = active_budget.get()
        if budget is None:
            return
        budget.provider_calls += 1
        budget.provider_wait_seconds += parsed.telemetry.provider_latency_ms / 1000.0
        if parsed.telemetry.queue_wait_ms > 0:
            stage_key = f"{parsed.provider}_queue_wait"
            budget.sub_stages[stage_key] = budget.sub_stages.get(stage_key, 0.0) + (parsed.telemetry.queue_wait_ms / 1000.0)
        if parsed.telemetry.retry_count > 0:
            budget.resource_metrics["provider_retries"] = (
                int(budget.resource_metrics.get("provider_retries", 0)) + parsed.telemetry.retry_count
            )
        p_tok = parsed.usage.prompt_tokens
        c_tok = parsed.usage.completion_tokens
        if isinstance(p_tok, int) and isinstance(c_tok, int):
            budget.prompt_tokens += p_tok
            budget.completion_tokens += c_tok
            budget.token_usage_available = True
            budget.model_metrics.append({
                "provider": parsed.provider,
                "model": parsed.model,
                "call_kind": req.call_kind,
                "wall_seconds": wall_s,
                "prompt_tokens": p_tok,
                "completion_tokens": c_tok,
                "ttft": (parsed.telemetry.ttft_ms / 1000.0) if parsed.telemetry.ttft_ms is not None else None,
                "streaming": req.stream,
                "transport": "rust_reqwest",
            })

    def _execute_endpoint(
        self,
        endpoint: str,
        request: InferenceRequest,
        *,
        user_id: str | None = None,
        chat_id: str | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
    ) -> InferenceResponse:
        from agent.gemini_qwen_pipeline import ModelGatewayError

        check_cancelled()
        budget = active_budget.get()
        parent_id = getattr(budget, "request_id", "") if budget else ""
        payload = _request_to_wire(
            request, user_id=user_id, chat_id=chat_id, num_ctx=num_ctx, keep_alive=keep_alive
        )
        timeout = httpx.Timeout(
            max(1.0, float(request.read_timeout_s) + 5.0),
            connect=self.connect_timeout_s,
        )
        self._track_active(parent_id, request.request_id)
        done_ev, watcher = self._start_cancel_watcher(request.request_id)
        started = time.perf_counter()
        try:
            resp = self._client.post(
                endpoint,
                headers=self._headers(request.correlation_id),
                json=payload,
                timeout=timeout,
            )
        except httpx.TimeoutException as exc:
            check_cancelled()
            elapsed_s = time.perf_counter() - started
            LOG.error(
                "rust_transport_failure stage=%s provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=timeout error_type=%s elapsed_s=%.3f detail=%s",
                endpoint, request.provider, request.model, request.request_id, request.correlation_id,
                type(exc).__name__, elapsed_s, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"{request.provider} request timed out via Rust inference engine",
                provider=request.provider,
                model=request.model,
                category="timeout",
                retryable=True,
            ) from exc
        except httpx.ConnectError as exc:
            check_cancelled()
            elapsed_s = time.perf_counter() - started
            LOG.error(
                "rust_transport_failure stage=%s provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=connect_error error_type=%s elapsed_s=%.3f detail=%s",
                endpoint, request.provider, request.model, request.request_id, request.correlation_id,
                type(exc).__name__, elapsed_s, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"Rust inference engine is unreachable for {request.provider}",
                provider=request.provider,
                model=request.model,
                category="provider_unavailable",
                provider_code="RUST_SERVICE_UNAVAILABLE",
                retryable=False,
            ) from exc
        except httpx.HTTPError as exc:
            check_cancelled()
            elapsed_s = time.perf_counter() - started
            if isinstance(exc, httpx.RemoteProtocolError):
                transport_kind = "remote_protocol_error"
                # Server closed connection after receiving the request; avoid duplicating a
                # potentially already-executed upstream LLM call.
                retryable = False
            elif isinstance(exc, httpx.ReadError):
                transport_kind = "read_error"
                retryable = True
            elif isinstance(exc, httpx.WriteError):
                transport_kind = "write_error"
                retryable = True
            else:
                transport_kind = "http_error"
                retryable = True
            LOG.error(
                "rust_transport_failure stage=%s provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=%s error_type=%s elapsed_s=%.3f detail=%s",
                endpoint, request.provider, request.model, request.request_id, request.correlation_id,
                transport_kind, type(exc).__name__, elapsed_s, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"Rust inference engine transport failure for {request.provider} ({transport_kind})",
                provider=request.provider,
                model=request.model,
                category="transport_error",
                provider_code=f"RUST_{transport_kind.upper()}",
                retryable=retryable,
            ) from exc
        finally:
            done_ev.set()
            self._untrack_active(parent_id, request.request_id)
            if watcher is not None:
                watcher.join(timeout=0.1)

        if resp.status_code >= 400:
            self._raise_from_error_response(resp, request.provider, request.model)

        data = resp.json()
        parsed = InferenceResponse(
            provider=str(data.get("provider") or request.provider),
            model=str(data.get("model") or request.model),
            content=str(data.get("content") or ""),
            parsed_json=data.get("parsed_json") if isinstance(data.get("parsed_json"), dict) else None,
            usage=_parse_token_usage(data.get("usage")),
            telemetry=_parse_telemetry(data.get("telemetry")),
            request_id=str(data.get("request_id") or request.request_id),
            correlation_id=str(data.get("correlation_id") or request.correlation_id),
            contract_version=str(data.get("contract_version") or CONTRACT_VERSION),
        )
        self._record_budget(request, parsed, time.perf_counter() - started)
        return parsed

    def generate(
        self,
        request: InferenceRequest,
        *,
        user_id: str | None = None,
        chat_id: str | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
    ) -> InferenceResponse:
        return self._execute_endpoint(
            "/v1/generate",
            request,
            user_id=user_id,
            chat_id=chat_id,
            num_ctx=num_ctx,
            keep_alive=keep_alive,
        )

    def generate_json(
        self,
        request: InferenceRequest,
        *,
        user_id: str | None = None,
        chat_id: str | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
    ) -> InferenceResponse:
        return self._execute_endpoint(
            "/v1/generate_json",
            request,
            user_id=user_id,
            chat_id=chat_id,
            num_ctx=num_ctx,
            keep_alive=keep_alive,
        )

    def stream(
        self,
        request: InferenceRequest,
        *,
        user_id: str | None = None,
        chat_id: str | None = None,
        num_ctx: int | None = None,
        keep_alive: str | None = None,
    ) -> Iterator[InferenceChunk]:
        from agent.gemini_qwen_pipeline import ModelGatewayError

        check_cancelled()
        budget = active_budget.get()
        parent_id = getattr(budget, "request_id", "") if budget else ""
        payload = _request_to_wire(
            request, user_id=user_id, chat_id=chat_id, num_ctx=num_ctx, keep_alive=keep_alive
        )
        payload["stream"] = True
        payload["operation"] = "stream"
        timeout = httpx.Timeout(max(1.0, float(request.read_timeout_s) + 5.0), connect=self.connect_timeout_s)
        self._track_active(parent_id, request.request_id)
        done_ev, watcher = self._start_cancel_watcher(request.request_id)
        try:
            with self._client.stream(
                "POST",
                "/v1/stream",
                headers=self._headers(request.correlation_id),
                json=payload,
                timeout=timeout,
            ) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    self._raise_from_error_response(resp, request.provider, request.model)
                for line in resp.iter_lines():
                    check_cancelled()
                    if not line or not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    data = json.loads(raw)
                    if data.get("error"):
                        err = data["error"]
                        cat = str(err.get("category") or "unexpected_provider_error")
                        if cat == "cancelled":
                            raise CancelledGeneration("Generation stopped by the user.")
                        raise ModelGatewayError(
                            str(err.get("message") or "Stream failed"),
                            provider=str(err.get("provider") or request.provider),
                            model=str(err.get("model") or request.model),
                            category=cat,
                            retryable=bool(err.get("retryable", False)),
                            status_code=err.get("status_code"),
                        )
                    yield InferenceChunk(
                        delta=str(data.get("delta") or ""),
                        done=bool(data.get("done", False)),
                        usage=_parse_token_usage(data.get("usage")) if data.get("usage") else None,
                        finish_reason=data.get("finish_reason"),
                    )
        except httpx.TimeoutException as exc:
            check_cancelled()
            LOG.error(
                "rust_transport_failure stage=/v1/stream provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=timeout error_type=%s detail=%s",
                request.provider, request.model, request.request_id, request.correlation_id,
                type(exc).__name__, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"{request.provider} stream timed out via Rust inference engine",
                provider=request.provider,
                model=request.model,
                category="timeout",
                retryable=True,
            ) from exc
        except httpx.ConnectError as exc:
            check_cancelled()
            LOG.error(
                "rust_transport_failure stage=/v1/stream provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=connect_error error_type=%s detail=%s",
                request.provider, request.model, request.request_id, request.correlation_id,
                type(exc).__name__, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"Rust inference engine is unreachable for {request.provider}",
                provider=request.provider,
                model=request.model,
                category="provider_unavailable",
                provider_code="RUST_SERVICE_UNAVAILABLE",
                retryable=False,
            ) from exc
        except httpx.HTTPError as exc:
            check_cancelled()
            transport_kind = "remote_protocol_error" if isinstance(exc, httpx.RemoteProtocolError) else "http_error"
            LOG.error(
                "rust_transport_failure stage=/v1/stream provider=%s model=%s request_id=%s correlation_id=%s "
                "transport_kind=%s error_type=%s detail=%s",
                request.provider, request.model, request.request_id, request.correlation_id,
                transport_kind, type(exc).__name__, self._sanitize_detail(exc),
            )
            raise ModelGatewayError(
                f"Rust inference engine stream transport failure for {request.provider} ({transport_kind})",
                provider=request.provider,
                model=request.model,
                category="transport_error",
                provider_code=f"RUST_{transport_kind.upper()}",
                retryable=not isinstance(exc, httpx.RemoteProtocolError),
            ) from exc
        finally:
            done_ev.set()
            self._untrack_active(parent_id, request.request_id)
            if watcher is not None:
                watcher.join(timeout=0.1)

    def cancel(self, request_id: str) -> dict[str, Any]:
        resp = self._client.post(
            f"/v1/cancel/{request_id}",
            headers=self._headers(),
            timeout=httpx.Timeout(3.0, connect=2.0),
        )
        return resp.json() if resp.status_code < 400 else {"request_id": request_id, "outcome": "error", "terminated": False}

    def status(self, request_id: str) -> dict[str, Any] | None:
        resp = self._client.get(
            f"/v1/status/{request_id}",
            headers=self._headers(),
            timeout=httpx.Timeout(3.0, connect=2.0),
        )
        return resp.json() if resp.status_code == 200 else None

    def health(self) -> dict[str, Any]:
        resp = self._client.get("/health", timeout=httpx.Timeout(3.0, connect=2.0))
        resp.raise_for_status()
        return resp.json()

    def ready(self) -> dict[str, Any]:
        resp = self._client.get("/ready", timeout=httpx.Timeout(3.0, connect=2.0))
        resp.raise_for_status()
        return resp.json()

    def metrics(self) -> dict[str, Any]:
        resp = self._client.get("/v1/metrics", headers=self._headers(), timeout=httpx.Timeout(3.0, connect=2.0))
        resp.raise_for_status()
        return resp.json()

    def check_provider(self, provider: str) -> dict[str, Any]:
        from agent.gemini_qwen_pipeline import ModelGatewayError

        try:
            resp = self._client.post(
                f"/v1/providers/{provider}/check",
                headers=self._headers(),
                timeout=httpx.Timeout(15.0, connect=3.0),
            )
        except httpx.ConnectError as exc:
            raise ModelGatewayError(
                "Rust inference service is unavailable.",
                provider="runtime",
                model=provider,
                category="rust_service_unavailable",
                retryable=True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise ModelGatewayError(
                "Rust inference service health check timed out.",
                provider="runtime",
                model=provider,
                category="rust_service_timeout",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ModelGatewayError(
                "Rust inference service transport failure.",
                provider="runtime",
                model=provider,
                category="rust_transport_error",
                retryable=True,
            ) from exc
        if resp.status_code >= 400:
            self._raise_from_error_response(resp, provider, "check")
        return resp.json()


_SHARED_TRANSPORT_LOCK = threading.Lock()
_SHARED_TRANSPORT: RustInferenceTransport | None = None


def get_rust_transport() -> RustInferenceTransport:
    """Return a shared, connection-pooled RustInferenceTransport bound to current env config."""
    global _SHARED_TRANSPORT
    url = _rust_base_url()
    token = _rust_auth_token()
    with _SHARED_TRANSPORT_LOCK:
        if _SHARED_TRANSPORT is None or _SHARED_TRANSPORT.base_url != url or _SHARED_TRANSPORT.auth_token != token:
            if _SHARED_TRANSPORT is not None:
                try:
                    _SHARED_TRANSPORT.close()
                except Exception:
                    pass
            _SHARED_TRANSPORT = RustInferenceTransport(base_url=url, auth_token=token)
        return _SHARED_TRANSPORT
