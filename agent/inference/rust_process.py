"""Managed startup, readiness verification, and graceful shutdown for Atlas Rust Inference Engine.

Ensures `atlas-inference-engine` is running and auth-verified when
`ATLAS_INFERENCE_TRANSPORT=rust`, without duplicating an already-running
process, without silently falling back to Python, and without leaking secrets.
"""
from __future__ import annotations

import atexit
from collections import deque
from dataclasses import dataclass, field
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from agent.inference.rust_transport import _rust_auth_token, _rust_base_url, is_rust_transport_enabled
from web_api.error_handling import redact_sensitive

LOG = logging.getLogger("atlas.inference.rust_process")
ROOT = Path(__file__).resolve().parents[2]
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


@dataclass(frozen=True)
class RustProcessStatus:
    ready: bool
    status: str  # "started" | "already_running" | "disabled" | "failed"
    category: str  # "ok" | "disabled" | "configuration" | "binary_missing" | "port_conflict" | "authentication_failed" | "startup_timeout" | "startup_crashed" | "remote_unavailable"
    message: str
    base_url: str = ""
    pid: int | None = None
    owned: bool = False
    binary_path: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_safe_dict(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "status": self.status,
            "category": self.category,
            "message": self.message,
            "pid": self.pid,
            "owned": self.owned,
        }


def resolve_rust_binary(explicit_path: str | Path | None = None) -> Path | None:
    """Locate the compiled atlas-inference-engine executable."""
    candidates: list[Path] = []
    raw_override = str(explicit_path or os.getenv("ATLAS_INFERENCE_BINARY", "")).strip()
    if raw_override:
        p = Path(raw_override)
        candidates.append(p if p.is_absolute() else (ROOT / p))
    else:
        for rel in (
            "rust_inference_engine/target/release/atlas-inference-engine.exe",
            "rust_inference_engine/target/release/atlas-inference-engine",
            "rust_inference_engine/target/debug/atlas-inference-engine.exe",
            "rust_inference_engine/target/debug/atlas-inference-engine",
        ):
            candidates.append(ROOT / rel)
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def _parse_endpoint(base_url: str) -> tuple[str, int, str]:
    parsed = urlsplit(base_url)
    scheme = (parsed.scheme or "http").lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported ATLAS_INFERENCE_URL scheme: {scheme}")
    host = (parsed.hostname or "").strip()
    if not host:
        raise ValueError("ATLAS_INFERENCE_URL must include a valid host")
    port = parsed.port or (443 if scheme == "https" else 80)
    if not (1 <= int(port) <= 65535):
        raise ValueError(f"ATLAS_INFERENCE_PORT out of range: {port}")
    return host, int(port), scheme


def _is_tcp_listening(host: str, port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _probe_rust_service(base_url: str, auth_token: str, timeout: float = 2.0) -> tuple[str, dict[str, Any]]:
    """Inspect a running service at `base_url`.

    Returns one of:
      ("ready", info)                - Atlas Rust engine healthy, ready, and auth token accepted.
      ("auth_failed", info)          - Atlas Rust engine running, but rejected auth_token (401/403).
      ("not_ready", info)            - Atlas Rust engine responded to /health, but /ready is not ready yet.
      ("non_atlas_service", info)    - Something else answered HTTP on that port.
      ("unreachable", info)          - Connection refused / timed out.
    """
    url = base_url.rstrip("/")
    try:
        with httpx.Client(base_url=url, timeout=httpx.Timeout(timeout, connect=min(timeout, 1.0))) as client:
            h_resp = client.get("/health")
            if h_resp.status_code != 200:
                return "non_atlas_service", {"health_status": h_resp.status_code}
            try:
                h_body = h_resp.json()
            except Exception:
                return "non_atlas_service", {"reason": "non_json_health"}
            if not isinstance(h_body, dict) or h_body.get("service") != "atlas-inference-engine":
                return "non_atlas_service", {"service": h_body.get("service") if isinstance(h_body, dict) else None}

            r_resp = client.get("/ready")
            if r_resp.status_code != 200:
                return "not_ready", {"ready_status": r_resp.status_code}
            try:
                r_body = r_resp.json()
            except Exception:
                return "not_ready", {"reason": "non_json_ready"}
            if not isinstance(r_body, dict) or not r_body.get("ready"):
                return "not_ready", {"ready_body": r_body}

            # Verify shared internal authentication token against protected /v1/metrics endpoint
            m_resp = client.get("/v1/metrics", headers={"X-Atlas-Internal-Token": auth_token})
            if m_resp.status_code in (401, 403):
                return "auth_failed", {"status_code": m_resp.status_code}
            if m_resp.status_code != 200:
                return "not_ready", {"metrics_status": m_resp.status_code}

            return "ready", {
                "service": h_body.get("service"),
                "contract_version": h_body.get("contract_version"),
            }
    except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPError, OSError) as exc:
        return "unreachable", {"error_type": type(exc).__name__}


class RustInferenceProcessManager:
    """Thread-safe lifecycle supervisor for the local `atlas-inference-engine` binary."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._owned: bool = False
        self._log_tail: deque[str] = deque(maxlen=40)
        self._reader_thread: threading.Thread | None = None
        self._last_status: RustProcessStatus | None = None
        self._binary_path: str | None = None
        self._base_url: str = ""

    @property
    def last_status(self) -> RustProcessStatus | None:
        with self._lock:
            return self._last_status

    def _drain_stream(self, stream) -> None:
        try:
            for raw_line in iter(stream.readline, ""):
                if not raw_line:
                    break
                cleaned = redact_sensitive(raw_line.rstrip())
                if cleaned:
                    self._log_tail.append(cleaned[:400])
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    def _stop_owned_unlocked(self, timeout: float = 5.0) -> None:
        proc = self._process
        owned = self._owned
        self._process = None
        self._owned = False
        if not owned or proc is None:
            return
        if proc.poll() is not None:
            return
        LOG.info("rust_inference_shutdown_started pid=%s", proc.pid)
        try:
            proc.terminate()
            proc.wait(timeout=max(0.5, float(timeout)))
            LOG.info("rust_inference_shutdown_completed pid=%s exit_code=%s", proc.pid, proc.returncode)
        except subprocess.TimeoutExpired:
            LOG.warning("rust_inference_shutdown_kill pid=%s", proc.pid)
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        except Exception as exc:
            LOG.warning("rust_inference_shutdown_error pid=%s error_type=%s", proc.pid, type(exc).__name__)

    def ensure_running(
        self,
        *,
        base_url: str | None = None,
        auth_token: str | None = None,
        binary_path: str | Path | None = None,
        startup_timeout_s: float | None = None,
        max_attempts: int = 2,
    ) -> RustProcessStatus:
        """Ensure the Rust inference engine is reachable, ready, and auth-verified."""
        with self._lock:
            if not is_rust_transport_enabled() and base_url is None:
                st = RustProcessStatus(
                    ready=False,
                    status="disabled",
                    category="disabled",
                    message="Rust inference transport is not enabled (Python transport active).",
                )
                self._last_status = st
                return st

            url = (base_url or _rust_base_url()).strip().rstrip("/")
            token = (auth_token if auth_token is not None else _rust_auth_token()).strip()
            timeout_s = float(
                startup_timeout_s
                if startup_timeout_s is not None
                else os.getenv("ATLAS_INFERENCE_STARTUP_TIMEOUT_SECONDS", "15")
            )
            timeout_s = max(1.0, min(timeout_s, 60.0))

            # 1. Validate URL & auth token
            try:
                host, port, _scheme = _parse_endpoint(url)
            except ValueError as exc:
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="configuration",
                    message=f"Invalid Rust inference service URL configuration: {exc}",
                    base_url=url,
                )
                self._last_status = st
                LOG.error("rust_inference_config_invalid detail=%s", redact_sensitive(str(exc)))
                return st

            if not token:
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="configuration",
                    message="ATLAS_INFERENCE_TOKEN is required when Rust inference transport is enabled.",
                    base_url=url,
                )
                self._last_status = st
                LOG.error("rust_inference_token_missing")
                return st

            # 2. Check if an Atlas Rust engine is already running on target host:port
            probe_state, probe_info = _probe_rust_service(url, token, timeout=1.5)
            if probe_state == "ready":
                # Keep ownership if this is our own live child process
                pid = self._process.pid if (self._process is not None and self._process.poll() is None) else None
                owned = bool(self._owned and pid is not None)
                st = RustProcessStatus(
                    ready=True,
                    status="already_running",
                    category="ok",
                    message="Rust inference engine is already running and ready.",
                    base_url=url,
                    pid=pid,
                    owned=owned,
                    binary_path=self._binary_path,
                    details=probe_info,
                )
                self._last_status = st
                LOG.info("rust_inference_ready status=already_running port=%d owned=%s", port, owned)
                return st

            if probe_state == "auth_failed":
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="authentication_failed",
                    message="Running Rust inference service rejected the configured ATLAS_INFERENCE_TOKEN.",
                    base_url=url,
                    details=probe_info,
                )
                self._last_status = st
                LOG.error("rust_inference_auth_mismatch port=%d", port)
                return st

            if probe_state == "non_atlas_service":
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="port_conflict",
                    message=f"Port {port} is already occupied by a non-Atlas service.",
                    base_url=url,
                    details=probe_info,
                )
                self._last_status = st
                LOG.error("rust_inference_port_conflict host=%s port=%d", host, port)
                return st

            # 3. Never spawn a local process for a remote non-loopback endpoint
            if host.lower() not in _LOOPBACK_HOSTS:
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="remote_unavailable",
                    message="Configured remote Rust inference service is unreachable.",
                    base_url=url,
                    details=probe_info,
                )
                self._last_status = st
                LOG.error("rust_inference_remote_unreachable host=%s port=%d", host, port)
                return st

            # 4. Detect non-HTTP TCP port conflict before spawning
            if probe_state == "unreachable" and _is_tcp_listening(host, port):
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="port_conflict",
                    message=f"TCP port {port} on {host} is already in use by another process.",
                    base_url=url,
                )
                self._last_status = st
                LOG.error("rust_inference_tcp_port_conflict host=%s port=%d", host, port)
                return st

            # 5. Clean up any stale exited child reference before spawning
            if self._process is not None and self._process.poll() is not None:
                self._process = None
                self._owned = False

            # 6. Resolve binary executable
            binary = resolve_rust_binary(binary_path)
            if binary is None:
                st = RustProcessStatus(
                    ready=False,
                    status="failed",
                    category="binary_missing",
                    message="Rust inference engine executable was not found. Build rust_inference_engine or set ATLAS_INFERENCE_BINARY.",
                    base_url=url,
                )
                self._last_status = st
                LOG.error("rust_inference_binary_missing")
                return st

            # 7. Spawn with bounded retries and readiness verification
            attempts = max(1, min(int(max_attempts), 3))
            last_failure: RustProcessStatus | None = None
            for attempt in range(1, attempts + 1):
                self._log_tail.clear()
                child_env = os.environ.copy()
                child_env["ATLAS_INFERENCE_HOST"] = host
                child_env["ATLAS_INFERENCE_PORT"] = str(port)
                child_env["ATLAS_INFERENCE_TOKEN"] = token

                popen_kwargs: dict[str, Any] = {
                    "cwd": str(ROOT / "rust_inference_engine") if (ROOT / "rust_inference_engine").is_dir() else str(ROOT),
                    "env": child_env,
                    "stdout": subprocess.PIPE,
                    "stderr": subprocess.STDOUT,
                    "text": True,
                    "encoding": "utf-8",
                    "errors": "replace",
                    "bufsize": 1,
                }
                if os.name == "nt":
                    # Avoid spawning a disruptive extra console window while keeping process manageable.
                    popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

                try:
                    proc = subprocess.Popen([str(binary)], **popen_kwargs)
                except OSError as exc:
                    last_failure = RustProcessStatus(
                        ready=False,
                        status="failed",
                        category="startup_crashed",
                        message=f"Failed to launch Rust inference engine ({type(exc).__name__}).",
                        base_url=url,
                        binary_path=str(binary),
                    )
                    LOG.error("rust_inference_spawn_failed attempt=%d error_type=%s", attempt, type(exc).__name__)
                    continue

                self._process = proc
                self._owned = True
                self._binary_path = str(binary)
                self._base_url = url
                if proc.stdout is not None:
                    self._reader_thread = threading.Thread(
                        target=self._drain_stream, args=(proc.stdout,), daemon=True, name="atlas-rust-logs"
                    )
                    self._reader_thread.start()

                LOG.info("rust_inference_spawned attempt=%d pid=%s host=%s port=%d", attempt, proc.pid, host, port)

                deadline = time.monotonic() + timeout_s
                ready_ok = False
                crashed_code: int | None = None
                auth_rejected = False
                while time.monotonic() < deadline:
                    rc = proc.poll()
                    if rc is not None:
                        crashed_code = rc
                        break
                    state, info = _probe_rust_service(url, token, timeout=1.0)
                    if state == "ready":
                        ready_ok = True
                        probe_info = info
                        break
                    if state == "auth_failed":
                        auth_rejected = True
                        break
                    time.sleep(0.15)

                if ready_ok:
                    st = RustProcessStatus(
                        ready=True,
                        status="started",
                        category="ok",
                        message="Rust inference engine started and passed readiness verification.",
                        base_url=url,
                        pid=proc.pid,
                        owned=True,
                        binary_path=str(binary),
                        details=probe_info,
                    )
                    self._last_status = st
                    LOG.info("rust_inference_ready status=started pid=%s port=%d", proc.pid, port)
                    return st

                # Give log reader a brief moment to flush final redacted lines
                if self._reader_thread is not None:
                    self._reader_thread.join(timeout=0.25)
                tail = list(self._log_tail)[-10:]
                self._stop_owned_unlocked(timeout=2.0)

                if auth_rejected:
                    st = RustProcessStatus(
                        ready=False,
                        status="failed",
                        category="authentication_failed",
                        message="Started Rust inference engine rejected the configured internal authentication token.",
                        base_url=url,
                        binary_path=str(binary),
                        details={"log_tail": tail},
                    )
                    self._last_status = st
                    LOG.error("rust_inference_auth_failed_after_spawn tail=%s", " | ".join(tail[-3:]))
                    return st

                if crashed_code is not None:
                    cat = "port_conflict" if any("bind" in ln.lower() or "address" in ln.lower() or "10048" in ln for ln in tail) else "startup_crashed"
                    last_failure = RustProcessStatus(
                        ready=False,
                        status="failed",
                        category=cat,
                        message=(
                            f"Port {port} could not be bound by Rust inference engine."
                            if cat == "port_conflict"
                            else f"Rust inference engine exited prematurely during startup (exit code {crashed_code})."
                        ),
                        base_url=url,
                        binary_path=str(binary),
                        details={"exit_code": crashed_code, "log_tail": tail},
                    )
                    LOG.error(
                        "rust_inference_exited_early attempt=%d exit_code=%s category=%s tail=%s",
                        attempt, crashed_code, cat, " | ".join(tail[-3:]),
                    )
                    if cat == "port_conflict":
                        break
                else:
                    last_failure = RustProcessStatus(
                        ready=False,
                        status="failed",
                        category="startup_timeout",
                        message=f"Rust inference engine did not become ready within {timeout_s:.1f}s.",
                        base_url=url,
                        binary_path=str(binary),
                        details={"log_tail": tail},
                    )
                    LOG.error(
                        "rust_inference_startup_timeout attempt=%d timeout_s=%.1f tail=%s",
                        attempt, timeout_s, " | ".join(tail[-3:]),
                    )

            assert last_failure is not None
            self._last_status = last_failure
            return last_failure

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._stop_owned_unlocked(timeout=timeout)


_MANAGER = RustInferenceProcessManager()
atexit.register(_MANAGER.shutdown)


def get_rust_process_manager() -> RustInferenceProcessManager:
    return _MANAGER


def ensure_rust_inference_running(**kwargs) -> RustProcessStatus:
    return _MANAGER.ensure_running(**kwargs)


def shutdown_rust_inference(timeout: float = 5.0) -> None:
    _MANAGER.shutdown(timeout=timeout)


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    st = ensure_rust_inference_running()
    print(f"[atlas-rust-inference] status={st.status} ready={st.ready} category={st.category} message={st.message}")
    sys.exit(0 if st.ready or st.status == "disabled" else 1)
