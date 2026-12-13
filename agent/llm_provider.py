"""Local Ollama routing: SQL model for SQL; existing schema model for language/Excel."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import nullcontext
import json
import logging
import threading
import time

_LOG = logging.getLogger("atlas.performance")

from agent.cancellation import check_cancelled
from config import (
    OLLAMA_HOST, OLLAMA_SQL_MODEL, OLLAMA_SCHEMA_MODEL,
    OLLAMA_KEEP_ALIVE, OLLAMA_SCHEMA_KEEP_ALIVE, OLLAMA_NUM_CTX, OLLAMA_SQL_MAX_TOKENS,ATLAS_REASONING_MAX_TOKENS
)
from config import OLLAMA_REASONING_KEEP_ALIVE, ATLAS_REASONING_NUM_CTX, ATLAS_MODEL_CONCURRENCY

_MODEL_GATE = threading.BoundedSemaphore(ATLAS_MODEL_CONCURRENCY)


class ModelOutputTruncated(ValueError):
    def __init__(self, message, partial_output=None):
        self.partial_output = partial_output
        super().__init__(message)


class ModelContextExceeded(ValueError):
    def __init__(self, message, diagnostics=None):
        self.diagnostics = diagnostics or {}
        super().__init__(message)


def analysis_context_budget(system_prompt, user_prompt, *, max_output_tokens=None):
    """Calculate a feasible context window without truncating input."""
    estimated_input = LLMProvider._estimated_tokens(system_prompt + user_prompt)

    maximum = max(OLLAMA_NUM_CTX, ATLAS_REASONING_NUM_CTX)
    requested_output = (
        ATLAS_REASONING_MAX_TOKENS
        if max_output_tokens is None
        else max_output_tokens
    )

    if type(requested_output) is not int or requested_output <= 0:
        raise ValueError("Planning output capacity must be a positive integer")

    safety_tokens = 128
    input_headroom = (estimated_input + 1) // 2

    available_output = max(
        0,
        maximum - estimated_input - input_headroom - safety_tokens
    )

    # Output configuration is a ceiling, not a requirement to reserve
    # the entire context window.
    minimum_output = min(requested_output, 512)
    reserved = max(minimum_output, min(requested_output, available_output))

    required = (
        estimated_input
        + input_headroom
        + reserved
        + safety_tokens
    )

    context = min(
        maximum,
        max(
            ATLAS_REASONING_NUM_CTX if max_output_tokens is None else 1024,
            ((required + 1023) // 1024) * 1024
        )
    )

    try:
        physical = json.loads(user_prompt).get("schema", {})
    except (ValueError, AttributeError):
        physical = {}

    if not isinstance(physical, dict):
        physical = {}

    databases = (physical.get("sql") or {}).get("databases") or {}
    sheets = physical.get("excel") or {}

    return {
        "input_token_estimate": estimated_input,
        "reserved_output_tokens": reserved,
        "requested_output_tokens": requested_output,
        "minimum_output_tokens": minimum_output,
        "shortfall_tokens": max(0, required - maximum),
        "available_output_tokens": available_output,
        "input_headroom_tokens": input_headroom,
        "safety_tokens": safety_tokens,
        "required_tokens": required,
        "configured_context_window": maximum,
        "effective_context_window": context,
        "selected_source_count": len(databases) + len(sheets),
        "selected_table_count": (
            sum(len(db.get("tables", {})) for db in databases.values())
            + len(sheets)
        ),
        "schema_token_estimate": LLMProvider._estimated_tokens(
            json.dumps(physical, separators=(",", ":"))
        ),
        "reason": (
            "fits"
            if required <= maximum
            else "input_and_output_exceed_capacity"
        ),
    }
# Enable Atlas performance logs in the backend terminal.
_LOG.setLevel(logging.INFO)

if not _LOG.handlers:
    _handler = logging.StreamHandler()
    _handler.setLevel(logging.INFO)
    _handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
        )
    )
    _LOG.addHandler(_handler)

_LOG.propagate = False
_LOG.info("ATLAS PERFORMANCE LOGGER ENABLED")


class LLMProvider:
    compact_planning = True
    def __init__(self, provider: str = "ollama", *, host=None) -> None:
        if str(provider).strip().lower() != "ollama":
            raise ValueError("Only local Ollama is supported.")
        self.provider = "ollama"
        self.host = host or OLLAMA_HOST
        from ollama import Client as OllamaClient
        import ollama
        self._async_client_factory = getattr(ollama, "AsyncClient", None)
        from agent.ollama_transport import client_options
        self.client = OllamaClient(host=self.host, **client_options(self.host))
        self.model = OLLAMA_SQL_MODEL
        self.support_model = OLLAMA_SCHEMA_MODEL

    @staticmethod
    def _service_error(exc: Exception) -> Exception:
        message = str(exc).casefold()
        if any(term in message for term in ("out-of-memory", "out of memory", "unable to allocate", "failed to allocate")):
            from agent.runtime.execution_budget import BudgetExceeded
            return BudgetExceeded("Ollama could not load the configured model within available memory; no query was executed",
                                  code="MODEL_RESOURCE_EXHAUSTED", stage="model_loading")
        if any(token in message for token in (
            "10061", "connection refused", "failed to establish a new connection",
            "all connection attempts failed", "connection error", "connecterror",
        )):
            return ConnectionError(
                f"Local Ollama at {OLLAMA_HOST} is unreachable. "
                "Start Ollama (ollama serve), check OLLAMA_HOST, and retry."
            )
        if "model" in message and ("not found" in message or "404" in message):
            return RuntimeError(
                "The selected local Ollama model is unavailable. "
                "Check ollama list and pull the model configured for this task."
            )
        return exc

    def _chat(self, system: str, user: str, *, as_json: bool, temperature: float,
              max_tokens: int, model: str, num_ctx: int | None = None, response_schema=None, call_kind="reasoning", keep_alive=None) -> str:
        from agent.runtime.execution_budget import active_budget
        budget = active_budget.get()
        acquired = False
        try:
            with budget.stage("model_queue") if budget else nullcontext():
                while not acquired:
                    check_cancelled()
                    if budget:
                        budget.ensure_model_capacity(repair=budget.reasoning_calls + budget.sql_calls > 0)
                    acquired = _MODEL_GATE.acquire(timeout=0.05)
            arguments = dict(as_json=as_json, temperature=temperature, max_tokens=max_tokens,
                             model=model, num_ctx=num_ctx, response_schema=response_schema,
                             call_kind=call_kind, keep_alive=keep_alive)
            if getattr(self, "_async_client_factory", None) is not None:
                return asyncio.run(self._async_chat(system, user, **arguments))
            # Compatibility for in-process/test client adapters. Real SDK calls
            # use owned asynchronous I/O so cancellation also interrupts waiting.
            return self._sync_chat(system, user, **arguments)
        finally:
            if acquired:
                _MODEL_GATE.release()

    @staticmethod
    async def _await_owned(awaitable, budget, deadline, *, timeout_code="MODEL_DEADLINE", timeout_stage=None):
        from agent.runtime.execution_budget import BudgetExceeded
        task = asyncio.ensure_future(awaitable)
        try:
            while True:
                check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BudgetExceeded("The model stream reached its configured stall safeguard" if timeout_code == "MODEL_STALL" else
                                         "The model reached its configured per-operation time safeguard",
                                         code=timeout_code, stage=timeout_stage or (budget.current_stage if budget else "model_operation"))
                if budget:
                    budget.check()
                done, _ = await asyncio.wait({task}, timeout=min(0.1, remaining))
                if done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _async_chat(self, system, user, *, as_json, temperature, max_tokens, model,
                          num_ctx, response_schema, call_kind, keep_alive):
        from agent.runtime.execution_budget import active_budget
        budget = active_budget.get()
        if budget:
            budget.ensure_model_capacity(repair=budget.reasoning_calls + budget.sql_calls > 0)
            budget.consume(call_kind)
        from config import ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS, ATLAS_MODEL_STALL_TIMEOUT_SECONDS
        deadline = budget.model_deadline if budget else time.monotonic() + ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS
        started, chunks, last, stream, client = time.monotonic(), [], None, None, None
        complete_json_at = None
        nesting_state = (0, False, False)
        json_boundary_stop = False
        first_chunk_at = first_token_at = None
        chunk_count = 0
        failure_type = None
        failure_detail = None
        from config import ATLAS_MODEL_SEED
        kwargs = {"model": model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  "stream": True, "think": False,
                  "keep_alive": keep_alive if keep_alive is not None else OLLAMA_KEEP_ALIVE if model == self.model else OLLAMA_SCHEMA_KEEP_ALIVE,
                  "options": {"temperature": temperature, "seed": ATLAS_MODEL_SEED, "num_predict": max_tokens, "num_ctx": num_ctx or OLLAMA_NUM_CTX}}
        if as_json:
            kwargs["format"] = response_schema if response_schema is not None else "json"
        from agent.runtime.model_diagnostics import capture_request
        request_fingerprint = capture_request(kwargs, request_id=budget.request_id if budget else None, call_kind=call_kind)
        try:
            from agent.ollama_transport import client_options
            host = getattr(self, "host", OLLAMA_HOST)
            client = self._async_client_factory(host=host, timeout=max(0.01, deadline - time.monotonic()), **client_options(host))
            request_deadline = min(deadline, time.monotonic() + ATLAS_MODEL_STALL_TIMEOUT_SECONDS)
            stream = await self._await_owned(client.chat(**kwargs), budget, request_deadline,
                timeout_code="MODEL_STALL" if request_deadline < deadline else "MODEL_DEADLINE", timeout_stage="model_request")
            while True:
                try:
                    read_deadline = min(deadline, time.monotonic() + ATLAS_MODEL_STALL_TIMEOUT_SECONDS,
                                        complete_json_at + 0.5 if complete_json_at is not None else float("inf"))
                    chunk = await self._await_owned(stream.__anext__(), budget, read_deadline,
                        timeout_code="MODEL_STALL" if read_deadline < deadline else "MODEL_DEADLINE",
                        timeout_stage="model_first_token" if first_token_at is None else "model_streaming")
                except StopAsyncIteration:
                    break
                except Exception as exc:
                    from agent.runtime.execution_budget import BudgetExceeded
                    if complete_json_at is not None and isinstance(exc, BudgetExceeded) and exc.code in {"MODEL_DEADLINE", "MODEL_STALL"}:
                        json_boundary_stop = True
                        break  # Complete JSON already arrived; stop trailing generation.
                    raise
                last = chunk
                chunk_count += 1
                if first_chunk_at is None:
                    first_chunk_at = time.monotonic() - started
                piece = chunk["message"]["content"]
                if piece:
                    if first_token_at is None:
                        first_token_at = time.monotonic() - started
                    chunks.append(piece)
                    if response_schema and "nodes" in response_schema.get("properties", {}):
                        from agent.runtime.structured_output import check_json_nesting
                        nesting_state = check_json_nesting(piece, nesting_state, content="".join(chunks))
                    if response_schema and "nodes" in response_schema.get("properties", {}) and "}" in piece:
                        # A new complete graph node requires a closing object.
                        from agent.runtime.structured_output import check_graph_repetition
                        from config import ATLAS_MODEL_REPETITION_MAX
                        check_graph_repetition("".join(chunks), ATLAS_MODEL_REPETITION_MAX)
                    if as_json and complete_json_at is None:
                        candidate = "".join(chunks).strip()
                        if candidate.endswith(("}", "]")):
                            try:
                                decoded = json.loads(candidate)
                                if isinstance(decoded, (dict, list)):
                                    complete_json_at = time.monotonic()
                            except ValueError:
                                pass  # An incomplete nested JSON object is normal streaming.
            if (last.get("done_reason") if isinstance(last, Mapping) else getattr(last, "done_reason", None)) == "length" and complete_json_at is None:
                raise ModelOutputTruncated("Structured output reached its configured token limit; no partial plan is accepted", "".join(chunks))
            content = "".join(chunks).strip()
            if not content:
                raise ValueError("Ollama returned an empty response")
            return content
        except Exception as exc:
            failure_type = type(exc).__name__
            failure_detail = {"type": failure_type, "message": str(exc), "status_code": getattr(exc, "status_code", None)}
            import httpx
            if isinstance(exc, httpx.TimeoutException):
                from agent.runtime.execution_budget import BudgetExceeded
                connecting = isinstance(exc, httpx.ConnectTimeout)
                raise BudgetExceeded("The Ollama connection timed out" if connecting else "The local model did not finish within its operation/read safeguard",
                    code="MODEL_CONNECTION_TIMEOUT" if connecting else "MODEL_DEADLINE",
                    stage="model_connection" if connecting else budget.current_stage if budget else "model_operation") from exc
            error = self._service_error(exc)
            if error is exc:
                raise
            raise error from exc
        finally:
            # No detached inference worker: cancel the owned read, close the
            # response and its transport before releasing the model gate.
            try:
                close = getattr(stream, "aclose", None)
                if close:
                    try:
                        await asyncio.wait_for(close(), timeout=2)
                    except Exception as exc:
                        _LOG.warning("model_response_cleanup error_type=%s", type(exc).__name__)
            finally:
                transport = getattr(client, "_client", None)
                close = getattr(transport, "aclose", None)
                if close:
                    try:
                        await asyncio.wait_for(close(), timeout=2)
                    except Exception as exc:
                        _LOG.warning("model_transport_cleanup error_type=%s", type(exc).__name__)
                elapsed = time.monotonic() - started
                def metric(key):
                    value = last.get(key) if isinstance(last, Mapping) else getattr(last, key, None)
                    return value if isinstance(value, (float, int)) else None
                observed = {"model": model, "call_kind": call_kind,
                            "stage": budget.current_stage if budget else None,
                            "wall_seconds": elapsed, "prompt_tokens": metric("prompt_eval_count"),
                            "completion_tokens": metric("eval_count"), "load_duration": metric("load_duration"),
                            "prompt_eval_duration": metric("prompt_eval_duration"), "eval_duration": metric("eval_duration"),
                            "total_model_duration": metric("total_duration"), "json_boundary_stop": json_boundary_stop,
                            "request_fingerprint": request_fingerprint, "streaming": True,
                            "configured_context": kwargs["options"]["num_ctx"], "output_token_allowance": max_tokens,
                            "operation_timeout_seconds": budget.model_operation_timeout_seconds if budget else ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS,
                            "stall_timeout_seconds": ATLAS_MODEL_STALL_TIMEOUT_SECONDS,
                            "input_token_estimate": self._estimated_tokens(system + user),
                            "first_chunk_seconds": first_chunk_at, "first_token_seconds": first_token_at,
                            "received_chunks": chunk_count, "response_characters": sum(map(len, chunks)),
                            "generated_token_estimate": self._estimated_tokens("".join(chunks)),
                            "generation_observed_seconds": elapsed - first_token_at if first_token_at is not None else None,
                            "grammar_bytes": len(json.dumps(response_schema, separators=(",", ":")).encode()) if response_schema else 0,
                            "unattributed_wall_seconds": max(0.0, elapsed - metric("total_duration") / 1e9) if metric("total_duration") is not None else None,
                            "failure_type": failure_type}
                from agent.runtime.model_diagnostics import capture_output
                capture_output(request_fingerprint, "".join(chunks), request_id=budget.request_id if budget else None,
                               complete=complete_json_at is not None, failure=failure_detail)
                if budget:
                    budget.model_seconds += elapsed
                    budget.model_metrics.append(observed)
                    for field, key in (("prompt_tokens", "prompt_eval_count"), ("completion_tokens", "eval_count")):
                        if metric(key) is not None:
                            setattr(budget, field, getattr(budget, field) + int(metric(key)))
                            budget.token_usage_available = True
                    for stage, key in (("model_loading", "load_duration"), ("model_prompt_evaluation", "prompt_eval_duration"), ("model_token_generation", "eval_duration")):
                        if metric(key) is not None:
                            budget.record_stage(stage, metric(key) / 1e9)
                _LOG.info("ollama_call model=%s duration_s=%.3f prompt_chars=%d response_chars=%d prompt_tokens=%s generated_tokens=%s load_ms=%s prompt_eval_ms=%s eval_ms=%s remaining_budget=%s request_id=%s",
                          model, elapsed, len(system) + len(user), sum(map(len, chunks)), metric("prompt_eval_count"), metric("eval_count"),
                          metric("load_duration") / 1e6 if metric("load_duration") is not None else None,
                          metric("prompt_eval_duration") / 1e6 if metric("prompt_eval_duration") is not None else None,
                          metric("eval_duration") / 1e6 if metric("eval_duration") is not None else None, budget.remaining if budget else None,
                          budget.request_id if budget else None)
                _LOG.info("model_operation_diagnostics %s", json.dumps(observed))

    def _sync_chat(self, system: str, user: str, *, as_json: bool, temperature: float,
              max_tokens: int, model: str, num_ctx: int | None = None, response_schema=None, call_kind="reasoning", keep_alive=None) -> str:
        from agent.runtime.execution_budget import active_budget
        budget = active_budget.get()
        if budget:
            budget.consume(call_kind)
            # Bound first-byte/read waits as well as checkpoints between chunks.
            transport = getattr(self.client, "_client", None)
            if transport is not None:
                import httpx
                remaining = max(0.01, budget.model_deadline - time.monotonic())
                transport.timeout = httpx.Timeout(remaining)
        kwargs = {
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "think": False,
            # Keep the SQL model warm for related questions; unload other
            # models after use to avoid competing with a 7B model for VRAM.
            "keep_alive": keep_alive if keep_alive is not None else OLLAMA_KEEP_ALIVE if model == self.model else OLLAMA_SCHEMA_KEEP_ALIVE,
            "options": {"temperature": temperature, "num_predict": max_tokens,
                        "num_ctx": num_ctx or OLLAMA_NUM_CTX},
        }
        if as_json:
            kwargs["format"] = response_schema or "json"
        # A non-streaming chat call cannot be interrupted from the Stop button.
        # With streaming, each chunk is a cancellation checkpoint and closing
        # the iterator releases the Ollama HTTP response on early termination.
        check_cancelled()
        started = time.perf_counter()
        last_chunk = None
        try:
            response_stream = self.client.chat(stream=True, **kwargs)
        except Exception as exc:
            if budget:
                budget.model_seconds += time.perf_counter() - started
            _LOG.warning("ollama_call_failed model=%s duration_s=%.3f error_type=%s",
                         model, time.perf_counter() - started, type(exc).__name__)
            error = self._service_error(exc)
            if error is exc:
                raise
            raise error from exc
        parts: list[str] = []
        nesting_state = (0, False, False)
        try:
            # Ollama streams chunks in production. Some client adapters and
            # test doubles return one complete response even with stream=True.
            # Treat a mapping as ONE response, not an iterable of its keys.
            chunks = (response_stream,) if isinstance(response_stream, Mapping) else response_stream
            try:
                for chunk in chunks:
                    last_chunk = chunk
                    check_cancelled()
                    if budget:
                        budget.check()
                    piece = chunk["message"]["content"]
                    if piece:
                        parts.append(piece)
                        if response_schema and "nodes" in response_schema.get("properties", {}):
                            from agent.runtime.structured_output import check_json_nesting
                            nesting_state = check_json_nesting(piece, nesting_state, content="".join(parts))
            except Exception as exc:
                error = self._service_error(exc)
                if error is exc:
                    raise
                raise error from exc
            check_cancelled()
        finally:
            if budget:
                budget.model_seconds += time.perf_counter() - started
            close = getattr(response_stream, "close", None)
            if callable(close):
                close()
        content = "".join(parts).strip()
        # Ollama reports token counts/durations on the final streaming chunk.
        def metric(key):
            value = (last_chunk.get(key) if isinstance(last_chunk, Mapping)
                     else getattr(last_chunk, key, None))
            return value if isinstance(value, (int, float)) else None
        if budget:
            budget.check()
            for metric_name, field in (("prompt_eval_count", "prompt_tokens"), ("eval_count", "completion_tokens")):
                count = metric(metric_name)
                if count is not None:
                    setattr(budget, field, getattr(budget, field) + int(count))
                    budget.token_usage_available = True
        _LOG.info("ollama_call model=%s duration_s=%.3f prompt_chars=%d "
                  "response_chars=%d prompt_tokens=%s generated_tokens=%s "
                  "load_ms=%s eval_ms=%s",
                  model, time.perf_counter() - started, len(system) + len(user),
                  len(content), metric("prompt_eval_count"), metric("eval_count"),
                  round(metric("load_duration") / 1e6, 1) if metric("load_duration") is not None else None,
                  round(metric("eval_duration") / 1e6, 1) if metric("eval_duration") is not None else None)
        if not content:
            raise ValueError("Ollama returned an empty response")
        return content

    def _ollama_json(self, system_prompt: str, user_prompt: str,
                     max_tokens: int = 700, *, model: str | None = None, call_kind="reasoning") -> str:
        return self._chat(system_prompt, user_prompt, as_json=True,
                          temperature=0, max_tokens=max_tokens,
                          model=model or self.support_model, call_kind=call_kind)

    def generate_sql(self, system_prompt: str, user_prompt: str, *, max_tokens: int | None = None) -> str:
        from agent.schemas import SQLQuery
        limit = OLLAMA_SQL_MAX_TOKENS if max_tokens is None else max_tokens
        if type(limit) is not int or limit <= 0:
            raise ValueError("SQL generation requires a positive token allowance")
        if self._estimated_tokens(system_prompt + user_prompt) + limit + 128 > OLLAMA_NUM_CTX:
            raise ModelContextExceeded("The verified SQL planning context exceeds the configured SQL-model capacity; no constraints were truncated")
        return self._chat(system_prompt, user_prompt, as_json=True, temperature=0,
                          max_tokens=limit, model=self.model,
                          response_schema=SQLQuery.model_json_schema(), call_kind="sql")

    @staticmethod
    def _estimated_tokens(text):
        return (sum(1 for c in text if c.isascii()) + 3) // 4 + sum(len(c.encode("utf-8")) for c in text if not c.isascii())

    def generate_excel_plan(self, system_prompt: str, user_prompt: str) -> str:
        return self._ollama_json(system_prompt, user_prompt, max_tokens=850)

    def generate(self, system_prompt: str, user_prompt: str, *, call_kind="reasoning") -> str:
        return self._chat(system_prompt, user_prompt, as_json=False,
                          temperature=0.2, max_tokens=340, model=self.support_model,
                          call_kind=call_kind)

    def generate_answer(self, system_prompt: str, user_prompt: str) -> str:
        """Short, local-only data interpretation; never calls the large SQL model."""
        return self._chat(system_prompt, user_prompt, as_json=False,
                          temperature=0, max_tokens=160, model=self.support_model)

    def generate_json(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict,
    ) -> str:
        return self._chat(
            system_prompt,
            user_prompt,
            as_json=True,
            temperature=0,
            max_tokens=140,
            model=self.support_model,
            response_schema=response_schema,
            call_kind="reasoning",
        )

    def generate_analysis(
        self,
        system_prompt: str,
        user_prompt: str,
        response_schema: dict,
    ) -> str:
        # Allocate context to the actual input plus configured output capacity.
        # The canonical schema is forwarded intact as Ollama's grammar.
        # Conservative headroom around the observed ~4 characters/token English
        # workload, with a byte bound for non-ASCII identifiers. Never trim input.
        wire = response_schema.get("properties", {}).get("wire_version", {}).get("const")
        from config import ATLAS_PLANNING_MAX_TOKENS, ATLAS_REPAIR_MAX_TOKENS
        allowance = ATLAS_REPAIR_MAX_TOKENS if wire == "atlas.patch.v1" else ATLAS_PLANNING_MAX_TOKENS if wire == "atlas.compact.v1" else None
        if allowance is not None:
            try:
                expanded = json.loads(user_prompt).get("output_capacity")
            except (ValueError, AttributeError):
                expanded = None
            if type(expanded) is int:
                allowance = min(max(allowance, expanded), max(allowance, ATLAS_REASONING_MAX_TOKENS))
        capacity = analysis_context_budget(system_prompt, user_prompt, max_output_tokens=allowance)
        _LOG.info("planning_context_budget %s", json.dumps(capacity))
        if capacity["reason"] != "fits":
            raise ModelContextExceeded(
                f"Planning context requires {capacity['required_tokens']} tokens "
                f"({capacity['input_token_estimate']} input + {capacity['input_headroom_tokens']} input headroom + "
                f"{capacity['reserved_output_tokens']} output + 128 safety); "
                f"configured capacity is {capacity['configured_context_window']} tokens. No required schema was truncated.", capacity)
        from config import ATLAS_REASONING_REPAIR_TEMPERATURE
        try:
            repairing = bool(json.loads(user_prompt).get("repair_diagnostics"))
        except (ValueError, AttributeError):
            repairing = False
        return self._chat(
            system_prompt,
            user_prompt,
            as_json=True,
            temperature=ATLAS_REASONING_REPAIR_TEMPERATURE if repairing else 0,
            max_tokens=capacity["reserved_output_tokens"],
            model=self.support_model,
            response_schema=response_schema,
            call_kind="reasoning",
            num_ctx=capacity["effective_context_window"],
            keep_alive=OLLAMA_REASONING_KEEP_ALIVE,
        )
