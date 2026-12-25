"""FastAPI for the React UI and user-scoped SQL-provider selection."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import (
    Cookie,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from memory.chat_history import ChatHistory
from memory.dashboard_store import DashboardAccessError, DashboardNotFoundError, DashboardStore
from pydantic import BaseModel, Field, field_validator

from agent.cancellation import cancellation_scope, CancelledGeneration, check_cancelled
from agent.orchestrator import DataAgent
from agent.runtime.execution_budget import (
    active_budget,
    budgeted_lock,
    BudgetExceeded,
    ExecutionBudget,
)
from agent.runtime.result_store import ResultStore, ResultUnavailable
from agent.schemas import ChatResponse
from auth.user_store import AuthError, UserStore
from config import (
    ACTIVE_SPREADSHEET_EXTENSIONS,
    ANSWER_MODE,
    DB_PATH,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    LLM_PROVIDER,
    AMD_API_KEY,
    AMD_MODEL,
    QWEN_MODEL,
    RESULT_PAGE_SIZE,
    SMTP_TIMEOUT_SECONDS,
    SQL_PROVIDER_MODELS,
    SUPPORTED_SQL_PROVIDERS,
)
from connectors.connection_diagnostics import diagnose_connection_failure
from connectors.database_store import DatabaseStore
from connectors.excel_connector import ExcelConnector
from connectors.sqlalchemy_connector import database_type_options
from db.engine import (
    check_database_connectivity,
    db_rls_context,
    dispose_all_engines,
)
from security.security_config import load_security_config
from email_service.account_store import EmailAccountStore
from email_service.dashboard_pdf import _format_active_filters, build_dashboard_pdf
from email_service.drafter import generate_draft
from email_service.mailer import (
    build_dashboard_email_message,
    build_message,
    parse_recipients,
    send_message,
)
from knowledge.processor import (
    DocumentValidationError,
    MAX_DOCUMENT_BYTES,
    process_document_upload,
    supported_formats,
)
from knowledge.store import KnowledgeStore, KnowledgeStoreError
from metadata.schema_inspector import compact_schema, inspect_sql_database_cached
from web_api.error_handling import (
    DEFAULT_USER_ERROR,
    SAFE_MESSAGES,
    classify_exception,
    install_exception_handlers,
    log_server_error,
    new_correlation_id,
    sanitize_user_message,
)
from web_api.formatters import format_answer, public_dashboard, public_result, public_schema
from web_api.currency import converted_rows, presentation_context
from security.enterprise_auth import (
    AdminAuthorizationError,
    DatabaseAuthorizationError,
    EnterpriseAuthService,
)
from metadata.schema_catalog import EnterpriseSchemaService

BASE = Path(__file__).resolve().parents[1]
# Preserve the same on-disk account, chat and connection schema as the old app.
USERS = UserStore(DB_PATH)
CHATS = ChatHistory(DB_PATH)
DBS = DatabaseStore(DB_PATH)
EMAILS = EmailAccountStore(DB_PATH)
DASHBOARDS = DashboardStore(DB_PATH)
from agent.dashboard.intelligence import DashboardIntelligenceService
DASHBOARD_INTELLIGENCE = DashboardIntelligenceService(DASHBOARDS)
KNOWLEDGE = KnowledgeStore(DB_PATH)
ENTERPRISE_AUTH = EnterpriseAuthService(DB_PATH)
try:
    ENTERPRISE_AUTH.ensure_default_organization(backfill_orphans=True)
except Exception as _boot_exc:
    logging.getLogger("atlas.pipeline").warning("default_org_bootstrap_skipped error=%s", type(_boot_exc).__name__)
try:
    ENTERPRISE_AUTH.sync_bootstrap_admin_emails()
except Exception as _adm_boot_exc:
    logging.getLogger("atlas.pipeline").warning("admin_email_bootstrap_sync_skipped error=%s", type(_adm_boot_exc).__name__)
SCHEMA_CATALOG = EnterpriseSchemaService(db_path=DB_PATH)
RESULTS = ResultStore()


def _get_signing_secret() -> str:
    env = os.getenv("WEB_SESSION_SECRET", "").strip()
    if env:
        return env
    file = Path("data/.web_session_secret")
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.exists():
        try:
            with open(file, "x", encoding="utf-8") as handle:
                handle.write(secrets.token_urlsafe(48))
            try:
                os.chmod(file, 0o600)
            except OSError:
                pass
        except FileExistsError:
            pass
    return file.read_text(encoding="utf-8").strip()


SIGNER = URLSafeTimedSerializer(_get_signing_secret(), salt="analyst-web-auth-v1")
COOKIE = "analyst_session"
SESSION_AGE_SECONDS = 60 * 60 * 24 * 7
COOKIE_SECURE = os.getenv("WEB_SECURE_COOKIES", "false").lower() in {"true", "1", "yes"}
DEV_ORIGINS = {"http://localhost:5173", "http://127.0.0.1:5173"}
_EXTRA_ORIGINS = {
    entry.strip().rstrip("/") for entry in os.getenv("WEB_ORIGINS", "").split(",") if entry.strip()
}
ALLOWED_ORIGINS = _EXTRA_ORIGINS if COOKIE_SECURE else (DEV_ORIGINS | _EXTRA_ORIGINS)

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    sec_cfg = load_security_config()
    logging.getLogger("atlas.pipeline").info(
        "security_startup_check status=ok profile=%s enforce_registry=%s allow_private_endpoints=%s require_rls=%s",
        sec_cfg.profile,
        sec_cfg.enforce_db_registry,
        sec_cfg.allow_private_db_endpoints,
        sec_cfg.require_rls_context,
    )
    try:
        db_info = check_database_connectivity()
        logging.getLogger("atlas.pipeline").info(
            "database_startup_check status=ok dialect=%s database=%s",
            db_info.get("dialect"), db_info.get("database", "local"),
        )
    except Exception as exc:
        logging.getLogger("atlas.pipeline").error(
            "database_startup_check status=failed error_type=%s", type(exc).__name__
        )
        raise RuntimeError(f"Application database connectivity check failed ({type(exc).__name__}).") from exc

    from agent.inference.rust_transport import is_rust_transport_enabled
    from agent.inference.rust_process import ensure_rust_inference_running, shutdown_rust_inference

    if is_rust_transport_enabled():
        rust_status = ensure_rust_inference_running()
        if rust_status.ready:
            logging.getLogger("atlas.pipeline").info(
                "rust_inference_startup_check status=%s pid=%s owned=%s",
                rust_status.status, rust_status.pid, rust_status.owned,
            )
        else:
            logging.getLogger("atlas.pipeline").error(
                "rust_inference_startup_check status=failed category=%s message=%s",
                rust_status.category, rust_status.message,
            )
    from web_api.currency import RATES as _FX_RATES
    _FX_RATES.start_auto_refresh()
    EVENT_BROKER.start_pg_listener()
    try:
        yield
    finally:
        EVENT_BROKER.stop_pg_listener()
        _FX_RATES.stop_auto_refresh()
        shutdown_rust_inference()
        dispose_all_engines()


class _UploadTooLargeError(Exception):
    """Raised when streamed upload bytes exceed the hard limit."""


_KNOWLEDGE_UPLOAD_PATH_RE = re.compile(
    r"^/api/databases/[^/]+/knowledge/documents(?:/[^/]+/replace)?$"
)
_KNOWLEDGE_MULTIPART_OVERHEAD_BYTES = 256 * 1024  # 256 KB headroom for multipart headers/boundaries


class _KnowledgeUploadStreamLimitMiddleware:
    """ASGI wire-level streaming cap for knowledge-document uploads & replacements.

    Counts actual received body bytes on the wire (never trusting Content-Length alone)
    so oversized requests are rejected with HTTP 413 before multipart spooling or parsing.
    Excel/CSV imports (/api/files) are unaffected.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "POST":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not _KNOWLEDGE_UPLOAD_PATH_RE.match(path):
            await self.app(scope, receive, send)
            return

        hard_wire_limit = MAX_DOCUMENT_BYTES + _KNOWLEDGE_MULTIPART_OVERHEAD_BYTES
        limit_mb = MAX_DOCUMENT_BYTES // (1024 * 1024)
        received_bytes = 0
        exceeded = False

        async def _limited_receive():
            nonlocal received_bytes, exceeded
            message = await receive()
            if message.get("type") == "http.request":
                chunk = message.get("body") or b""
                received_bytes += len(chunk)
                if received_bytes > hard_wire_limit:
                    exceeded = True
                    raise _UploadTooLargeError()
            return message

        response_started = False
        sent_413 = False

        async def _send_413():
            nonlocal response_started, sent_413
            if response_started or sent_413:
                return
            sent_413 = True
            response_started = True
            cid = new_correlation_id("req")
            body = json.dumps({
                "detail": f"Document exceeds the {limit_mb} MB upload limit.",
                "error": {
                    "code": "PAYLOAD_TOO_LARGE",
                    "category": "validation",
                    "message": f"Document exceeds the {limit_mb} MB upload limit.",
                    "correlation_id": cid,
                },
            }).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"x-correlation-id", cid.encode("ascii")),
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"cache-control", b"no-store"),
                ],
            })
            await send({"type": "http.response.body", "body": body, "more_body": False})

        async def _tracking_send(message):
            nonlocal response_started
            if exceeded:
                # Downstream multipart parser may translate our abort into a 400;
                # always replace it with a clean 413 Payload Too Large response.
                await _send_413()
                return
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, _limited_receive, _tracking_send)
        except _UploadTooLargeError:
            await _send_413()
        except Exception:
            if exceeded:
                await _send_413()
            else:
                raise
        if exceeded and not sent_413:
            await _send_413()


from starlette.middleware.gzip import GZipMiddleware


class _StreamingSafeGZipMiddleware:
    """Apply GZip compression to large JSON payloads while bypassing SSE streaming routes."""

    def __init__(self, app, minimum_size: int = 1024):
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        headers = {k.lower(): v for k, v in (scope.get("headers") or [])}
        accept = headers.get(b"accept", b"").lower()
        if path.startswith("/api/chat/ask") or b"text/event-stream" in accept:
            await self.app(scope, receive, send)
            return
        await self._gzip(scope, receive, send)


app = FastAPI(title="AI Data Analyst API", version="1.0.0", docs_url=None, redoc_url=None, lifespan=_lifespan)
install_exception_handlers(app)
app.add_middleware(_StreamingSafeGZipMiddleware, minimum_size=1024)
app.add_middleware(_KnowledgeUploadStreamLimitMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=sorted(ALLOWED_ORIGINS),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
    allow_headers=["Content-Type"],
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    correlation_id = new_correlation_id("req")
    request.state.correlation_id = correlation_id
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        origin = request.headers.get("origin")
        # Same-origin requests are allowed. Cross-origin changes are permitted only
        # from an explicitly allowed React development or deployment origin.
        if origin:
            destination = str(request.base_url).rstrip("/")
            if origin.rstrip("/") not in ALLOWED_ORIGINS | {destination}:
                return Response("Origin not allowed", status_code=403)
        else:
            # Browser cross-site form submissions usually have Origin. Reject
            # cross-site Fetch Metadata requests even if Origin was omitted.
            if request.headers.get("sec-fetch-site", "same-origin") == "cross-site":
                return Response("Cross-site request rejected", status_code=403)
    response = await call_next(request)
    response.headers.setdefault("X-Correlation-ID", correlation_id)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    else:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
    return response


_SESSION_CACHE_TTL_SECONDS = 15.0
_session_cache: dict[str, tuple[float, dict]] = {}
_session_cache_lock = threading.Lock()


class _RealtimeEventBroker:
    """Thread-safe pub/sub broker for real-time SSE presence and revocation events.

    Supports multi-worker PostgreSQL deployments via built-in LISTEN/NOTIFY on channel
    `atlas_realtime_events` (zero extra dependencies; seamless local-only mode on SQLite).
    """

    _PG_CHANNEL = "atlas_realtime_events"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._presence_subs: dict[str, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}
        self._user_subs: dict[int, set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]]] = {}
        self._origin_id = f"{os.getpid()}-{uuid4().hex[:8]}"
        self._pg_stop = threading.Event()
        self._pg_thread: threading.Thread | None = None

    def start_pg_listener(self) -> None:
        from db.engine import is_postgres, resolve_database_url

        if not is_postgres(DB_PATH):
            return
        with self._lock:
            if self._pg_thread is not None and self._pg_thread.is_alive():
                return
            self._pg_stop.clear()
            db_url = resolve_database_url(DB_PATH)
            self._pg_thread = threading.Thread(
                target=self._pg_listen_loop,
                args=(db_url,),
                name="atlas-pg-realtime-listener",
                daemon=True,
            )
            self._pg_thread.start()

    def stop_pg_listener(self) -> None:
        self._pg_stop.set()
        t = self._pg_thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _pg_notify(self, envelope: dict[str, Any]) -> None:
        from db.engine import connect as db_connect, is_postgres

        if not is_postgres(DB_PATH):
            return
        raw = json.dumps({**envelope, "_origin": self._origin_id}, default=str, separators=(",", ":"))
        if len(raw.encode("utf-8")) > 7500:
            return
        try:
            with db_connect(DB_PATH) as conn:
                conn.execute("SELECT pg_notify(?, ?)", (self._PG_CHANNEL, raw))
        except Exception:
            pass

    def _pg_listen_loop(self, db_url: str) -> None:
        import psycopg

        conn_str = db_url.replace("postgresql+psycopg://", "postgresql://", 1)
        while not self._pg_stop.is_set():
            try:
                with psycopg.connect(conn_str, autocommit=True) as conn:
                    conn.execute(f"LISTEN {self._PG_CHANNEL}")
                    for note in conn.notifies(timeout=2.0):
                        if self._pg_stop.is_set():
                            break
                        self._handle_remote_notification(note.payload)
            except Exception:
                if self._pg_stop.wait(2.0):
                    break

    def _handle_remote_notification(self, raw_payload: str) -> None:
        try:
            msg = json.loads(raw_payload)
        except Exception:
            return
        if not isinstance(msg, dict) or msg.get("_origin") == self._origin_id:
            return
        kind = msg.get("kind")
        if kind == "presence_changed":
            self._deliver_presence_local(msg.get("user_id"), msg.get("org_id"))
        elif kind == "user_event":
            uid = msg.get("user_id")
            ev_name = str(msg.get("event") or "")
            payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
            if uid is None or not ev_name:
                return
            if ev_name == "resource_revoked" and payload.get("resource_id"):
                try:
                    _disconnect_resource_for_employee(int(uid), str(payload["resource_id"]), cancel_jobs=True)
                    _invalidate_employee_permission_caches(int(uid))
                except Exception:
                    pass
            elif ev_name == "permissions_updated":
                try:
                    _invalidate_employee_permission_caches(int(uid))
                except Exception:
                    pass
            self._deliver_user_event_local(int(uid), ev_name, payload)

    def subscribe_presence(self, org_id: str) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        entry = (loop, q)
        with self._lock:
            self._presence_subs.setdefault(str(org_id or "org_default"), set()).add(entry)
        return entry

    def unsubscribe_presence(self, org_id: str, entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue]) -> None:
        with self._lock:
            subs = self._presence_subs.get(str(org_id or "org_default"))
            if subs:
                subs.discard(entry)
                if not subs:
                    self._presence_subs.pop(str(org_id or "org_default"), None)

    def _deliver_presence_local(self, user_id: int | None = None, org_id: str | None = None) -> None:
        payload = {"user_id": int(user_id) if user_id is not None else None}
        with self._lock:
            targets = (
                list(self._presence_subs.get(str(org_id), ()))
                if org_id
                else [sub for subs in self._presence_subs.values() for sub in subs]
            )
        for loop, q in targets:
            if not loop.is_closed():
                def _enqueue(queue=q, data=payload):
                    try:
                        queue.put_nowait(("presence_changed", data))
                    except asyncio.QueueFull:
                        pass
                try:
                    loop.call_soon_threadsafe(_enqueue)
                except RuntimeError:
                    pass

    def notify_presence_change(self, user_id: int | None = None, org_id: str | None = None) -> None:
        self._deliver_presence_local(user_id=user_id, org_id=org_id)
        self._pg_notify({"kind": "presence_changed", "user_id": user_id, "org_id": org_id})

    def subscribe_user(self, user_id: int) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        entry = (loop, q)
        with self._lock:
            self._user_subs.setdefault(int(user_id), set()).add(entry)
        return entry

    def unsubscribe_user(self, user_id: int, entry: tuple[asyncio.AbstractEventLoop, asyncio.Queue]) -> None:
        with self._lock:
            subs = self._user_subs.get(int(user_id))
            if subs:
                subs.discard(entry)
                if not subs:
                    self._user_subs.pop(int(user_id), None)

    def _deliver_user_event_local(self, user_id: int, event_name: str, payload: dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._user_subs.get(int(user_id), ()))
        for loop, q in targets:
            if not loop.is_closed():
                def _enqueue(queue=q, ev=event_name, data=payload):
                    try:
                        queue.put_nowait((ev, data))
                    except asyncio.QueueFull:
                        pass
                try:
                    loop.call_soon_threadsafe(_enqueue)
                except RuntimeError:
                    pass

    def publish_user_event(self, user_id: int, event_name: str, payload: dict[str, Any]) -> None:
        self._deliver_user_event_local(user_id, event_name, payload)
        self._pg_notify({
            "kind": "user_event",
            "user_id": int(user_id),
            "event": event_name,
            "payload": payload,
        })


EVENT_BROKER = _RealtimeEventBroker()


def _invalidate_session_cache(token: str | None = None) -> None:
    with _session_cache_lock:
        if token is None:
            _session_cache.clear()
        else:
            _session_cache.pop(token, None)


async def _current_user(session: str | None = Cookie(None, alias=COOKIE)):
    if not session:
        raise HTTPException(401, "Please sign in.")
    try:
        data = SIGNER.loads(session, max_age=SESSION_AGE_SECONDS)
        identifier = int(data["user_id"])
    except (BadSignature, SignatureExpired, KeyError, TypeError, ValueError):
        raise HTTPException(401, "Your session expired. Please sign in again.")
    now = time.monotonic()
    user_dict = None
    with _session_cache_lock:
        cached = _session_cache.get(session)
        if cached is not None and cached[0] > now:
            user_dict = dict(cached[1])
    if user_dict is None:
        if USERS.is_session_revoked(session):
            _invalidate_session_cache(session)
            raise HTTPException(401, "Your session has been signed out. Please sign in again.")
        user_dict = USERS.validate_session(session, fallback_user_id=identifier)
        if not user_dict:
            _invalidate_session_cache(session)
            raise HTTPException(401, "Please sign in again.")
        with _session_cache_lock:
            if len(_session_cache) > 1000:
                expired = [k for k, (exp, _) in _session_cache.items() if exp <= now]
                for k in expired:
                    _session_cache.pop(k, None)
            _session_cache[session] = (now + _SESSION_CACHE_TTL_SECONDS, user_dict)
    from config import is_bootstrap_admin_email as _is_bootstrap_admin_email

    is_platform_admin = bool(user_dict.get("is_platform_admin"))
    is_org_admin = bool(user_dict.get("is_org_admin")) or _is_bootstrap_admin_email(user_dict.get("email"))
    is_admin = bool(is_platform_admin or is_org_admin)
    session_token_hash = hashlib.sha256(session.encode("utf-8")).hexdigest()
    with db_rls_context(
        org_id=user_dict.get("org_id"),
        user_id=user_dict["id"],
        is_admin=is_admin,
        session_token_hash=session_token_hash,
    ):
        yield {
            "id": user_dict["id"],
            "name": user_dict["name"],
            "email": user_dict["email"],
            "role": user_dict["role"],
            "is_platform_admin": is_platform_admin,
            "is_org_admin": is_org_admin,
            "is_admin": is_admin,
        }


def _set_session(response: Response, user: dict):
    sid = str(uuid4())
    token = SIGNER.dumps({"user_id": user["id"], "sid": sid})
    try:
        expires = (datetime.now(timezone.utc) + timedelta(seconds=SESSION_AGE_SECONDS)).isoformat()
        USERS.record_session(sid, user["id"], token, expires)
    except Exception as exc:
        logging.getLogger("atlas.pipeline").warning("session_record_failed error_type=%s", type(exc).__name__)
    response.set_cookie(
        COOKIE, token, max_age=SESSION_AGE_SECONDS, httponly=True,
        secure=COOKIE_SECURE, samesite="lax", path="/",
    )


class Credentials(BaseModel):
    email: str
    password: str


class SignUp(Credentials):
    name: str


class DatabaseInput(BaseModel):
    label: str
    host: str
    port: int = Field(default=0, ge=0, le=65535)
    username: str
    password: str
    database: str
    dialect: Literal["mssql", "mysql"] = "mssql"
    schema_name: str = Field(default="", max_length=128)


class DatabaseUpdateInput(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    host: str = Field(default="", max_length=255)
    port: int = Field(default=0, ge=0, le=65535)
    username: str = Field(default="", max_length=128)
    password: str | None = None
    database: str = Field(min_length=1, max_length=255)
    dialect: Literal["mssql", "mysql"] = "mssql"
    schema_name: str = Field(default="", max_length=128)
    auth_mode: Literal["sql", "windows"] | None = None
    save_disconnected: bool = False


class DatabaseTestInput(BaseModel):
    label: str = Field(default="Connection Test", max_length=120)
    host: str = Field(default="", max_length=255)
    port: int = Field(default=0, ge=0, le=65535)
    username: str = Field(default="", max_length=128)
    password: str | None = None
    database: str = Field(min_length=1, max_length=255)
    dialect: Literal["mssql", "mysql"] = "mssql"
    schema_name: str = Field(default="", max_length=128)
    auth_mode: Literal["sql", "windows"] | None = None


class ChatInput(BaseModel):
    question: str = Field(min_length=1, max_length=6000)
    chat_id: int | None = None
    request_id: UUID | None = None
    resume_id: str | None = Field(default=None, max_length=64)
    source_id: str | None = Field(default=None, max_length=256)
    analysis_mode: str = Field(default="exploratory", pattern="^exploratory$")

    @field_validator("analysis_mode", mode="before")
    @classmethod
    def legacy_policy(cls, value):
        return "exploratory" if value == "strict" else value


class StopInput(BaseModel):
    request_id: UUID


class ChatRename(BaseModel):
    title: str = Field(min_length=1, max_length=100)


class ModelSelection(BaseModel):
    provider: str
    model: str


class EmailInput(BaseModel):
    email: str
    password: str
    smtp_host: str = ""
    smtp_port: int | None = None


class EmailSendInput(BaseModel):
    chat_id: int
    message_id: int
    sender_id: int
    recipients: str
    subject: str
    body: str
    attach_excel: bool = True


class DashboardPatchInput(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=180)
    description: str | None = Field(default=None, max_length=1000)
    filters: list[dict[str, Any]] | None = None
    layout: list[dict[str, Any]] | None = None
    widgets: list[dict[str, Any]] | None = None
    display_currency: str | None = Field(default=None, max_length=16)
    rate_date: str | None = Field(default=None, max_length=16)
    change_summary: str = Field(default="Updated dashboard configuration", max_length=300)


class DashboardRefreshInput(BaseModel):
    widget_id: str | None = None
    filters: list[dict[str, Any]] | None = None
    changed_filter_ids: list[str] | None = None
    bypass_cache: bool = False
    request_version: int | None = None


class DashboardWidgetAddInput(BaseModel):
    question: str = Field(min_length=2, max_length=1000)
    widget_type: Literal["kpi", "chart", "table"] | None = None
    preferred_chart_type: str | None = None


class DashboardDrilldownInput(BaseModel):
    dimension_column: str = Field(min_length=1, max_length=128)
    dimension_value: Any


class DashboardPermissionInput(BaseModel):
    target_user_id: int
    role: Literal["viewer", "editor"] = "viewer"


class DashboardEmailInput(BaseModel):
    sender_id: int
    recipients: str = Field(min_length=1, max_length=2000)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=5000)
    converted: bool = False
    currency: str | None = Field(default=None, max_length=16)
    filters: list[dict[str, Any]] | None = None


class SchemaLayoutInput(BaseModel):
    scope_key: str = Field(default="all", min_length=1, max_length=180)
    layout_version: int = Field(default=1, ge=1, le=100)
    positions: dict[str, dict[str, float]] = Field(default_factory=dict)
    viewport: dict[str, float] | None = None
    left_open: bool = True
    right_open: bool = True
    view_mode: Literal["relationships", "focus", "overview"] = "relationships"
    hidden_ids: list[str] = Field(default_factory=list, max_length=2000)
    collapsed_ids: list[str] = Field(default_factory=list, max_length=2000)


@dataclass
class Workspace:
    authorization_context: str = "local"
    sql_provider: str = LLM_PROVIDER
    sql_model: str = AMD_MODEL
    connectors: dict[str, Any] = field(default_factory=dict)
    sheets: dict[str, Any] = field(default_factory=dict)
    agent: DataAgent | None = None
    # RUN lock: serializes long agent work (chat answers, schema refresh). Page
    # endpoints (overview, data sources, files) must NOT wait on it, otherwise
    # switching tabs during a long query would freeze those pages.
    lock: threading.RLock = field(default_factory=threading.RLock)
    # STATE lock: guards connectors/sheets/agent pointer and cached schema snapshot. Held only briefly.
    state_lock: threading.RLock = field(default_factory=threading.RLock)
    # Dedicated SCHEMA lock: decouples schema discovery/refresh from running chat queries (ws.lock)
    # and prevents overlapping schema refreshes.
    schema_lock: threading.RLock = field(default_factory=threading.RLock)
    # Per-chat locks: allow the same user to execute multiple independent chats in parallel
    # while preserving message ordering within a single chat.
    chat_locks: dict[int, threading.RLock] = field(default_factory=dict)
    cached_schema: dict | None = None
    schema_dirty: bool = True
    # Strict per-datasource schema caches: invalidating or refreshing one datasource
    # never clears or contaminates unrelated connected datasources.
    cached_schemas: dict[str, dict] = field(default_factory=dict)
    dirty_sources: set[str] = field(default_factory=set)
    source_agent_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Content hashes and lazy sheet metadata for Excel/CSV files whose schema snapshot
    # was reused without eagerly parsing DataFrames on upload.
    file_hashes: dict[str, str] = field(default_factory=dict)
    lazy_file_sheets: dict[str, list[str]] = field(default_factory=dict)
    # Separate lock: stopping and status checks must never wait for the running SQL/model worker.
    active_lock: threading.Lock = field(default_factory=threading.Lock)
    active_requests: dict[str, threading.Event] = field(default_factory=dict)
    active_jobs: dict[str, dict[str, Any]] = field(default_factory=dict)

    schema_progress: dict = field(default_factory=lambda: {
        "status": "idle",
        "component": "",
        "detail": "Waiting to inspect schema",
    })
    last_used_at: float = field(default_factory=time.time)

    def chat_lock(self, chat_id: int) -> threading.RLock:
        with self.state_lock:
            lk = self.chat_locks.get(chat_id)
            if lk is None:
                lk = threading.RLock()
                self.chat_locks[chat_id] = lk
            return lk


def _sheet_file_name(sheet_key: str, frame: Any = None) -> str:
    attrs = getattr(frame, "attrs", None)
    if isinstance(attrs, dict) and isinstance(attrs.get("source_path"), str) and attrs["source_path"].strip():
        return Path(attrs["source_path"]).name
    if "::" in str(sheet_key):
        return str(sheet_key).split("::", 1)[0]
    return str(sheet_key)


def _file_source_id(filename: str) -> str:
    return f"file:{filename}"


def _file_source_kind(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        return "csv"
    if ext in {".xlsx", ".xls"}:
        return "excel"
    return "file"


def _file_display_label(filename: str) -> str:
    stem = Path(filename).stem
    ext = Path(filename).suffix
    cleaned = re.sub(r"_[0-9a-f]{8}$", "", stem, flags=re.IGNORECASE)
    return f"{cleaned or stem}{ext}"


def _workspace_sources_unlocked(ws: Workspace) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for conn_key, c in ws.connectors.items():
        cid = str(getattr(c, "connection_id", None) or conn_key)
        sources.append({
            "id": cid,
            "label": str(getattr(c, "label", None) or getattr(c, "database_name", None) or cid),
            "kind": str(getattr(c, "dialect", "sql") or "sql"),
            "category": "sql",
        })
    grouped_files: dict[str, list[str]] = {}
    for sheet_key, frame in ws.sheets.items():
        fname = _sheet_file_name(sheet_key, frame)
        grouped_files.setdefault(fname, []).append(sheet_key)
    for fname, sheet_names in ws.lazy_file_sheets.items():
        if fname not in grouped_files:
            grouped_files[fname] = [f"{fname}::{s}" for s in sheet_names]
    for fname, sheet_keys in grouped_files.items():
        sources.append({
            "id": _file_source_id(fname),
            "label": _file_display_label(fname),
            "filename": fname,
            "kind": _file_source_kind(fname),
            "category": "file",
            "sheets": sheet_keys,
        })
    return sources


def _resolve_source_scope_unlocked(
    ws: Workspace, requested_source_id: str | None
) -> tuple[str, str, str, str, dict[str, Any], dict[str, Any]]:
    """Resolve a single strictly isolated datasource scope from workspace state.

    Returns (canonical_id, label, kind, category, scoped_connectors, scoped_sheets).
    Never merges multiple datasources. Raises KeyError if requested_source_id is not connected.
    """
    req = str(requested_source_id or "").strip()
    if not req or req == "all":
        raise KeyError("No specific data source selected.")

    # 1. Exact SQL connection_id match
    if req in ws.connectors:
        conn = ws.connectors[req]
        cid = str(getattr(conn, "connection_id", None) or req)
        return (
            cid,
            str(getattr(conn, "label", None) or getattr(conn, "database_name", None) or cid),
            str(getattr(conn, "dialect", "sql") or "sql"),
            "sql",
            {req: conn},
            {},
        )

    # 2. Canonical file:<filename> workbook/CSV match
    if req.startswith("file:"):
        target_name = req[len("file:"):]
        matched_sheets = {
            k: df for k, df in ws.sheets.items()
            if _sheet_file_name(k, df) == target_name or k == target_name
        }
        if matched_sheets:
            fname = _sheet_file_name(next(iter(matched_sheets)), next(iter(matched_sheets.values())))
            return (
                _file_source_id(fname),
                _file_display_label(fname),
                _file_source_kind(fname),
                "file",
                {},
                matched_sheets,
            )
        if target_name in ws.lazy_file_sheets:
            return (
                _file_source_id(target_name),
                _file_display_label(target_name),
                _file_source_kind(target_name),
                "file",
                {},
                {},
            )

    # 3. Direct sheet key match (backward compatibility with sheet-level IDs)
    if req in ws.sheets:
        frame = ws.sheets[req]
        fname = _sheet_file_name(req, frame)
        # Keep only sheets belonging to this workbook (or just this sheet if single-sheet key)
        matched_sheets = {
            k: df for k, df in ws.sheets.items()
            if _sheet_file_name(k, df) == fname
        }
        return (
            _file_source_id(fname),
            _file_display_label(fname),
            _file_source_kind(fname),
            "file",
            {},
            matched_sheets or {req: frame},
        )

    raise KeyError("The selected data source is no longer connected.")


def _canonicalize_source_id_unlocked(ws: Workspace, raw_source_id: str | None) -> str | None:
    if not raw_source_id or str(raw_source_id).strip() in {"", "all"}:
        return None
    try:
        canonical_id, _, _, _, _, _ = _resolve_source_scope_unlocked(ws, str(raw_source_id))
        return canonical_id
    except KeyError:
        return None


def _extract_message_source_id(msg: dict[str, Any]) -> str | None:
    res = msg.get("result")
    if not isinstance(res, dict):
        return None
    sid = res.get("source_id")
    if isinstance(sid, str) and sid.strip():
        return sid.strip()
    ctx = res.get("analysis_context")
    if isinstance(ctx, dict) and isinstance(ctx.get("source_id"), str) and ctx["source_id"].strip():
        return ctx["source_id"].strip()
    prov = res.get("provenance")
    if isinstance(prov, list) and prov and isinstance(prov[0], dict) and prov[0].get("source_id"):
        return str(prov[0]["source_id"]).strip()
    return None


def _invalidate_schema_cache(ws: Workspace, *, source_id: str | None = None) -> None:
    """Mark cached schema snapshot dirty when datasources genuinely change."""
    with ws.state_lock:
        ws.cached_schema = None
        ws.schema_dirty = True
        if source_id is None:
            ws.cached_schemas.clear()
            ws.dirty_sources.clear()
            ws.source_agent_schemas.clear()
        else:
            sid = str(source_id)
            ws.cached_schemas.pop(sid, None)
            ws.source_agent_schemas.pop(sid, None)
            ws.dirty_sources.add(sid)


# Supported deployment topology: single FastAPI worker + multi-threaded SQL/SSE +
# dedicated async Rust Inference Engine (in-memory workspace & job registry).
_WORKSPACE_IDLE_TTL_SECONDS = float(os.getenv("ATLAS_WORKSPACE_IDLE_TTL_SECONDS", "1800"))
_MAX_WORKSPACES = max(4, int(os.getenv("ATLAS_MAX_WORKSPACES", "64")))
_workspaces: dict[int, Workspace] = {}
_workspaces_lock = threading.Lock()


def _workspace_is_busy(ws: Workspace) -> bool:
    with ws.active_lock:
        if ws.active_requests:
            return True
        return any(j.get("status") == "running" for j in ws.active_jobs.values())


def _dispose_workspace(ws: Workspace) -> None:
    with ws.state_lock:
        connectors = list(ws.connectors.values())
        ws.connectors.clear()
        ws.sheets.clear()
        ws.cached_schema = None
        ws.schema_dirty = True
        ws.cached_schemas.clear()
        ws.dirty_sources.clear()
        ws.source_agent_schemas.clear()
        ws.agent = None
    for conn in connectors:
        close_fn = getattr(conn, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass


def _evict_idle_workspaces_unlocked(now: float, *, exclude_user_id: int | None = None) -> list[Workspace]:
    evicted: list[Workspace] = []
    # 1. Evict workspaces idle longer than TTL (never evict active running workspaces).
    for uid in list(_workspaces.keys()):
        if uid == exclude_user_id:
            continue
        ws = _workspaces[uid]
        if (now - ws.last_used_at) >= _WORKSPACE_IDLE_TTL_SECONDS and not _workspace_is_busy(ws):
            evicted.append(_workspaces.pop(uid))
    # 2. Enforce upper bound by evicting oldest idle workspaces first.
    if len(_workspaces) > _MAX_WORKSPACES:
        idle_candidates = sorted(
            (
                (ws.last_used_at, uid)
                for uid, ws in _workspaces.items()
                if uid != exclude_user_id and not _workspace_is_busy(ws)
            ),
            key=lambda item: item[0],
        )
        for _, uid in idle_candidates:
            if len(_workspaces) <= _MAX_WORKSPACES:
                break
            evicted.append(_workspaces.pop(uid))
    return evicted


def evict_user_workspace(user_id: int) -> bool:
    """Dispose a user's in-memory workspace if idle (e.g. on logout)."""
    removed: Workspace | None = None
    with _workspaces_lock:
        ws = _workspaces.get(user_id)
        if ws is not None and not _workspace_is_busy(ws):
            removed = _workspaces.pop(user_id, None)
    if removed is not None:
        _dispose_workspace(removed)
        return True
    return False


def workspace(user_id: int) -> Workspace:
    now = time.time()
    evicted: list[Workspace] = []
    with _workspaces_lock:
        if user_id not in _workspaces:
            selection = USERS.sql_selection(user_id)
            _workspaces[user_id] = Workspace(
                authorization_context=str(user_id),
                sql_provider=selection["provider"],
                sql_model=selection["model"],
                last_used_at=now,
            )
            evicted = _evict_idle_workspaces_unlocked(now, exclude_user_id=user_id)
        ws = _workspaces[user_id]
        ws.last_used_at = now
    for old_ws in evicted:
        _dispose_workspace(old_ws)
    return ws


def _sync_workspace_provider(ws: Workspace) -> dict:
    """Always synchronize the workspace's SQL provider with the persisted DB selection."""
    try:
        user_id = int(ws.authorization_context)
    except (TypeError, ValueError):
        return {"provider": ws.sql_provider, "model": ws.sql_model}
    try:
        selection = USERS.sql_selection(user_id)
    except AuthError:
        return {"provider": ws.sql_provider, "model": ws.sql_model}
    with ws.state_lock:
        if ws.sql_provider != selection["provider"] or ws.sql_model != selection["model"]:
            ws.sql_provider = selection["provider"]
            ws.sql_model = selection["model"]
            ws.agent = None
    return selection


def agent_for(ws: Workspace) -> DataAgent:
    selection = _sync_workspace_provider(ws)
    with ws.state_lock:
        if ws.agent is None or ws.agent.llm_provider != selection["provider"] or ws.agent.sql_model != selection["model"]:
            # Snapshots: an in-flight request keeps a consistent view even if
            # the user connects or removes a source from another tab.
            ws.agent = DataAgent(
                sql_connectors=dict(ws.connectors),
                excel_sources=dict(ws.sheets),
                llm_provider=selection["provider"],
                sql_model=selection["model"],
                authorization_context=ws.authorization_context,
                knowledge_store=KNOWLEDGE,
            )
        return ws.agent


_DEFAULT_AGENT_FOR = agent_for


def isolated_agent_for_request(ws: Workspace, *, source_id: str | None = None) -> DataAgent:
    """Create a request-scoped DataAgent so concurrent chats from the same user
    never share mutable callbacks, pipeline instances, or error state.

    When ``source_id`` is provided, the agent is strictly scoped to that single
    datasource (never mixing SQL databases and spreadsheets or unrelated sources).
    Respects test monkeypatches applied to ``server.agent_for``.
    """
    if agent_for is not _DEFAULT_AGENT_FOR:
        return agent_for(ws)
    import copy as _copy
    selection = _sync_workspace_provider(ws)
    with ws.state_lock:
        auth_ctx = ws.authorization_context
        base = ws.agent
        canonical_scope_id: str | None = None
        if source_id is not None and str(source_id).strip() not in {"", "all"}:
            canonical_scope_id, _, _, _, connectors_snap, sheets_snap = _resolve_source_scope_unlocked(ws, source_id)
            scoped_cache = ws.source_agent_schemas.get(canonical_scope_id)
            if isinstance(scoped_cache, dict) and scoped_cache.get("_schema") is not None:
                schema_snap = _copy.deepcopy(scoped_cache["_schema"])
                sql_gen_snap = (
                    _copy.deepcopy(scoped_cache["_sql_generation_schema"])
                    if scoped_cache.get("_sql_generation_schema") is not None
                    else None
                )
                schema_updated_at = float(scoped_cache.get("_schema_updated_at") or 0.0)
                schema_enriched = bool(scoped_cache.get("_schema_enriched", False))
                schema_res_mode = str(scoped_cache.get("schema_resolution_mode") or "in_memory_snapshot")
            else:
                schema_snap = None
                sql_gen_snap = None
                schema_updated_at = 0.0
                schema_enriched = False
                schema_res_mode = "uninitialized"
        else:
            connectors_snap = dict(ws.connectors)
            sheets_snap = dict(ws.sheets)
            schema_snap = _copy.deepcopy(base._schema) if (base is not None and base._schema is not None) else None
            sql_gen_snap = (
                _copy.deepcopy(base._sql_generation_schema)
                if (base is not None and base._sql_generation_schema is not None)
                else None
            )
            schema_updated_at = base._schema_updated_at if base is not None else 0.0
            schema_enriched = base._schema_enriched if base is not None else False
            schema_res_mode = base.schema_resolution_mode if base is not None else "uninitialized"
        custom_reasoning = getattr(base, "reasoning_engine", None) if base is not None else None

    req_agent = DataAgent(
        sql_connectors=connectors_snap,
        excel_sources=sheets_snap,
        llm_provider=selection["provider"],
        sql_model=selection["model"],
        authorization_context=auth_ctx,
        knowledge_store=KNOWLEDGE,
    )
    if schema_snap is not None:
        req_agent._schema = schema_snap
        req_agent._sql_generation_schema = sql_gen_snap
        req_agent._schema_updated_at = schema_updated_at
        req_agent._schema_enriched = schema_enriched
        req_agent.schema_resolution_mode = schema_res_mode
    if custom_reasoning is not None:
        req_agent.reasoning_engine = custom_reasoning
    if base is not None:
        from agent.gemini_qwen_pipeline import AMDTokenLabClient, GeminiClient, QwenClient
        base_pipe = getattr(base, "pipeline", None)
        if base_pipe is not None:
            if not isinstance(getattr(base_pipe, "sql_provider", None), (AMDTokenLabClient, GeminiClient)):
                req_agent.pipeline.sql_provider = base_pipe.sql_provider
                req_agent.pipeline.generator.provider = base_pipe.sql_provider
            if not isinstance(getattr(base_pipe, "qwen", None), QwenClient):
                req_agent.pipeline.qwen = base_pipe.qwen
                req_agent.pipeline.interpreter.qwen = base_pipe.qwen
                req_agent.pipeline.schema_builder.qwen = base_pipe.qwen
    return req_agent


def _owned_chat(chat_id: int, user: dict):
    if not CHATS.chat_belongs_to(chat_id, user["id"]):
        raise HTTPException(404, "Chat not found.")


def _chat_messages(chat_id: int, user: dict) -> list[dict]:
    _owned_chat(chat_id, user)
    return CHATS.get_messages(chat_id, user["id"])


def _user_chat_list(user_id: int):
    return [dict(record) for record in CHATS.get_chats(user_id)]


@app.get("/api/health")
def health():
    try:
        db_status = check_database_connectivity()
    except Exception:
        db_status = {"ok": False, "dialect": "unknown"}
    return {"status": "ok" if db_status.get("ok") else "degraded", "database": db_status, "models": {
        "sql": {"provider": LLM_PROVIDER, "model": SQL_PROVIDER_MODELS.get(LLM_PROVIDER, "")},
        "schema": QWEN_MODEL,
    }, "providers": {"amd": bool(AMD_API_KEY and AMD_MODEL),
                     "gemini": bool((GEMINI_API_KEY or os.getenv("GEMINI_API_KEY", "").strip()) and GEMINI_MODEL)}}
@app.get("/api/auth/me")
def whoami(user: dict = Depends(_current_user)):
    return {"user": user}


@app.post("/api/auth/signup")
def signup(data: SignUp, request: Request, response: Response):
    client = request.client.host if request.client else "unknown"
    _enforce_rate_limit("auth_signup", client, limit=10, window_seconds=300)
    try:
        user, is_first = USERS.create_user(data.name, data.email, data.password)
        if is_first:
            CHATS.claim_orphan_chats(user["id"])
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    _set_session(response, user)
    EVENT_BROKER.notify_presence_change(user_id=user["id"], org_id=user.get("org_id"))
    return {"user": user}


@app.post("/api/auth/login")
def login(data: Credentials, request: Request, response: Response):
    client = request.client.host if request.client else "unknown"
    email_key = (data.email or "").strip().lower()
    acct_key = f"{client}:{email_key}"
    if _rate_limit_exceeded("auth_login_ip", client, limit=15, window_seconds=120) or _rate_limit_exceeded(
        "auth_login_acct", acct_key, limit=10, window_seconds=120
    ):
        raise HTTPException(429, "Too many attempts. Please try again later.")
    try:
        user = USERS.authenticate(data.email, data.password)
    except AuthError as exc:
        _record_rate_hit("auth_login_ip", client, window_seconds=120)
        _record_rate_hit("auth_login_acct", acct_key, window_seconds=120)
        raise HTTPException(401, str(exc))
    _clear_rate_bucket("auth_login_acct", acct_key)
    _set_session(response, user)
    EVENT_BROKER.notify_presence_change(user_id=user["id"], org_id=user.get("org_id"))
    return {"user": user}


@app.post("/api/auth/logout")
def logout(response: Response, session: str | None = Cookie(None, alias=COOKIE)):
    uid = None
    if session:
        _invalidate_session_cache(session)
        try:
            uid = int(SIGNER.loads(session, max_age=SESSION_AGE_SECONDS)["user_id"])
        except Exception:
            uid = None
        try:
            USERS.revoke_session_by_token(session, user_id=uid)
        except Exception:
            pass
        if uid is not None:
            evict_user_workspace(uid)
    response.delete_cookie(COOKIE, path="/")
    if uid is not None:
        EVENT_BROKER.notify_presence_change(user_id=uid)
    return {"ok": True}


@app.get("/api/events/stream")
async def user_events_stream(request: Request, user: dict = Depends(_current_user)):
    """Authenticated per-user SSE stream for instant revocation and permission updates."""
    uid = int(user["id"])

    async def event_gen():
        sub = EVENT_BROKER.subscribe_user(uid)
        _, queue = sub
        try:
            yield f"event: connected\ndata: {json.dumps({'user_id': uid})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev_name, payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: {ev_name}\ndata: {json.dumps(payload, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield "event: heartbeat\ndata: {}\n\n"
        finally:
            EVENT_BROKER.unsubscribe_user(uid, sub)

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/overview")
def overview(user: dict = Depends(_current_user)):
    ws = workspace(user["id"])
    selection = _sync_workspace_provider(ws)
    with ws.state_lock:
        _restore_sheets(ws, user["id"])
        connections = list(ws.connectors.values())
        sheets = list(ws.sheets)
        sources_list = _workspace_sources_unlocked(ws)
        agent = ws.agent
    try:
        stats = dict(agent.schema_understanding_status) if agent else {}
    except RuntimeError:  # status dict is being updated by a running worker
        stats = {}
    # Count tables without fetching contents; errors do not break the dashboard.
    table_count = 0
    for connector in connections:
        try:
            table_count += len(connector.get_tables())
        except Exception:
            pass
    return {
        "connected_databases": len(connections), "table_count": table_count,
        "loaded_sheets": len(sheets), "saved_chats": len(_user_chat_list(user["id"])),
        "provider": selection["provider"], "model": selection["model"],
        "models": {"sql": selection, "schema": QWEN_MODEL},
        "available_models": {k: SQL_PROVIDER_MODELS.get(k, "") for k in SUPPORTED_SQL_PROVIDERS},
        "provider_status": {
            "amd": bool((AMD_API_KEY or os.getenv("AMD_API_KEY", "").strip()) and SQL_PROVIDER_MODELS.get("amd")),
            "gemini": bool((GEMINI_API_KEY or os.getenv("GEMINI_API_KEY", "").strip()) and SQL_PROVIDER_MODELS.get("gemini")),
        },
        "schema_status": stats,
        "sources": sources_list,
    }


@app.get("/api/model")
def model_selection(user: dict = Depends(_current_user)):
    return USERS.sql_selection(user["id"])


@app.put("/api/model")
def update_model_selection(selection: ModelSelection, user: dict = Depends(_current_user)):
    provider = selection.provider.strip().lower()
    model = selection.model.strip()
    try:
        saved = USERS.set_sql_selection(user["id"], provider, model)
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    ws = workspace(user["id"])
    with ws.state_lock:
        ws.sql_provider, ws.sql_model = saved["provider"], saved["model"]
        ws.agent = None
    logging.getLogger("atlas.pipeline").info("ai_provider_selected provider=%s model=%s user_id=%s",
                                             saved["provider"], saved["model"], user["id"])
    return saved


@app.get("/api/model/health")
def model_health(provider: str = Query(default="", min_length=0), user: dict = Depends(_current_user)):
    from agent.inference.rust_transport import get_rust_transport, is_rust_transport_enabled

    selected = (provider.strip().lower() or USERS.sql_selection(user["id"])["provider"])
    transport = "rust" if is_rust_transport_enabled() else "python"

    if selected == "amd":
        from agent.gemini_qwen_pipeline import AMDTokenLabClient, ModelGatewayError
        amd_configured = bool(AMD_API_KEY or os.getenv("AMD_API_KEY", "").strip())
        try:
            res = AMDTokenLabClient().check_connection()
            configured = bool(res.get("configured"))
            reachable = bool(res.get("reachable"))
            model_available = res.get("model_available")
            provider_available = bool(reachable and (model_available is not False))
            category = "ok" if provider_available else ("configuration" if not configured else "provider_unavailable")
            if provider_available:
                message = "AMD Token Lab is reachable and healthy."
            elif not configured:
                message = "AMD Token Lab is not configured."
            elif transport == "rust":
                message = "Rust inference service is reachable, but AMD Token Lab is currently unavailable."
            else:
                message = "AMD Token Lab is currently unavailable."
            payload = {
                "provider": selected,
                "transport": transport,
                "service_available": True,
                "provider_available": provider_available,
                "configured": configured,
                "reachable": reachable,
                "model_available": model_available,
                "category": category,
                "message": message,
            }
            if not provider_available:
                payload["error"] = category
            return payload
        except ModelGatewayError as exc:
            is_rust_service_err = transport == "rust" and (
                exc.provider == "runtime"
                or exc.category in {"rust_service_unavailable", "rust_service_timeout", "rust_transport_error"}
            )
            if is_rust_service_err:
                service_reachable = exc.category == "authentication_failed"
                if exc.category == "authentication_failed":
                    msg = "Rust inference service rejected internal authentication."
                elif exc.category == "configuration":
                    msg = "Rust inference service is missing required configuration."
                elif exc.category == "rust_service_timeout":
                    msg = "Rust inference service did not respond in time."
                else:
                    msg = "Rust inference service is unavailable; provider health cannot be determined."
                return {
                    "provider": selected,
                    "transport": transport,
                    "service_available": service_reachable,
                    "provider_available": None,
                    "configured": amd_configured,
                    "reachable": None,
                    "model_available": None,
                    "category": exc.category,
                    "error": exc.category,
                    "message": msg,
                }
            return {
                "provider": selected,
                "transport": transport,
                "service_available": True,
                "provider_available": False,
                "configured": exc.category != "configuration",
                "reachable": False,
                "model_available": False if exc.category == "unavailable_model" else None,
                "category": exc.category,
                "error": exc.category,
                "message": (
                    "AMD Token Lab is not configured."
                    if exc.category == "configuration"
                    else "AMD Token Lab is currently unavailable."
                ),
            }
        except Exception as exc:
            logging.getLogger("atlas.errors").error(
                "model_health_unexpected_error provider=%s transport=%s error_type=%s",
                selected, transport, type(exc).__name__,
            )
            return {
                "provider": selected,
                "transport": transport,
                "service_available": False if transport == "rust" else True,
                "provider_available": None,
                "configured": amd_configured,
                "reachable": None,
                "model_available": None,
                "category": "rust_service_unavailable" if transport == "rust" else "unexpected_error",
                "error": "rust_service_unavailable" if transport == "rust" else "unexpected_error",
                "message": "Unable to verify model health right now. Please try again.",
            }

    if selected == "gemini":
        configured = bool(SQL_PROVIDER_MODELS.get("gemini") and (GEMINI_API_KEY or os.getenv("GEMINI_API_KEY", "").strip()))
        service_available = True
        if transport == "rust":
            try:
                r = get_rust_transport().ready()
                service_available = bool(isinstance(r, dict) and r.get("ready"))
            except Exception:
                service_available = False
        if transport == "rust" and not service_available:
            return {
                "provider": selected,
                "transport": transport,
                "service_available": False,
                "provider_available": None,
                "configured": configured,
                "reachable": None,
                "model_available": None,
                "category": "rust_service_unavailable",
                "error": "rust_service_unavailable",
                "message": "Rust inference service is unavailable; provider health cannot be determined.",
            }
        return {
            "provider": selected,
            "transport": transport,
            "service_available": service_available,
            "provider_available": True if configured else False,
            "configured": configured,
            "reachable": True if configured else False,
            "model_available": True if configured else False,
            "category": "ok" if configured else "configuration",
            "message": "Google Gemini is configured and ready." if configured else "Google Gemini is not configured.",
            **({} if configured else {"error": "configuration"}),
        }
    raise HTTPException(400, "Unsupported AI provider. Choose AMD Token Lab or Google Gemini.")


@app.get("/api/database-types")
def available_database_types(user: dict = Depends(_current_user)):
    return database_type_options()


_rate_buckets: dict[tuple[str, str], list[float]] = {}
_rate_lock = threading.Lock()


def _prune_rate_buckets_unlocked(now: float, window_seconds: int) -> None:
    if len(_rate_buckets) > 2000:
        stale_keys = [bk for bk, ts in _rate_buckets.items() if not ts or now - ts[-1] >= window_seconds]
        for bk in stale_keys:
            _rate_buckets.pop(bk, None)


def _rate_limit_exceeded(bucket: str, key: str, limit: int, window_seconds: int) -> bool:
    now = time.time()
    k = (bucket, key)
    with _rate_lock:
        _prune_rate_buckets_unlocked(now, window_seconds)
        recent = [t for t in _rate_buckets.get(k, []) if now - t < window_seconds]
        _rate_buckets[k] = recent
        return len(recent) >= limit


def _record_rate_hit(bucket: str, key: str, window_seconds: int = 120) -> None:
    now = time.time()
    k = (bucket, key)
    with _rate_lock:
        _prune_rate_buckets_unlocked(now, window_seconds)
        recent = [t for t in _rate_buckets.get(k, []) if now - t < window_seconds]
        recent.append(now)
        _rate_buckets[k] = recent


def _clear_rate_bucket(bucket: str, key: str) -> None:
    with _rate_lock:
        _rate_buckets.pop((bucket, key), None)


def _enforce_rate_limit(bucket: str, key: str, limit: int, window_seconds: int) -> None:
    now = time.time()
    k = (bucket, key)
    with _rate_lock:
        _prune_rate_buckets_unlocked(now, window_seconds)
        recent = [t for t in _rate_buckets.get(k, []) if now - t < window_seconds]
        if len(recent) >= limit:
            raise HTTPException(429, "Too many requests. Please wait a moment and try again.")
        recent.append(now)
        _rate_buckets[k] = recent


def _require_owned_connection(user_id: int, connection_id: str) -> dict:
    try:
        return DBS.get_credentials(user_id, connection_id)
    except AuthError as exc:
        KNOWLEDGE.record_audit(
            user_id, "authorization_failed", "denied",
            datasource_id=connection_id, details={"reason": "connection_not_owned"},
        )
        raise HTTPException(404, str(exc)) from exc


def _resolve_live_schema(user_id: int, connection_id: str) -> tuple[dict, dict | None, Any]:
    """Verify ownership and inspect live schema for document matching & relationship checks."""
    creds = _require_owned_connection(user_id, connection_id)
    ws = workspace(user_id)
    with ws.state_lock:
        connector = ws.connectors.get(connection_id)
    ephemeral = False
    if connector is None:
        try:
            connector = DBS.build_connector(user_id, connection_id)
            ephemeral = True
        except Exception:
            return creds, None, None
    try:
        raw_schema = inspect_sql_database_cached(connector, sample_size=0)
        db_schema = compact_schema(raw_schema)
        return creds, db_schema, connector if not ephemeral else None
    except Exception:
        return creds, None, None
    finally:
        if ephemeral and connector is not None and hasattr(connector, "close"):
            try:
                connector.close()
            except Exception:
                pass


@app.get("/api/databases")
def databases(user: dict = Depends(_current_user)):
    ws = workspace(user["id"])
    with ws.state_lock:
        active = set(ws.connectors)
    entries = []
    for row in DBS.list_connections(user["id"]):
        access_revoked = False
        if row["id"] != "env":
            try:
                ENTERPRISE_AUTH.authorize_datasource_action(user["id"], row["id"], "connect_database")
            except DatabaseAuthorizationError:
                access_revoked = True
                if row["id"] in active:
                    with ws.state_lock:
                        old_conn = ws.connectors.pop(row["id"], None)
                        if old_conn is not None:
                            try:
                                from metadata.schema_inspector import invalidate_cached_sql_schema
                                invalidate_cached_sql_schema(old_conn)
                            except Exception:
                                pass
                            if hasattr(old_conn, "close"):
                                try:
                                    old_conn.close()
                                except Exception:
                                    pass
                        ws.cached_schemas.pop(row["id"], None)
                        ws.source_agent_schemas.pop(row["id"], None)
                        ws.agent = None
                    active.discard(row["id"])
        if not access_revoked:
            _reconcile_knowledge_if_stale(user["id"], row["id"])
        entries.append({
            **row,
            "connected": (not access_revoked) and (row["id"] in active),
            "access_revoked": access_revoked,
            "knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], row["id"]),
        })
    return entries


@app.post("/api/databases/test")
def database_test_new(payload: DatabaseTestInput, user: dict = Depends(_current_user)):
    _enforce_rate_limit("db_test", str(user["id"]), limit=20, window_seconds=60)
    try:
        ENTERPRISE_AUTH.authorize_connection_submission(
            user["id"],
            dialect=payload.dialect,
            host=payload.host,
            port=payload.port,
            database_name=payload.database,
            schema_name=payload.schema_name,
        )
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    connector = None
    try:
        connector = DBS.build_ephemeral_connector(
            user_id=user["id"],
            label=payload.label,
            host=payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            database=payload.database,
            dialect=payload.dialect,
            schema_name=payload.schema_name,
            auth_mode=payload.auth_mode,
        )
        connector.test_connection()
        return {"ok": True, "message": "Connection verified successfully."}
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(422, diagnose_connection_failure(exc)) from exc
    finally:
        if connector is not None and hasattr(connector, "close"):
            try:
                connector.close()
            except Exception:
                pass


@app.post("/api/databases/{connection_id}/test")
def database_test_existing(connection_id: str, payload: DatabaseTestInput, user: dict = Depends(_current_user)):
    _enforce_rate_limit("db_test", str(user["id"]), limit=20, window_seconds=60)
    _require_owned_connection(user["id"], connection_id)
    try:
        ENTERPRISE_AUTH.authorize_connection_submission(
            user["id"],
            dialect=payload.dialect,
            host=payload.host,
            port=payload.port,
            database_name=payload.database,
            schema_name=payload.schema_name,
        )
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    connector = None
    try:
        connector = DBS.build_ephemeral_connector(
            user_id=user["id"],
            label=payload.label,
            host=payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            database=payload.database,
            dialect=payload.dialect,
            schema_name=payload.schema_name,
            auth_mode=payload.auth_mode,
            existing_connection_id=connection_id,
        )
        connector.test_connection()
        return {"ok": True, "message": "Connection verified successfully."}
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(422, diagnose_connection_failure(exc)) from exc
    finally:
        if connector is not None and hasattr(connector, "close"):
            try:
                connector.close()
            except Exception:
                pass


@app.post("/api/databases")
def database_add(payload: DatabaseInput, user: dict = Depends(_current_user)):
    try:
        decision = ENTERPRISE_AUTH.authorize_connection_submission(
            user["id"],
            dialect=payload.dialect,
            host=payload.host,
            port=payload.port,
            database_name=payload.database,
            schema_name=payload.schema_name,
        )
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    row = None
    try:
        row = DBS.add_connection(
            user["id"], payload.label, payload.host, payload.port,
            payload.username, payload.password, payload.database,
            dialect=payload.dialect, schema_name=payload.schema_name,
            org_id=decision.org_id,
            registry_id=decision.registry_id,
            canonical_db_id=decision.canonical_db_id,
        )
        connector = DBS.build_connector(user["id"], row["id"])
        connector.test_connection()
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        # The saved record can be retried later; never expose the original DSN or password.
        reason = diagnose_connection_failure(exc)
        if row is None:
            raise HTTPException(422, reason) from exc
        KNOWLEDGE.record_audit(
            user["id"], "connection_created", "saved_disconnected",
            datasource_id=row["id"], details={"dialect": payload.dialect, "label": payload.label},
        )
        return {**row, "connected": False, "warning": f"Saved but not connected. {reason}"}
    ws = workspace(user["id"])
    with ws.state_lock:
        ws.connectors[row["id"]] = connector
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=row["id"])
    KNOWLEDGE.record_audit(
        user["id"], "connection_created", "connected",
        datasource_id=row["id"], details={"dialect": payload.dialect, "label": payload.label},
    )
    return {**row, "connected": True}


@app.put("/api/databases/{connection_id}")
def database_update(connection_id: str, payload: DatabaseUpdateInput, user: dict = Depends(_current_user)):
    if connection_id == "env":
        raise HTTPException(400, "The configured connection is managed in your .env file.")
    _require_owned_connection(user["id"], connection_id)
    try:
        ENTERPRISE_AUTH.authorize_datasource_action(user["id"], connection_id, "connect_database")
        decision = ENTERPRISE_AUTH.authorize_connection_submission(
            user["id"],
            dialect=payload.dialect,
            host=payload.host,
            port=payload.port,
            database_name=payload.database,
            schema_name=payload.schema_name,
        )
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc

    tested_connector = None
    connected_ok = False
    warning = ""
    try:
        tested_connector = DBS.build_ephemeral_connector(
            user_id=user["id"],
            label=payload.label,
            host=payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            database=payload.database,
            dialect=payload.dialect,
            schema_name=payload.schema_name,
            auth_mode=payload.auth_mode,
            existing_connection_id=connection_id,
        )
        if not payload.save_disconnected:
            tested_connector.test_connection()
            connected_ok = True
        else:
            if hasattr(tested_connector, "close"):
                tested_connector.close()
            tested_connector = None
            warning = "Saved as disconnected configuration."
    except AuthError as exc:
        if tested_connector is not None and hasattr(tested_connector, "close"):
            tested_connector.close()
        raise HTTPException(400, str(exc))
    except Exception as exc:
        if tested_connector is not None and hasattr(tested_connector, "close"):
            tested_connector.close()
        # Preserve original saved connection untouched when validation fails!
        reason = diagnose_connection_failure(exc)
        KNOWLEDGE.record_audit(
            user["id"], "connection_edited", "validation_failed",
            datasource_id=connection_id, details={"label": payload.label},
        )
        raise HTTPException(422, f"Connection test failed; original configuration was preserved. {reason}") from exc

    try:
        updated = DBS.update_connection(
            user["id"],
            connection_id,
            label=payload.label,
            host=payload.host,
            port=payload.port,
            username=payload.username,
            password=payload.password,
            database=payload.database,
            dialect=payload.dialect,
            schema_name=payload.schema_name,
            auth_mode=payload.auth_mode,
            org_id=decision.org_id,
            registry_id=decision.registry_id,
            canonical_db_id=decision.canonical_db_id,
        )
    except AuthError as exc:
        if tested_connector is not None and hasattr(tested_connector, "close"):
            tested_connector.close()
        raise HTTPException(400, str(exc))

    # If the actual DB target changed, flag existing knowledge so it cannot silently apply to the new target.
    if updated.get("target_changed"):
        KNOWLEDGE.mark_target_changed(user["id"], connection_id, updated["target_fingerprint"])

    ws = workspace(user["id"])
    with ws.state_lock:
        old_connector = ws.connectors.pop(connection_id, None)
        if old_connector:
            from metadata.schema_inspector import invalidate_cached_sql_schema
            invalidate_cached_sql_schema(old_connector)
            if hasattr(old_connector, "close"):
                try:
                    old_connector.close()
                except Exception:
                    pass
        if connected_ok and tested_connector is not None:
            ws.connectors[connection_id] = tested_connector
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=connection_id)

    KNOWLEDGE.record_audit(
        user["id"], "connection_edited", "connected" if connected_ok else "saved_disconnected",
        datasource_id=connection_id,
        details={"label": updated["label"], "target_changed": bool(updated.get("target_changed"))},
    )
    return {
        **updated,
        "connected": connected_ok,
        "warning": warning or None,
        "knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
    }


@app.post("/api/databases/{connection_id}/connect")
def database_connect(connection_id: str, user: dict = Depends(_current_user)):
    try:
        _require_owned_connection(user["id"], connection_id)
        ENTERPRISE_AUTH.authorize_datasource_action(user["id"], connection_id, "connect_database")
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    try:
        connector = DBS.build_connector(user["id"], connection_id)
        connector.test_connection()
    except AuthError as exc:
        KNOWLEDGE.record_audit(user["id"], "datasource_switch", "denied", datasource_id=connection_id)
        raise HTTPException(404, str(exc))
    except Exception as exc:
        KNOWLEDGE.record_audit(user["id"], "datasource_switch", "failed", datasource_id=connection_id)
        raise HTTPException(422, diagnose_connection_failure(exc)) from exc
    ws = workspace(user["id"])
    with ws.state_lock:
        ws.connectors[connection_id] = connector
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=connection_id)
    KNOWLEDGE.record_audit(user["id"], "datasource_connected", "success", datasource_id=connection_id)
    return {"ok": True}


@app.post("/api/databases/{connection_id}/disconnect")
def database_disconnect(connection_id: str, user: dict = Depends(_current_user)):
    # Avoid letting a user disconnect an unknown record belonging to someone else.
    _require_owned_connection(user["id"], connection_id)
    ws = workspace(user["id"])
    with ws.state_lock:
        old_connector = ws.connectors.pop(connection_id, None)
        if old_connector:
            from metadata.schema_inspector import invalidate_cached_sql_schema
            invalidate_cached_sql_schema(old_connector)
            if hasattr(old_connector, "close"):
                old_connector.close()
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=connection_id)
    KNOWLEDGE.record_audit(user["id"], "datasource_disconnected", "success", datasource_id=connection_id)
    return {"ok": True}


@app.delete("/api/databases/{connection_id}")
def database_delete(connection_id: str, user: dict = Depends(_current_user)):
    if connection_id == "env":
        raise HTTPException(400, "The configured connection is managed in your .env file.")
    _require_owned_connection(user["id"], connection_id)
    DBS.delete_connection(user["id"], connection_id)
    KNOWLEDGE.delete_all_for_datasource(user["id"], connection_id)
    # Delete ONLY this employee's schema instance; shared immutable snapshots are never affected.
    SCHEMA_CATALOG.instances.delete_employee_instances(user["id"], datasource_id=connection_id)
    ws = workspace(user["id"])
    with ws.state_lock:
        old_connector = ws.connectors.pop(connection_id, None)
        if old_connector:
            from metadata.schema_inspector import invalidate_cached_sql_schema
            invalidate_cached_sql_schema(old_connector)
            if hasattr(old_connector, "close"):
                old_connector.close()
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=connection_id)
    KNOWLEDGE.record_audit(user["id"], "connection_deleted", "success", datasource_id=connection_id)
    return {"ok": True}


# -----------------------------------------------------------------------------
# Optional Datasource-Specific Database Knowledge Management Endpoints
# -----------------------------------------------------------------------------

def _reconcile_knowledge_if_stale(user_id: int, connection_id: str) -> None:
    """Reconcile false-positive schema_changed stale flags against live/cached schema (zero cost when clean)."""
    active = KNOWLEDGE.get_active_knowledge(user_id, connection_id)
    if not active or not active.get("stale"):
        return
    if active.get("source_count", 0) == 0:
        KNOWLEDGE.check_and_mark_schema_drift(user_id, connection_id, "")
        return
    if active.get("stale_reason") != "schema_changed":
        return
    try:
        from knowledge.store import compute_schema_fingerprint
        ws = workspace(user_id)
        db_schema = None
        if ws.agent and isinstance(getattr(ws.agent, "_schema", None), dict):
            sources = (ws.agent._schema or {}).get("sources") or {}
            db_schema = sources.get(connection_id) or sources.get(f"db:{connection_id}")
        if not db_schema:
            connector = DBS.build_connector(user_id, connection_id)
            if connector is not None:
                db_schema = inspect_sql_database_cached(connector, source_id=connection_id)
        if isinstance(db_schema, dict) and db_schema.get("tables"):
            fp = compute_schema_fingerprint(db_schema)
            KNOWLEDGE.check_and_mark_schema_drift(user_id, connection_id, fp, db_schema=db_schema)
    except Exception:
        pass


@app.get("/api/databases/{connection_id}/knowledge")
def database_knowledge_overview(connection_id: str, user: dict = Depends(_current_user)):
    creds = _require_owned_connection(user["id"], connection_id)
    try:
        ENTERPRISE_AUTH.authorize_datasource_action(user["id"], connection_id, "read_schema")
    except DatabaseAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    _reconcile_knowledge_if_stale(user["id"], connection_id)
    active = KNOWLEDGE.get_active_knowledge(user["id"], connection_id)
    return {
        "datasource_id": connection_id,
        "label": creds["label"],
        "database": creds["database"],
        "summary": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
        "documents": KNOWLEDGE.list_documents(user["id"], connection_id),
        "recent_rejections": KNOWLEDGE.list_recent_rejections(user["id"], connection_id),
        "active_knowledge": active["merged"] if active else None,
        "conflicts": active["conflicts"] if active else [],
        "supported_formats": supported_formats(),
        "max_file_bytes": MAX_DOCUMENT_BYTES,
    }


async def _read_bounded_upload(
    file: UploadFile,
    max_bytes: int,
    chunk_size: int = 256 * 1024,
) -> bytes:
    """Stream actual received bytes with a hard cap; never trust Content-Length alone.

    Always closes the underlying UploadFile/SpooledTemporaryFile on completion or error
    so partial uploads and temporary files are cleaned up promptly.
    """
    buf = bytearray()
    total = 0
    try:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                buf.clear()
                raise _UploadTooLargeError()
            buf.extend(chunk)
        return bytes(buf)
    finally:
        try:
            await file.close()
        except Exception:
            pass


@app.post("/api/databases/{connection_id}/knowledge/documents")
async def database_knowledge_upload(
    connection_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(_current_user),
):
    _enforce_rate_limit("knowledge_upload", str(user["id"]), limit=20, window_seconds=60)
    _require_owned_connection(user["id"], connection_id)
    safe_name = Path(file.filename or "document").name
    limit_mb = MAX_DOCUMENT_BYTES // (1024 * 1024)
    try:
        raw = await _read_bounded_upload(file, MAX_DOCUMENT_BYTES)
    except _UploadTooLargeError:
        KNOWLEDGE.record_audit(
            user["id"], "document_rejected", "rejected_oversized",
            datasource_id=connection_id,
            details={"filename": safe_name, "reason": f"Document exceeds the {limit_mb} MB upload limit."},
        )
        raise HTTPException(413, f"Document exceeds the {limit_mb} MB upload limit.")

    def _run_upload():
        try:
            doc_auth = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], connection_id, "read_schema")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        creds, db_schema, connector = _resolve_live_schema(user["id"], connection_id)
        return process_document_upload(
            KNOWLEDGE,
            user_id=user["id"],
            datasource_id=connection_id,
            filename=file.filename or "document",
            raw_bytes=raw,
            db_schema=db_schema,
            database_name=creds["database"],
            schema_name=creds.get("schema_name", ""),
            target_fingerprint=creds.get("target_fingerprint", ""),
            connector=connector,
            content_type=file.content_type,
            org_id=doc_auth.org_id,
            canonical_db_id=doc_auth.canonical_db_id,
        )

    try:
        return await asyncio.to_thread(_run_upload)
    except DocumentValidationError as exc:
        KNOWLEDGE.record_audit(
            user["id"], "document_rejected", "rejected_validation",
            datasource_id=connection_id,
            details={"filename": safe_name, "reason": str(exc)},
        )
        raise HTTPException(400, str(exc))
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/databases/{connection_id}/knowledge/documents/{document_id}/replace")
async def database_knowledge_replace(
    connection_id: str,
    document_id: str,
    file: UploadFile = File(...),
    user: dict = Depends(_current_user),
):
    _enforce_rate_limit("knowledge_upload", str(user["id"]), limit=20, window_seconds=60)
    _require_owned_connection(user["id"], connection_id)
    safe_name = Path(file.filename or "document").name
    limit_mb = MAX_DOCUMENT_BYTES // (1024 * 1024)
    try:
        raw = await _read_bounded_upload(file, MAX_DOCUMENT_BYTES)
    except _UploadTooLargeError:
        KNOWLEDGE.record_audit(
            user["id"], "document_rejected", "rejected_oversized",
            datasource_id=connection_id,
            details={"filename": safe_name, "reason": f"Document exceeds the {limit_mb} MB upload limit.", "replace_attempt": True},
        )
        raise HTTPException(413, f"Document exceeds the {limit_mb} MB upload limit.")

    def _run_replace():
        try:
            doc_auth = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], connection_id, "read_schema")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        creds, db_schema, connector = _resolve_live_schema(user["id"], connection_id)
        return process_document_upload(
            KNOWLEDGE,
            user_id=user["id"],
            datasource_id=connection_id,
            filename=file.filename or "document",
            raw_bytes=raw,
            db_schema=db_schema,
            database_name=creds["database"],
            schema_name=creds.get("schema_name", ""),
            target_fingerprint=creds.get("target_fingerprint", ""),
            connector=connector,
            replace_document_id=document_id,
            content_type=file.content_type,
            org_id=doc_auth.org_id,
            canonical_db_id=doc_auth.canonical_db_id,
        )

    try:
        return await asyncio.to_thread(_run_replace)
    except DocumentValidationError as exc:
        KNOWLEDGE.record_audit(
            user["id"], "document_rejected", "rejected_validation",
            datasource_id=connection_id,
            details={"filename": safe_name, "reason": str(exc), "replace_attempt": True},
        )
        raise HTTPException(400, str(exc))
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/databases/{connection_id}/knowledge/documents/{document_id}/confirm")
def database_knowledge_confirm_partial(
    connection_id: str,
    document_id: str,
    user: dict = Depends(_current_user),
):
    """Explicitly confirm and activate a PARTIALLY_MATCHED document after user review."""
    creds = _require_owned_connection(user["id"], connection_id)
    try:
        doc, active = KNOWLEDGE.confirm_partial_document(
            user["id"], connection_id, document_id, target_fingerprint=creds.get("target_fingerprint", ""),
        )
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))
    return {
        "ok": True,
        "document": doc,
        "active_knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
        "conflicts": active.get("conflicts") or [],
    }


@app.post("/api/databases/{connection_id}/knowledge/documents/{document_id}/discard")
def database_knowledge_discard_partial(
    connection_id: str,
    document_id: str,
    user: dict = Depends(_current_user),
):
    """Reject and completely remove an unconfirmed PARTIALLY_MATCHED document."""
    _require_owned_connection(user["id"], connection_id)
    try:
        KNOWLEDGE.discard_pending_document(user["id"], connection_id, document_id)
    except KnowledgeStoreError as exc:
        raise HTTPException(400, str(exc))
    return {
        "ok": True,
        "active_knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
    }


@app.get("/api/databases/{connection_id}/knowledge/documents/{document_id}")
def database_knowledge_document_detail(
    connection_id: str,
    document_id: str,
    user: dict = Depends(_current_user),
):
    creds = _require_owned_connection(user["id"], connection_id)
    try:
        return KNOWLEDGE.get_document_knowledge_detail(
            user["id"],
            connection_id,
            document_id,
            database_name=creds["database"],
            datasource_label=creds["label"],
        )
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))


@app.delete("/api/databases/{connection_id}/knowledge/documents/{document_id}")
def database_knowledge_remove_source(
    connection_id: str,
    document_id: str,
    user: dict = Depends(_current_user),
):
    """Remove the uploaded source document ONLY; preserve last successfully processed learned knowledge."""
    _require_owned_connection(user["id"], connection_id)
    try:
        doc = KNOWLEDGE.remove_source_document(user["id"], connection_id, document_id)
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))
    return {
        "ok": True,
        "document": doc,
        "learned_knowledge_preserved": bool(doc.get("learned_knowledge_active")),
        "message": (
            "Source file removed — learned knowledge retained."
            if doc.get("learned_knowledge_active")
            else "Source file removed."
        ),
        "active_knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
    }


@app.delete("/api/databases/{connection_id}/knowledge/documents/{document_id}/learned")
def database_knowledge_delete_learned(
    connection_id: str,
    document_id: str,
    user: dict = Depends(_current_user),
):
    """Explicitly delete learned knowledge produced by this document and recompute active knowledge."""
    creds = _require_owned_connection(user["id"], connection_id)
    try:
        active = KNOWLEDGE.delete_learned_knowledge(
            user["id"], connection_id, document_id, target_fingerprint=creds.get("target_fingerprint", ""),
        )
    except KnowledgeStoreError as exc:
        raise HTTPException(404, str(exc))
    return {
        "ok": True,
        "active_knowledge": KNOWLEDGE.datasource_knowledge_summary(user["id"], connection_id),
        "remaining_sources": active.get("source_count", 0),
    }


@app.get("/api/audit-logs")
def security_audit_logs(limit: int = Query(default=50, ge=1, le=200), user: dict = Depends(_current_user)):
    return {"events": KNOWLEDGE.list_audit_logs(user["id"], limit=limit)}


# -----------------------------------------------------------------------------
# Enterprise Identity, Database Registry, Schema Overlay & Query History APIs
# -----------------------------------------------------------------------------

class OrganizationInput(BaseModel):
    name: str
    slug: str
    enforce_registry: bool = True
    settings: dict[str, Any] = Field(default_factory=dict)


class DepartmentInput(BaseModel):
    name: str
    description: str = ""


class TierInput(BaseModel):
    name: str
    rank: int
    description: str = ""


class EmployeeProfileInput(BaseModel):
    org_id: str | None = None
    department_id: str | None = None
    tier_id: str | None = None
    role: str | None = None
    is_org_admin: bool | None = None
    is_platform_admin: bool | None = None
    clear_revocation: bool = False


class RegistryDatabaseInput(BaseModel):
    org_id: str
    name: str
    classification: str = "internal"
    dialect: str
    host: str = ""
    port: int = Field(default=0, ge=0, le=65535)
    database_name: str
    schema_name: str = ""
    min_tier_rank: int | None = None
    access_policy: dict[str, Any] = Field(default_factory=dict)


class DatabaseGrantInput(BaseModel):
    org_id: str
    subject_type: Literal["user", "role", "department", "tier"]
    subject_id: str
    actions: list[str]
    effect: Literal["allow", "deny"] = "allow"
    restrictions: dict[str, Any] = Field(default_factory=dict)


class SchemaOverlayInput(BaseModel):
    table_descriptions: dict[str, str] | None = None
    column_descriptions: dict[str, dict[str, str]] | None = None
    notes: dict[str, str] | None = None


@app.post("/api/admin/organizations")
def admin_create_organization(payload: OrganizationInput, user: dict = Depends(_current_user)):
    try:
        ENTERPRISE_AUTH.require_admin(user["id"], "administer_platform")
        return ENTERPRISE_AUTH.create_organization(
            payload.name, payload.slug, enforce_registry=payload.enforce_registry, settings=payload.settings
        )
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/admin/organizations/{org_id}/departments")
def admin_create_department(org_id: str, payload: DepartmentInput, user: dict = Depends(_current_user)):
    try:
        ENTERPRISE_AUTH.require_admin(user["id"], "manage_org_policies", org_id=org_id)
        return ENTERPRISE_AUTH.create_department(org_id, payload.name, description=payload.description)
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/admin/organizations/{org_id}/tiers")
def admin_create_tier(org_id: str, payload: TierInput, user: dict = Depends(_current_user)):
    try:
        ENTERPRISE_AUTH.require_admin(user["id"], "manage_org_policies", org_id=org_id)
        return ENTERPRISE_AUTH.create_tier(org_id, payload.name, payload.rank, description=payload.description)
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.put("/api/admin/employees/{target_user_id}/profile")
def admin_assign_employee_profile(target_user_id: int, payload: EmployeeProfileInput, user: dict = Depends(_current_user)):
    try:
        action = "administer_platform" if payload.is_platform_admin is not None else "manage_org_policies"
        ENTERPRISE_AUTH.require_admin(user["id"], action, org_id=payload.org_id)
        return ENTERPRISE_AUTH.assign_employee_profile(
            target_user_id,
            org_id=payload.org_id,
            department_id=payload.department_id,
            tier_id=payload.tier_id,
            role=payload.role,
            is_org_admin=payload.is_org_admin,
            is_platform_admin=payload.is_platform_admin,
            clear_revocation=payload.clear_revocation,
        )
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/admin/employees/{target_user_id}/revoke")
def admin_revoke_employee(target_user_id: int, user: dict = Depends(_current_user)):
    target = ENTERPRISE_AUTH.get_employee_profile(target_user_id)
    if not target:
        raise HTTPException(404, "Employee not found.")
    try:
        ENTERPRISE_AUTH.require_admin(user["id"], "manage_org_policies", org_id=target.get("org_id"))
        ENTERPRISE_AUTH.revoke_employee_access(target_user_id, actor_user_id=user["id"])
        return {"ok": True}
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.post("/api/admin/registry/databases")
def admin_register_database(payload: RegistryDatabaseInput, user: dict = Depends(_current_user)):
    try:
        return ENTERPRISE_AUTH.register_database(
            org_id=payload.org_id,
            name=payload.name,
            classification=payload.classification,
            dialect=payload.dialect,
            host=payload.host,
            port=payload.port,
            database_name=payload.database_name,
            schema_name=payload.schema_name,
            min_tier_rank=payload.min_tier_rank,
            access_policy=payload.access_policy,
            registered_by_user_id=user["id"],
            enforce_admin_check=True,
        )
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/admin/registry/databases/{registry_id}")
def admin_deactivate_database(registry_id: str, user: dict = Depends(_current_user)):
    try:
        ENTERPRISE_AUTH.deactivate_database(registry_id, actor_user_id=user["id"])
        return {"ok": True}
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/admin/registry/databases/{registry_id}/grants")
def admin_grant_database_access(registry_id: str, payload: DatabaseGrantInput, user: dict = Depends(_current_user)):
    try:
        return ENTERPRISE_AUTH.grant_database_access(
            org_id=payload.org_id,
            registry_id=registry_id,
            subject_type=payload.subject_type,
            subject_id=payload.subject_id,
            actions=payload.actions,
            effect=payload.effect,
            restrictions=payload.restrictions,
            granted_by_user_id=user["id"],
            enforce_admin_check=True,
        )
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.delete("/api/admin/registry/grants/{grant_id}")
def admin_revoke_database_grant(grant_id: str, user: dict = Depends(_current_user)):
    try:
        ENTERPRISE_AUTH.revoke_grant(grant_id, actor_user_id=user["id"])
        return {"ok": True}
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


# -----------------------------------------------------------------------------
# Admin Panel: Employee Search, Resource Inventory, Permissions, Usage & Audit
# (Routes extracted into web_api/routes/admin.py)
# -----------------------------------------------------------------------------

from web_api.routes.admin import ResourcePermissionUpdateInput, ResourceRevokeInput, create_admin_router  # noqa: E402


def _invalidate_employee_permission_caches(target_user_id: int) -> None:
    """Purge cached authorization, schema projections, and dashboard filter results for an employee."""
    uid = int(target_user_id)
    # 1. Evict session cache entries for this user
    with _session_cache_lock:
        stale_tokens = [tok for tok, (_, udict) in _session_cache.items() if int(udict.get("id", -1)) == uid]
        for tok in stale_tokens:
            _session_cache.pop(tok, None)
    # 2. Clear cached schema projections & agent state in active workspace (without touching other users)
    with _workspaces_lock:
        ws = _workspaces.get(uid)
    if ws is not None:
        with ws.state_lock:
            ws.cached_schemas.clear()
            ws.source_agent_schemas.clear()
            ws.dirty_sources.clear()
            ws.agent = None
    # 3. Clear dashboard filter cache for this employee
    try:
        with DBS._connect() as conn:
            conn.execute("DELETE FROM dashboard_filter_cache WHERE user_id = ?", (uid,))
    except Exception:
        pass
    try:
        clear_retrieval_cache()
    except Exception:
        pass


def _sync_org_disk_files_to_registry(org_id: str) -> None:
    """Ensure any pre-existing uploaded Excel/CSV files on disk for org employees are registered in org_file_resources."""
    from security.endpoint_guard import FILE_PARSER_VERSION, compute_canonical_file_id, compute_file_content_hash

    if not UPLOAD_ROOT.exists():
        return
    try:
        with ENTERPRISE_AUTH._connect() as conn:
            urows = conn.execute(
                "SELECT id FROM users WHERE org_id = ? OR (org_id IS NULL AND ? = 'org_default')",
                (str(org_id), str(org_id)),
            ).fetchall()
            existing_rows = conn.execute(
                "SELECT owner_user_id, filename FROM org_file_resources WHERE org_id = ? AND is_active = 1",
                (str(org_id),),
            ).fetchall()
    except Exception:
        return

    existing_keys = {(int(r["owner_user_id"]), str(r["filename"])) for r in existing_rows}
    for ur in urows:
        uid = int(ur["id"])
        for path in _uploaded_files(uid):
            if (uid, path.name) in existing_keys:
                continue
            ext = path.suffix.lower()
            if ext not in ACTIVE_SPREADSHEET_EXTENSIONS:
                continue
            try:
                raw = path.read_bytes()
                fhash = compute_file_content_hash(raw)
                cfile_id, _ = compute_canonical_file_id(org_id, ext, fhash, parser_version=FILE_PARSER_VERSION)
                sheets_list: list[str] = []
                cols_by_sheet: dict[str, list[str]] = {}
                try:
                    loaded = ExcelConnector(path).load_all()
                    for skey, df in loaded.items():
                        attrs = getattr(df, "attrs", None) or {}
                        sname = str(attrs.get("source_sheet") or (skey.split("::", 1)[1] if "::" in skey else skey))
                        sheets_list.append(sname)
                        cols_by_sheet[sname] = [str(c) for c in list(df.columns)]
                except Exception:
                    pass
                ENTERPRISE_AUTH.register_file_resource(
                    org_id=str(org_id),
                    owner_user_id=uid,
                    filename=path.name,
                    original_filename=path.name,
                    file_ext=ext,
                    file_size=len(raw),
                    file_hash=fhash,
                    canonical_file_id=cfile_id or "",
                    storage_relpath=f"{uid}/{path.name}",
                    sheets=sheets_list,
                    columns_by_sheet=cols_by_sheet,
                )
            except Exception:
                continue


def _disconnect_resource_for_employee(
    target_user_id: int,
    resource_id: str,
    *,
    cancel_jobs: bool = True,
) -> dict[str, Any]:
    """Immediately disconnect a revoked or insufficient-permission resource from an employee's workspace.

    Never connects any datasource, never triggers schema builds, and never affects other employees
    or shared organization resources/snapshots.
    """
    uid = int(target_user_id)
    disconnected_conns = 0
    removed_files = 0
    cancelled_jobs = 0
    revoked_source_ids: list[str] = []
    resource_name = str(resource_id)
    resource_kind = "database"

    reg = ENTERPRISE_AUTH.get_registered_database(resource_id)
    fres = None if reg is not None else ENTERPRISE_AUTH.get_file_resource(resource_id)
    if reg is not None:
        resource_name = str(reg.get("name") or resource_id)
        resource_kind = "database"
    elif fres is not None:
        resource_name = str(fres.get("original_filename") or fres.get("filename") or resource_id)
        resource_kind = "file"
        revoked_source_ids.append(_file_source_id(str(fres["filename"])))

    matching_cids: set[str] = set()
    if reg is not None:
        try:
            with ENTERPRISE_AUTH._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT id FROM database_connections
                    WHERE user_id = ?
                      AND (registry_id = ? OR (canonical_db_id IS NOT NULL AND canonical_db_id = ?))
                    """,
                    (uid, reg["id"], reg["canonical_db_id"]),
                ).fetchall()
                matching_cids = {str(r["id"]) for r in rows}
                revoked_source_ids.extend(sorted(matching_cids))
        except Exception:
            matching_cids = set()

    with _workspaces_lock:
        ws = _workspaces.get(uid)

    if ws is not None:
        if reg is not None:
            with ws.state_lock:
                for cid in list(ws.connectors.keys()):
                    if cid == "env":
                        continue
                    if cid in matching_cids or cid == resource_id:
                        old_conn = ws.connectors.pop(cid, None)
                        if old_conn is not None:
                            disconnected_conns += 1
                            try:
                                from metadata.schema_inspector import invalidate_cached_sql_schema
                                invalidate_cached_sql_schema(old_conn)
                            except Exception:
                                pass
                            if hasattr(old_conn, "close"):
                                try:
                                    old_conn.close()
                                except Exception:
                                    pass
                        ws.cached_schemas.pop(cid, None)
                        ws.source_agent_schemas.pop(cid, None)
                        ws.dirty_sources.discard(cid)
                ws.schema_progress = {}
                ws.agent = None

        elif fres is not None:
            fname = str(fres["filename"])
            src_key = _file_source_id(fname)
            with ws.state_lock:
                for skey in list(ws.sheets.keys()):
                    if _sheet_file_name(skey, ws.sheets[skey]) == fname:
                        ws.sheets.pop(skey, None)
                        removed_files += 1
                if ws.lazy_file_sheets.pop(fname, None) is not None:
                    removed_files += 1
                ws.file_hashes.pop(fname, None)
                ws.cached_schemas.pop(src_key, None)
                ws.source_agent_schemas.pop(src_key, None)
                ws.dirty_sources.discard(src_key)
                ws.schema_progress = {}
                ws.agent = None

        if cancel_jobs:
            with ws.state_lock:
                for req_id, ev in list(ws.active_requests.items()):
                    if not ev.is_set():
                        ev.set()
                        cancelled_jobs += 1
                    job = ws.active_jobs.get(req_id)
                    if job and job.get("status") == "running":
                        job["status"] = "cancelled"

    if cancel_jobs:
        with _dashboard_refresh_lock:
            for (r_uid, _dash_id), ev in list(_active_dashboard_refreshes.items()):
                if int(r_uid) == uid and not ev.is_set():
                    ev.set()
                    cancelled_jobs += 1

    return {
        "disconnected_connections": disconnected_conns,
        "removed_files": removed_files,
        "cancelled_jobs": cancelled_jobs,
        "source_ids": list(dict.fromkeys(revoked_source_ids)),
        "resource_name": resource_name,
        "resource_kind": resource_kind,
    }


import sys as _sys
app.include_router(create_admin_router(_sys.modules[__name__]))


@app.get("/api/registry/databases")
def list_approved_databases_for_employee(user: dict = Depends(_current_user)):
    return {"databases": ENTERPRISE_AUTH.list_visible_databases(user["id"])}


@app.post("/api/databases/{connection_id}/knowledge/documents/{document_id}/approve-org")
def approve_document_for_organization(connection_id: str, document_id: str, user: dict = Depends(_current_user)):
    creds = _require_owned_connection(user["id"], connection_id)
    org_id = creds.get("org_id")
    canonical_db_id = creds.get("canonical_db_id")
    if not org_id or not canonical_db_id:
        raise HTTPException(400, "Connection is not bound to an organization and verified database identity.")
    try:
        ENTERPRISE_AUTH.require_admin(user["id"], "approve_org_knowledge", org_id=org_id)
        summary = KNOWLEDGE.approve_document_for_org(
            user["id"],
            connection_id,
            document_id,
            org_id=org_id,
            canonical_db_id=canonical_db_id,
            approved_by_user_id=user["id"],
        )
        clear_retrieval_cache()
        return {"ok": True, "org_knowledge": summary}
    except AdminAuthorizationError as exc:
        raise HTTPException(403, str(exc)) from exc
    except KnowledgeStoreError as exc:
        raise HTTPException(400, str(exc)) from exc


def _resolve_user_org_id(user_id: int) -> str:
    profile = ENTERPRISE_AUTH.get_employee_profile(user_id)
    if profile and profile.get("org_id"):
        return str(profile["org_id"])
    return "org_default"


@app.get("/api/schema/instance/{source_id}/overlay")
def get_schema_instance_overlay(source_id: str, user: dict = Depends(_current_user)):
    _authorize_active_user(user["id"])
    if source_id.startswith("file:"):
        fname = source_id[len("file:"):]
        user_file = (UPLOAD_ROOT / str(user["id"]) / fname).resolve()
        user_dir = (UPLOAD_ROOT / str(user["id"])).resolve()
        if not user_file.is_relative_to(user_dir) or not user_file.is_file():
            raise HTTPException(404, "File not found.")
        org_id = _resolve_user_org_id(user["id"])
    else:
        try:
            decision = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], source_id, "read_schema")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        org_id = decision.org_id or f"user_{user['id']}"
    inst = SCHEMA_CATALOG.instances.get_instance(org_id, user["id"], source_id)
    if inst is None:
        return {"source_id": source_id, "instance_version": 0, "overlay": {}}
    return {
        "source_id": source_id,
        "instance_id": inst["id"],
        "base_snapshot_id": inst["base_snapshot_id"],
        "instance_version": inst["instance_version"],
        "overlay": inst["overlay"],
    }


@app.put("/api/schema/instance/{source_id}/overlay")
def update_schema_instance_overlay(source_id: str, payload: SchemaOverlayInput, user: dict = Depends(_current_user)):
    _authorize_active_user(user["id"])
    if source_id.startswith("file:"):
        fname = source_id[len("file:"):]
        user_file = (UPLOAD_ROOT / str(user["id"]) / fname).resolve()
        user_dir = (UPLOAD_ROOT / str(user["id"])).resolve()
        if not user_file.is_relative_to(user_dir) or not user_file.is_file():
            raise HTTPException(404, "File not found.")
        org_id = _resolve_user_org_id(user["id"])
    else:
        try:
            decision = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], source_id, "read_schema")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        org_id = decision.org_id or f"user_{user['id']}"
    try:
        updated = SCHEMA_CATALOG.instances.update_private_overlay(
            org_id=org_id,
            user_id=user["id"],
            datasource_id=source_id,
            table_descriptions=payload.table_descriptions,
            column_descriptions=payload.column_descriptions,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    _invalidate_schema_cache(ws, source_id=source_id)
    return {
        "ok": True,
        "instance_id": updated["id"],
        "instance_version": updated["instance_version"],
        "overlay": updated["overlay"],
    }


@app.get("/api/query-history")
def get_user_query_history(limit: int = Query(default=50, ge=1, le=200), user: dict = Depends(_current_user)):
    from agent.query_history import list_user_query_history
    profile = ENTERPRISE_AUTH.get_employee_profile(user["id"])
    if profile and profile.get("access_revoked_at"):
        raise HTTPException(403, "Access has been revoked.")
    return {
        "items": list_user_query_history(
            user["id"],
            org_id=profile.get("org_id") if profile else None,
            limit=limit,
            db_path=DB_PATH,
        )
    }


# Uploaded spreadsheets persist privately under a per-user directory, and are
# lazily loaded in the current server process upon first use.
UPLOAD_ROOT = Path(os.getenv("ATLAS_UPLOAD_DIRECTORY", "data/web_uploads"))
MAX_UPLOAD_BYTES = 15 * 1024 * 1024


def _uploaded_files(user_id: int):
    user_dir = UPLOAD_ROOT / str(user_id)
    return sorted([p for p in user_dir.iterdir() if p.is_file() and p.suffix.lower() in {".csv", ".xlsx", ".xls"}]) if user_dir.exists() else []


def _restore_sheets(ws: Workspace, user_id: int):
    from security.endpoint_guard import FILE_PARSER_VERSION, compute_canonical_file_id, compute_file_content_hash

    with ws.state_lock:
        if ws.sheets or ws.lazy_file_sheets:
            return
        org_id = _resolve_user_org_id(user_id)
        for path in _uploaded_files(user_id):
            ext = path.suffix.lower()
            if ext not in ACTIVE_SPREADSHEET_EXTENSIONS:
                continue  # Preserve unsupported historical uploads.
            try:
                if not ENTERPRISE_AUTH.authorize_file_resource(user_id, path.name, "read_file").allowed:
                    continue
                fhash = ws.file_hashes.get(path.name) or compute_file_content_hash(path.read_bytes())
                ws.file_hashes[path.name] = fhash
                cfile_id, verified = compute_canonical_file_id(org_id, ext, fhash, parser_version=FILE_PARSER_VERSION)
                if verified:
                    snap = SCHEMA_CATALOG.find_reusable_file_snapshot(org_id=org_id, canonical_file_id=cfile_id)
                    if snap is not None and (snap.get("schema") or {}).get("tables"):
                        ws.lazy_file_sheets[path.name] = list(snap["schema"]["tables"].keys())
                        continue
                ws.sheets.update(ExcelConnector(path).load_all())
            except Exception:
                continue


def _ensure_file_loaded(ws: Workspace, user_id: int, filename: str) -> dict[str, Any]:
    """Lazily parse a user's own uploaded Excel/CSV file into ws.sheets when query execution needs DataFrames."""
    with ws.state_lock:
        matched = {k: df for k, df in ws.sheets.items() if _sheet_file_name(k, df) == filename}
        if matched:
            return matched
    path = (UPLOAD_ROOT / str(user_id) / filename).resolve()
    user_dir = (UPLOAD_ROOT / str(user_id)).resolve()
    if not path.is_relative_to(user_dir) or not path.is_file():
        return {}
    loaded = ExcelConnector(path).load_all()
    with ws.state_lock:
        ws.sheets.update(loaded)
        ws.lazy_file_sheets.pop(filename, None)
        ws.agent = None
    return loaded


@app.get("/api/files")
def files_list(user: dict = Depends(_current_user)):
    ws = workspace(user["id"])
    uploaded = _uploaded_files(user["id"])
    revoked_names: set[str] = set()
    file_entries = []
    for path in uploaded:
        allowed = ENTERPRISE_AUTH.authorize_file_resource(user["id"], path.name, "read_file").allowed
        if not allowed:
            revoked_names.add(path.name)
        file_entries.append({
            "filename": path.name,
            "size": path.stat().st_size,
            "supported": path.suffix.lower() in ACTIVE_SPREADSHEET_EXTENSIONS,
            "access_revoked": not allowed,
        })
    with ws.state_lock:
        if revoked_names:
            for skey in list(ws.sheets.keys()):
                if _sheet_file_name(skey, ws.sheets[skey]) in revoked_names:
                    ws.sheets.pop(skey, None)
            for rname in revoked_names:
                ws.lazy_file_sheets.pop(rname, None)
        _restore_sheets(ws, user["id"])
        names = [
            k for k, df in ws.sheets.items()
            if _sheet_file_name(k, df) not in revoked_names
        ]
        for fname, sheet_names in ws.lazy_file_sheets.items():
            if fname in revoked_names:
                continue
            for s in sheet_names:
                key = f"{fname}::{s}"
                if key not in names:
                    names.append(key)
    return {"files": file_entries, "sheets": names}


def _validate_spreadsheet_upload(extension: str, data: bytes) -> None:
    """Validate spreadsheet magic bytes, ZIP-bomb bounds, and XML DOCTYPE safety."""
    import io as _io
    import zipfile as _zipfile

    if not data:
        raise HTTPException(400, "Uploaded spreadsheet file is empty.")
    if extension == ".xlsx":
        if not data.startswith(b"PK\x03\x04"):
            raise HTTPException(400, "File content does not match a valid .xlsx workbook.")
        max_uncompressed = 60 * 1024 * 1024
        max_entries = 1000
        try:
            with _zipfile.ZipFile(_io.BytesIO(data), "r") as zf:
                infos = zf.infolist()
                if len(infos) > max_entries:
                    raise HTTPException(400, "Workbook archive contains too many entries.")
                total_uncompressed = 0
                for info in infos:
                    if ".." in Path(info.filename).parts or info.filename.startswith(("/", "\\")):
                        raise HTTPException(400, "Unsafe archive entry path detected in workbook.")
                    if info.file_size > max_uncompressed:
                        raise HTTPException(400, "Workbook archive exceeds safe decompressed size limits.")
                    total_uncompressed += info.file_size
                    if total_uncompressed > max_uncompressed:
                        raise HTTPException(400, "Workbook archive exceeds safe decompressed size limits.")
                    if info.filename.lower().endswith((".xml", ".rels")):
                        streamed = bytearray()
                        with zf.open(info, "r") as member:
                            while True:
                                chunk = member.read(65536)
                                if not chunk:
                                    break
                                streamed.extend(chunk)
                                if len(streamed) > max_uncompressed:
                                    raise HTTPException(400, "Workbook XML member exceeds safe size limits.")
                        upper = bytes(streamed).upper()
                        if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
                            raise HTTPException(400, "Unsafe XML declaration detected in workbook.")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, "Invalid or corrupted .xlsx workbook archive.") from exc
    elif extension == ".xls":
        if not data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise HTTPException(400, "File content does not match a valid .xls workbook.")
    elif extension == ".csv":
        if b"\x00" in data[:8192]:
            raise HTTPException(400, "CSV file appears to contain binary data.")


@app.post("/api/files")
async def file_upload(file: UploadFile = File(...), user: dict = Depends(_current_user)):
    from security.endpoint_guard import FILE_PARSER_VERSION, compute_canonical_file_id, compute_file_content_hash

    _authorize_active_user(user["id"])
    _enforce_rate_limit("file_upload", str(user["id"]), limit=20, window_seconds=60)
    original = Path(file.filename or "upload").name
    extension = Path(original).suffix.lower()
    if extension not in ACTIVE_SPREADSHEET_EXTENSIONS:
        raise HTTPException(400, "Please upload an Excel workbook (.xlsx or .xls) or CSV file (.csv).")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds the 15 MB upload limit.")
    _validate_spreadsheet_upload(extension, data)

    file_hash = compute_file_content_hash(data)
    org_id = _resolve_user_org_id(user["id"])
    canonical_file_id, verified = compute_canonical_file_id(
        org_id, extension, file_hash, parser_version=FILE_PARSER_VERSION
    )

    normalized = re.sub(r"[^a-zA-Z0-9_.-]", "_", Path(original).stem)[:55] or "dataset"
    user_dir = UPLOAD_ROOT / str(user["id"])
    user_dir.mkdir(parents=True, exist_ok=True)
    # Restore any pre-existing uploads BEFORE writing the new file so the new file is never parsed twice!
    ws = workspace(user["id"])
    _restore_sheets(ws, user["id"])
    path = user_dir / f"{normalized}_{uuid4().hex[:8]}{extension}"
    path.write_bytes(data)

    # Check immutable snapshot cache BEFORE parsing workbook/CSV into pandas DataFrames!
    reusable_snap = (
        SCHEMA_CATALOG.find_reusable_file_snapshot(org_id=org_id, canonical_file_id=canonical_file_id)
        if verified
        else None
    )
    if reusable_snap is not None and (reusable_snap.get("schema") or {}).get("tables"):
        tables_dict = reusable_snap["schema"]["tables"]
        sheet_names = list(tables_dict.keys())
        cols_by_sheet = {}
        for sname, sinfo in tables_dict.items():
            raw_cols = sinfo.get("columns") if isinstance(sinfo, dict) else {}
            if isinstance(raw_cols, dict):
                cols_by_sheet[str(sname)] = [str(c) for c in raw_cols.keys()]
            elif isinstance(raw_cols, list):
                cols_by_sheet[str(sname)] = [str(c.get("name") if isinstance(c, dict) else c) for c in raw_cols]
        sheet_keys = [f"{path.name}::{s}" for s in sheet_names]
        with ws.state_lock:
            ws.file_hashes[path.name] = file_hash
            ws.lazy_file_sheets[path.name] = sheet_names
            ws.agent = None
        ENTERPRISE_AUTH.register_file_resource(
            org_id=org_id,
            owner_user_id=user["id"],
            filename=path.name,
            original_filename=original,
            file_ext=extension,
            file_size=len(data),
            file_hash=file_hash,
            canonical_file_id=canonical_file_id or "",
            storage_relpath=f"{user['id']}/{path.name}",
            sheets=sheet_names,
            columns_by_sheet=cols_by_sheet,
        )
        _invalidate_schema_cache(ws, source_id=_file_source_id(path.name))
        return {
            "filename": path.name,
            "source_id": _file_source_id(path.name),
            "sheets": sheet_keys,
            "snapshot_reused": True,
        }

    try:
        sheets = ExcelConnector(path).load_all()
    except Exception:
        path.unlink(missing_ok=True)
        raise HTTPException(422, "Unable to read the spreadsheet. Check its file format.")
    with ws.state_lock:
        ws.file_hashes[path.name] = file_hash
        ws.lazy_file_sheets.pop(path.name, None)
        ws.sheets.update(sheets)
        ws.agent = None
    reg_sheets: list[str] = []
    reg_cols: dict[str, list[str]] = {}
    for skey, df in sheets.items():
        attrs = getattr(df, "attrs", None) or {}
        sname = str(attrs.get("source_sheet") or (skey.split("::", 1)[1] if "::" in skey else skey))
        reg_sheets.append(sname)
        reg_cols[sname] = [str(c) for c in list(df.columns)]
    ENTERPRISE_AUTH.register_file_resource(
        org_id=org_id,
        owner_user_id=user["id"],
        filename=path.name,
        original_filename=original,
        file_ext=extension,
        file_size=len(data),
        file_hash=file_hash,
        canonical_file_id=canonical_file_id or "",
        storage_relpath=f"{user['id']}/{path.name}",
        sheets=reg_sheets,
        columns_by_sheet=reg_cols,
    )
    _invalidate_schema_cache(ws, source_id=_file_source_id(path.name))
    return {"filename": path.name, "source_id": _file_source_id(path.name), "sheets": list(sheets), "snapshot_reused": False}


@app.delete("/api/files/{filename}")
def file_delete(filename: str, user: dict = Depends(_current_user)):
    if Path(filename).name != filename or "/" in filename or "\\" in filename or "\x00" in filename:
        raise HTTPException(400, "Invalid filename.")
    directory = (UPLOAD_ROOT / str(user["id"])).resolve()
    path = (directory / filename).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise HTTPException(404, "File not found.")
    # If this employee's access was revoked, removing the entry from their own Atlas UI
    # must NOT delete or deactivate the organization's shared file resource or snapshots.
    is_revoked = not ENTERPRISE_AUTH.authorize_file_resource(user["id"], filename, "read_file").allowed
    if not is_revoked:
        path.unlink()
        ENTERPRISE_AUTH.deactivate_file_resource(user["id"], filename)
    else:
        path.unlink()
    # Delete ONLY this employee's schema instance; shared immutable file snapshots remain intact.
    SCHEMA_CATALOG.instances.delete_employee_instances(user["id"], datasource_id=_file_source_id(filename))
    ws = workspace(user["id"])
    with ws.state_lock:
        ws.file_hashes.pop(filename, None)
        ws.lazy_file_sheets.pop(filename, None)
        ws.sheets = {}
        _restore_sheets(ws, user["id"])
        ws.agent = None
    _invalidate_schema_cache(ws, source_id=_file_source_id(filename))
    return {"ok": True}


@app.get("/api/chats")
def chats_list(user: dict = Depends(_current_user)):
    return _user_chat_list(user["id"])


@app.post("/api/chats")
def chat_create(user: dict = Depends(_current_user)):
    chat_id = CHATS.create_chat("New conversation", user["id"])
    return {"id": chat_id, "title": "New conversation"}


@app.get("/api/chats/{chat_id}")
def chat_get(chat_id: int, user: dict = Depends(_current_user)):
    messages = _chat_messages(chat_id, user)
    ws = workspace(user["id"])
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    from agent.dashboard.orchestrator import DashboardOrchestrator
    hydrator = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS)
    serialized = []
    for idx, msg in enumerate(messages):
        raw_result = msg.get("result")
        if isinstance(raw_result, dict) and isinstance(raw_result.get("dashboard"), dict):
            dash_id = raw_result["dashboard"].get("dashboard_id")
            if dash_id:
                try:
                    persisted_dash = DASHBOARDS.get_dashboard(str(dash_id), user["id"])
                    hydrated_dash = hydrator.hydrate_dashboard(persisted_dash, user["id"], schema=cached_schema)
                    raw_result = {**raw_result, "dashboard": hydrated_dash}
                except (DashboardAccessError, DashboardNotFoundError):
                    raw_result = {k: v for k, v in raw_result.items() if k != "dashboard"}
        pub_res = public_result(raw_result)
        if (
            idx == len(messages) - 1
            and msg.get("role") == "assistant"
            and isinstance(pub_res, dict)
            and not pub_res.get("follow_up_suggestions")
            and isinstance(raw_result, dict)
            and not raw_result.get("error")
        ):
            prev_user_q = next(
                (str(m.get("content", "")) for m in reversed(messages[:idx]) if m.get("role") == "user"),
                "",
            )
            if prev_user_q:
                try:
                    from agent.followup_suggestions import generate_follow_up_suggestions
                    prior_hist = [
                        {"role": m["role"], "content": m["content"], "result": m.get("result")}
                        for m in messages[: max(0, idx - 1)][-8:]
                    ]
                    pub_res["follow_up_suggestions"] = generate_follow_up_suggestions(
                        prev_user_q,
                        str(msg.get("content") or ""),
                        raw_result,
                        schema=cached_schema,
                        history=prior_hist,
                    )
                except Exception as exc:
                    logging.getLogger("atlas.performance").warning(
                        "chat_history_followup_generation_failed chat_id=%s error_type=%s",
                        chat_id,
                        type(exc).__name__,
                    )
        serialized.append({
            "id": msg["id"],
            "role": msg["role"],
            "content": msg["content"],
            "result": pub_res,
            "created_at": msg["created_at"],
        })
    active_source_id: str | None = None
    with ws.state_lock:
        _restore_sheets(ws, user["id"])
        for msg in reversed(messages):
            raw_sid = _extract_message_source_id(msg)
            if raw_sid:
                canonical = _canonicalize_source_id_unlocked(ws, raw_sid)
                if canonical:
                    active_source_id = canonical
                    break
    return {"id": chat_id, "messages": serialized, "active_source_id": active_source_id}


@app.patch("/api/chats/{chat_id}")
def chat_rename(chat_id: int, payload: ChatRename, user: dict = Depends(_current_user)):
    _owned_chat(chat_id, user)
    CHATS.rename_chat(chat_id, payload.title)
    return {"ok": True}


@app.delete("/api/chats/{chat_id}")
def chat_delete(chat_id: int, user: dict = Depends(_current_user)):
    _owned_chat(chat_id, user)
    CHATS.delete_chat(chat_id)
    return {"ok": True}


def _authorize_active_user(user_id: int) -> dict | None:
    profile = ENTERPRISE_AUTH.get_employee_profile(user_id)
    if profile and profile.get("access_revoked_at"):
        raise HTTPException(403, "Access has been revoked.")
    return profile


def _authorize_dashboard_sources(user_id: int, record: dict, action: str) -> None:
    """Revalidate SQL and file datasource permissions for dashboards."""
    _authorize_active_user(user_id)
    for sid in _dashboard_referenced_source_ids(record):
        if sid == "env":
            continue
        if sid.startswith("file:"):
            ENTERPRISE_AUTH.authorize_file_resource(user_id, sid[len("file:"):], action, raise_on_deny=True)
            continue
        with DBS._connect() as conn:
            row = conn.execute(
                "SELECT id, user_id, registry_id FROM database_connections WHERE id = ?",
                (str(sid),),
            ).fetchone()
        if not row:
            # Spreadsheet sheet name (not a saved SQL connection) — check file prefix if present.
            if "::" in str(sid):
                fname = str(sid).split("::", 1)[0]
                ENTERPRISE_AUTH.authorize_file_resource(user_id, fname, action, raise_on_deny=True)
            continue
        if int(row["user_id"]) == int(user_id):
            ENTERPRISE_AUTH.authorize_datasource_action(user_id, sid, action)
        elif row["registry_id"]:
            decision = ENTERPRISE_AUTH.authorize_registry_database(user_id, str(row["registry_id"]), action)
            if not decision.allowed:
                raise DatabaseAuthorizationError("You don't have permission to access this database.")


def _resolve_enterprise_sql_schema(
    user_id: int,
    connection_id: str,
    connector: Any,
    decision: Any,
    *,
    refresh: bool = False,
) -> tuple[dict, dict]:
    """Resolve an enterprise SQL schema through immutable snapshots + permission projection + private overlay."""
    from metadata.schema_inspector import compact_schema, invalidate_cached_sql_schema
    if refresh:
        invalidate_cached_sql_schema(connector)
    raw_schema = inspect_sql_database_cached(connector, sample_size=0)
    db_schema = compact_schema(raw_schema)
    engine = getattr(connector, "engine", None)
    actual_dialect = (getattr(getattr(engine, "dialect", None), "name", None) or getattr(connector, "dialect", None))
    if actual_dialect:
        db_schema["dialect"] = str(actual_dialect).lower()
    db_schema["host"] = getattr(connector, "host", None)
    db_schema["port"] = getattr(connector, "port", None)
    db_schema["parameter_style"] = getattr(connector, "parameter_style", "named")

    res = SCHEMA_CATALOG.resolve_or_build_schema(
        org_id=decision.org_id or f"user_{user_id}",
        user_id=user_id,
        datasource_id=connection_id,
        canonical_db_id=decision.canonical_db_id or "",
        verified_identity=bool(decision.verified_identity),
        physical_schema=db_schema,
        restrictions=decision.restrictions,
        force_rebuild=refresh,
    )
    materialized = dict(res["schema"])
    if decision.org_id:
        materialized["_org_id"] = decision.org_id
    if decision.canonical_db_id:
        materialized["_canonical_db_id"] = decision.canonical_db_id
    full_schema = {"sql": {"databases": {connection_id: materialized}}, "excel": {}}
    return full_schema, res


def _resolve_enterprise_file_schema(
    user_id: int,
    ws: Workspace,
    filename: str,
    *,
    refresh: bool = False,
) -> tuple[dict, dict]:
    """Resolve an Excel/CSV schema via pre-parse immutable snapshot reuse or parallel sheet builder."""
    from metadata.schema_catalog import (
        build_file_physical_schema,
        materialize_file_schema_for_workspace,
    )
    from security.endpoint_guard import (
        FILE_PARSER_VERSION,
        compute_canonical_file_id,
        compute_file_content_hash,
    )

    user_dir = (UPLOAD_ROOT / str(user_id)).resolve()
    local_path = (user_dir / filename).resolve()
    if not local_path.is_relative_to(user_dir) or not local_path.is_file():
        raise KeyError("The selected file is no longer available.")

    ext = local_path.suffix.lower()
    org_id = _resolve_user_org_id(user_id)
    with ws.state_lock:
        file_hash = ws.file_hashes.get(filename)
    if not file_hash:
        file_hash = compute_file_content_hash(local_path.read_bytes())
        with ws.state_lock:
            ws.file_hashes[filename] = file_hash

    canonical_file_id, verified = compute_canonical_file_id(
        org_id, ext, file_hash, parser_version=FILE_PARSER_VERSION
    )
    source_id = _file_source_id(filename)

    def _build_physical_on_miss() -> dict[str, Any]:
        loaded = _ensure_file_loaded(ws, user_id, filename)
        sheets_by_sheet: dict[str, Any] = {}
        for skey, df in loaded.items():
            attrs = getattr(df, "attrs", None) or {}
            sname = str(attrs.get("source_sheet") or (skey.split("::", 1)[1] if "::" in skey else skey))
            sheets_by_sheet[sname] = df
        return build_file_physical_schema(
            sheets_by_sheet,
            file_ext=ext,
            file_hash=file_hash,
            parser_version=FILE_PARSER_VERSION,
        )

    res = SCHEMA_CATALOG.resolve_or_build_file_schema(
        org_id=org_id,
        user_id=user_id,
        datasource_id=source_id,
        canonical_file_id=canonical_file_id,
        verified_identity=verified,
        file_ext=ext,
        file_hash=file_hash,
        parser_version=FILE_PARSER_VERSION,
        physical_schema_fn=_build_physical_on_miss,
        force_rebuild=refresh,
    )
    with ws.state_lock:
        local_sheets = {k: df for k, df in ws.sheets.items() if _sheet_file_name(k, df) == filename}
    full_schema = materialize_file_schema_for_workspace(
        res["schema"],
        filename=filename,
        local_file_path=local_path,
        local_sheets=local_sheets,
    )
    return full_schema, res


@app.get("/api/schema")
async def schema_get(
    refresh: bool = False,
    source_id: str | None = Query(default=None, max_length=256),
    user: dict = Depends(_current_user),
):
    _authorize_active_user(user["id"])
    ws = workspace(user["id"])
    requested_source = str(source_id or "").strip() or None

    # Scoped single-datasource path: strictly isolates discovery, caching, and refresh
    # to the selected datasource without ever merging schemas from other sources.
    if requested_source and requested_source != "all":
        if requested_source.startswith("file:"):
            try:
                ENTERPRISE_AUTH.authorize_file_resource(
                    user["id"], requested_source[len("file:"):], "read_file", raise_on_deny=True
                )
            except DatabaseAuthorizationError as exc:
                raise HTTPException(403, str(exc)) from exc
        _restore_sheets(ws, user["id"])
        with ws.state_lock:
            try:
                canonical_id, label, kind, category, _, _ = _resolve_source_scope_unlocked(ws, requested_source)
            except KeyError as exc:
                raise HTTPException(404, str(exc)) from exc
        auth_decision = None
        if category == "sql" and canonical_id != "env":
            try:
                auth_decision = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], canonical_id, "read_schema")
            except DatabaseAuthorizationError as exc:
                raise HTTPException(403, str(exc)) from exc
        elif category == "file" and canonical_id.startswith("file:"):
            try:
                auth_decision = ENTERPRISE_AUTH.authorize_file_resource(
                    user["id"], canonical_id[len("file:"):], "read_file", raise_on_deny=True
                )
            except DatabaseAuthorizationError as exc:
                raise HTTPException(403, str(exc)) from exc
        with ws.state_lock:
            if not refresh and canonical_id in ws.cached_schemas and canonical_id not in ws.dirty_sources:
                return ws.cached_schemas[canonical_id]

        def run_scoped():
            with ws.schema_lock:
                _restore_sheets(ws, user["id"])
                with ws.state_lock:
                    try:
                        c_id, c_label, c_kind, c_cat, scoped_conns, scoped_sheets = _resolve_source_scope_unlocked(ws, requested_source)
                    except KeyError as exc:
                        raise HTTPException(404, str(exc)) from exc
                    if not refresh and c_id in ws.cached_schemas and c_id not in ws.dirty_sources:
                        return ws.cached_schemas[c_id]

                ws.schema_progress = {
                    "status": "running",
                    "component": "schema",
                    "detail": f"Inspecting schema for {c_label}...",
                }
                selection = _sync_workspace_provider(ws)
                schema_agent = DataAgent(
                    sql_connectors=dict(scoped_conns),
                    excel_sources=dict(scoped_sheets),
                    llm_provider=selection["provider"],
                    sql_model=selection["model"],
                    authorization_context=ws.authorization_context,
                    knowledge_store=KNOWLEDGE,
                )

                def on_progress(component, phase, detail):
                    ws.schema_progress = {
                        "status": "running",
                        "component": component,
                        "phase": phase,
                        "detail": detail,
                    }

                schema_agent.activity_callback = on_progress
                try:
                    reuse_meta = None
                    if (
                        c_cat == "sql"
                        and auth_decision is not None
                        and auth_decision.org_id
                        and auth_decision.canonical_db_id
                        and c_id in scoped_conns
                    ):
                        schema, cat_meta = _resolve_enterprise_sql_schema(
                            user["id"], c_id, scoped_conns[c_id], auth_decision, refresh=refresh
                        )
                        schema_agent._schema = schema
                        schema_agent._sql_generation_schema = schema
                        schema_agent._schema_updated_at = time.monotonic()
                        schema_agent._schema_enriched = True
                        schema_agent.schema_resolution_mode = (
                            "enterprise_snapshot_reused" if cat_meta.get("reused") else "enterprise_snapshot_built"
                        )
                        schema_agent.schema_understanding_status = {c_id: "ready"}
                        reuse_meta = {
                            "reused": bool(cat_meta.get("reused")),
                            "snapshot_id": cat_meta.get("snapshot_id"),
                            "snapshot_version": cat_meta.get("snapshot_version"),
                            "instance_id": cat_meta.get("instance_id"),
                            "cache_decision": cat_meta.get("cache_decision"),
                            "model_calls": int(cat_meta.get("model_calls") or 0),
                            "table_builder_invocations": int(cat_meta.get("table_builder_invocations") or 0),
                        }
                    elif c_cat == "file" and c_id.startswith("file:"):
                        fname = c_id[len("file:"):]
                        schema, cat_meta = _resolve_enterprise_file_schema(
                            user["id"], ws, fname, refresh=refresh
                        )
                        schema_agent._schema = schema
                        schema_agent._sql_generation_schema = schema
                        schema_agent._schema_updated_at = time.monotonic()
                        schema_agent._schema_enriched = True
                        schema_agent.schema_resolution_mode = (
                            "enterprise_file_snapshot_reused" if cat_meta.get("reused") else "enterprise_file_snapshot_built"
                        )
                        schema_agent.schema_understanding_status = {
                            k: "ready" for k in (schema.get("excel") or {})
                        }
                        reuse_meta = {
                            "reused": bool(cat_meta.get("reused")),
                            "pre_parse_hit": bool(cat_meta.get("pre_parse_hit")),
                            "snapshot_id": cat_meta.get("snapshot_id"),
                            "snapshot_version": cat_meta.get("snapshot_version"),
                            "instance_id": cat_meta.get("instance_id"),
                            "cache_decision": cat_meta.get("cache_decision"),
                            "parse_invocations": int(cat_meta.get("parse_invocations") or 0),
                            "model_calls": int(cat_meta.get("model_calls") or 0),
                            "table_builder_invocations": int(cat_meta.get("table_builder_invocations") or 0),
                        }
                    else:
                        schema = (
                            schema_agent.refresh_schema()
                            if refresh
                            else schema_agent.build_schema_context()
                        )
                    safe_schema_errors = {
                        str(sid): sanitize_user_message(err_msg, SAFE_MESSAGES["SCHEMA_ERROR"])
                        for sid, err_msg in (schema_agent.schema_errors or {}).items()
                    }
                    result = {
                        "source_id": c_id,
                        "source_label": c_label,
                        "source_kind": c_kind,
                        "schema": public_schema(schema),
                        "status": dict(schema_agent.schema_understanding_status or {}),
                        "errors": safe_schema_errors,
                    }
                    if reuse_meta is not None:
                        result["reuse"] = reuse_meta
                    import copy as _copy
                    with ws.state_lock:
                        ws.cached_schemas[c_id] = result
                        ws.dirty_sources.discard(c_id)
                        ws.source_agent_schemas[c_id] = {
                            "_schema": _copy.deepcopy(schema_agent._schema),
                            "_sql_generation_schema": _copy.deepcopy(schema_agent._sql_generation_schema),
                            "_schema_updated_at": schema_agent._schema_updated_at,
                            "_schema_enriched": schema_agent._schema_enriched,
                            "schema_resolution_mode": schema_agent.schema_resolution_mode,
                        }
                    ws.schema_progress = {
                        "status": "completed",
                        "component": "schema",
                        "detail": "Schema is ready",
                    }
                    return result
                except Exception:
                    ws.schema_progress = {
                        "status": "error",
                        "component": "schema",
                        "detail": "Schema building failed",
                    }
                    raise
                finally:
                    schema_agent.activity_callback = None

        return await asyncio.to_thread(run_scoped)

    # Legacy unscoped path (backward compatibility for callers omitting source_id).
    # Revalidate live SQL datasource permissions BEFORE serving any cached schema.
    with ws.state_lock:
        connected_sql_ids = list(ws.connectors.keys())
    for cid in connected_sql_ids:
        if cid == "env":
            continue
        try:
            ENTERPRISE_AUTH.authorize_datasource_action(user["id"], cid, "read_schema")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
    if not refresh:
        with ws.state_lock:
            if ws.cached_schema is not None and not ws.schema_dirty:
                return ws.cached_schema

    def run():
        # Serialize only against other schema operations (never against ws.lock / chat queries).
        with ws.schema_lock:
            if not refresh:
                with ws.state_lock:
                    if ws.cached_schema is not None and not ws.schema_dirty:
                        return ws.cached_schema

            ws.schema_progress = {
                "status": "running",
                "component": "schema",
                "detail": "Starting schema inspection...",
            }

            _restore_sheets(ws, user["id"])
            with ws.active_lock:
                chat_running = bool(ws.active_requests)

            # When a chat query is actively running, inspect schema via an isolated
            # DataAgent snapshot so we never mutate or contend with the running chat
            # agent's activity_callback or execution state.
            if chat_running:
                selection = _sync_workspace_provider(ws)
                with ws.state_lock:
                    schema_agent = DataAgent(
                        sql_connectors=dict(ws.connectors),
                        excel_sources=dict(ws.sheets),
                        llm_provider=selection["provider"],
                        sql_model=selection["model"],
                        authorization_context=ws.authorization_context,
                        knowledge_store=KNOWLEDGE,
                    )
            else:
                schema_agent = agent_for(ws)

            def on_progress(component, phase, detail):
                ws.schema_progress = {
                    "status": "running",
                    "component": component,
                    "phase": phase,
                    "detail": detail,
                }

            schema_agent.activity_callback = on_progress

            try:
                # Resolve authorized SQL datasources via EnterpriseSchemaService so even unscoped
                # /api/schema requests reuse organization-scoped immutable snapshots!
                sql_decisions: dict[str, Any] = {}
                with ws.state_lock:
                    sql_conns_copy = dict(ws.connectors)
                    sheets_copy = dict(ws.sheets)
                    lazy_files_copy = dict(ws.lazy_file_sheets)
                for cid in sql_conns_copy:
                    if cid != "env":
                        sql_decisions[cid] = ENTERPRISE_AUTH.authorize_datasource_action(
                            user["id"], cid, "read_schema"
                        )

                enterprise_sql_dbs: dict[str, Any] = {}
                enterprise_excel_sheets: dict[str, Any] = {}
                enterprise_reuse: dict[str, Any] = {}
                remaining_sql_conns: dict[str, Any] = {}
                for cid, conn in sql_conns_copy.items():
                    dec = sql_decisions.get(cid)
                    if dec is not None and dec.org_id and dec.canonical_db_id:
                        ent_schema, cat_meta = _resolve_enterprise_sql_schema(
                            user["id"], cid, conn, dec, refresh=refresh
                        )
                        db_entry = ((ent_schema.get("sql") or {}).get("databases") or {}).get(cid)
                        if db_entry is not None:
                            enterprise_sql_dbs[cid] = db_entry
                            enterprise_reuse[cid] = {
                                "reused": bool(cat_meta.get("reused")),
                                "snapshot_id": cat_meta.get("snapshot_id"),
                                "snapshot_version": cat_meta.get("snapshot_version"),
                                "instance_id": cat_meta.get("instance_id"),
                                "cache_decision": cat_meta.get("cache_decision"),
                                "model_calls": int(cat_meta.get("model_calls") or 0),
                                "table_builder_invocations": int(cat_meta.get("table_builder_invocations") or 0),
                            }
                    else:
                        remaining_sql_conns[cid] = conn

                # Resolve uploaded Excel/CSV files via EnterpriseSchemaService as well
                file_names_present: list[str] = []
                for skey, df in sheets_copy.items():
                    fn = _sheet_file_name(skey, df)
                    if fn not in file_names_present:
                        file_names_present.append(fn)
                for fn in lazy_files_copy:
                    if fn not in file_names_present:
                        file_names_present.append(fn)
                remaining_sheets: dict[str, Any] = {}
                for fn in file_names_present:
                    try:
                        f_schema, f_meta = _resolve_enterprise_file_schema(user["id"], ws, fn, refresh=refresh)
                        enterprise_excel_sheets.update(f_schema.get("excel") or {})
                        enterprise_reuse[_file_source_id(fn)] = {
                            "reused": bool(f_meta.get("reused")),
                            "pre_parse_hit": bool(f_meta.get("pre_parse_hit")),
                            "snapshot_id": f_meta.get("snapshot_id"),
                            "snapshot_version": f_meta.get("snapshot_version"),
                            "instance_id": f_meta.get("instance_id"),
                            "cache_decision": f_meta.get("cache_decision"),
                            "parse_invocations": int(f_meta.get("parse_invocations") or 0),
                            "model_calls": int(f_meta.get("model_calls") or 0),
                            "table_builder_invocations": int(f_meta.get("table_builder_invocations") or 0),
                        }
                    except KeyError:
                        for skey, df in sheets_copy.items():
                            if _sheet_file_name(skey, df) == fn:
                                remaining_sheets[skey] = df

                if (enterprise_sql_dbs or enterprise_excel_sheets) and not remaining_sql_conns and not remaining_sheets:
                    schema = {"sql": {"databases": enterprise_sql_dbs}, "excel": enterprise_excel_sheets}
                    schema_agent._schema = schema
                    schema_agent._sql_generation_schema = schema
                    schema_agent._schema_updated_at = time.monotonic()
                    schema_agent._schema_enriched = True
                    schema_agent.schema_understanding_status = {
                        **{cid: "ready" for cid in enterprise_sql_dbs},
                        **{skey: "ready" for skey in enterprise_excel_sheets},
                    }
                else:
                    if enterprise_sql_dbs or enterprise_excel_sheets:
                        # Build only remaining non-enterprise SQL/Excel sources, then merge enterprise snapshots
                        schema_agent.sql_connectors = remaining_sql_conns
                        schema_agent.excel_sources = remaining_sheets
                        schema = (
                            schema_agent.refresh_schema()
                            if refresh
                            else schema_agent.build_schema_context()
                        )
                        schema.setdefault("sql", {}).setdefault("databases", {}).update(enterprise_sql_dbs)
                        schema.setdefault("excel", {}).update(enterprise_excel_sheets)
                        schema_agent.sql_connectors = sql_conns_copy
                        schema_agent.excel_sources = sheets_copy
                        for cid in enterprise_sql_dbs:
                            schema_agent.schema_understanding_status[cid] = "ready"
                        for skey in enterprise_excel_sheets:
                            schema_agent.schema_understanding_status[skey] = "ready"
                    else:
                        schema = (
                            schema_agent.refresh_schema()
                            if refresh
                            else schema_agent.build_schema_context()
                        )

                safe_schema_errors = {
                    str(source_id): sanitize_user_message(err_msg, SAFE_MESSAGES["SCHEMA_ERROR"])
                    for source_id, err_msg in (schema_agent.schema_errors or {}).items()
                }
                result = {
                    "schema": public_schema(schema),
                    "status": dict(schema_agent.schema_understanding_status or {}),
                    "errors": safe_schema_errors,
                }
                if enterprise_reuse:
                    result["reuse"] = enterprise_reuse

                with ws.state_lock:
                    ws.cached_schema = result
                    ws.schema_dirty = False

                ws.schema_progress = {
                    "status": "completed",
                    "component": "schema",
                    "detail": "Schema is ready",
                }

                return result

            except Exception:
                ws.schema_progress = {
                    "status": "error",
                    "component": "schema",
                    "detail": "Schema building failed",
                }
                raise

            finally:
                schema_agent.activity_callback = None

    return await asyncio.to_thread(run)


@app.get("/api/schema/progress")
async def schema_progress_get(
    user: dict = Depends(_current_user),
):
    ws = workspace(user["id"])
    return dict(ws.schema_progress)


@app.get("/api/schema/layout")
def schema_layout_get(
    scope_key: str = Query(default="all", min_length=1, max_length=180),
    user: dict = Depends(_current_user),
):
    saved = DASHBOARDS.get_schema_layout(user["id"], scope_key)
    return saved or {"scope_key": scope_key, "positions": {}}


@app.put("/api/schema/layout")
def schema_layout_put(
    payload: SchemaLayoutInput,
    user: dict = Depends(_current_user),
):
    # Strictly sanitize coordinates to finite numbers; never touches database schema metadata.
    clean_positions: dict[str, dict[str, float]] = {}
    for node_id, pos in list(payload.positions.items())[:1000]:
        if isinstance(pos, dict) and isinstance(pos.get("x"), (int, float)) and isinstance(pos.get("y"), (int, float)):
            x, y = float(pos["x"]), float(pos["y"])
            if abs(x) < 1e7 and abs(y) < 1e7:
                clean_positions[str(node_id)[:240]] = {"x": round(x, 2), "y": round(y, 2)}
    clean_viewport = None
    if isinstance(payload.viewport, dict):
        vx, vy, vz = payload.viewport.get("x"), payload.viewport.get("y"), payload.viewport.get("zoom")
        if all(isinstance(v, (int, float)) for v in (vx, vy, vz)):
            clean_viewport = {"x": round(float(vx), 2), "y": round(float(vy), 2), "zoom": max(0.1, min(4.0, round(float(vz), 4)))}
    saved = DASHBOARDS.save_schema_layout(
        user["id"],
        payload.scope_key,
        {
            "scope_key": payload.scope_key,
            "layout_version": int(payload.layout_version),
            "positions": clean_positions,
            "viewport": clean_viewport,
            "left_open": bool(payload.left_open),
            "right_open": bool(payload.right_open),
            "view_mode": payload.view_mode,
            "hidden_ids": [str(i)[:240] for i in payload.hidden_ids[:2000]],
            "collapsed_ids": [str(i)[:240] for i in payload.collapsed_ids[:2000]],
        },
    )
    return saved

@app.get("/api/chat/status")
def chat_status(
    request_id: str | None = Query(default=None),
    chat_id: int | None = Query(default=None),
    user: dict = Depends(_current_user),
):
    """Inspect active or recently completed chat query jobs without re-executing."""
    ws = workspace(user["id"])
    with ws.active_lock:
        if request_id:
            job = ws.active_jobs.get(str(request_id))
            return {"job": dict(job) if job else None}
        jobs = [dict(j) for j in ws.active_jobs.values()]
    if chat_id is not None:
        jobs = [j for j in jobs if j.get("chat_id") == chat_id]
    active = [j for j in jobs if j.get("status") == "running"]
    return {"active": active, "jobs": jobs[-10:]}


@app.post("/api/chat/stop")
def chat_stop(payload: StopInput, user: dict = Depends(_current_user)):
    """Stop only the requesting user's matching active chat request."""
    ws = workspace(user["id"])
    with ws.active_lock:
        event = ws.active_requests.get(str(payload.request_id))
        job = ws.active_jobs.get(str(payload.request_id))
        if event is not None and job is not None and job.get("status") == "running":
            job["status"] = "cancelling"
            job["updated_at"] = time.time()
    if event is not None:
        event.set()
        try:
            from agent.inference.rust_transport import is_rust_transport_enabled, get_rust_transport
            if is_rust_transport_enabled():
                get_rust_transport().cancel_for_parent(str(payload.request_id))
        except Exception:
            pass
    return {"ok": True, "stopped": event is not None}


@app.post("/api/chat/ask")
async def chat_ask(payload: ChatInput, request: Request, user: dict = Depends(_current_user)):
    """SSE events: progress, answer, error. The model and SQL always run locally.

    A stream closes after the answer. The React client reads it incrementally.
    Ordinary client disconnects (e.g. page navigation) do NOT cancel the running
    analysis; only explicit POST /api/chat/stop or server deadline expiry cancels it.
    """
    response_started = time.perf_counter()
    correlation_id = getattr(request.state, "correlation_id", None) or new_correlation_id("req")
    _authorize_active_user(user["id"])
    if payload.chat_id is not None:
        _owned_chat(payload.chat_id, user)
    ws = workspace(user["id"])
    user_id = user["id"]
    # Synchronous pre-flight permission check for direct API calls so revoked/unauthorized
    # SQL execution requests are rejected immediately with HTTP 403 before starting a stream.
    explicit_req_sid = str(payload.source_id or "").strip()
    if explicit_req_sid and explicit_req_sid not in {"all", "env"} and not explicit_req_sid.startswith("file:"):
        with ws.state_lock:
            is_sql_sid = explicit_req_sid in ws.connectors
        if is_sql_sid:
            try:
                ENTERPRISE_AUTH.authorize_datasource_action(user_id, explicit_req_sid, "execute_query")
            except DatabaseAuthorizationError as exc:
                raise HTTPException(403, str(exc)) from exc
    else:
        with ws.state_lock:
            connected_sql_ids = [cid for cid in ws.connectors.keys() if cid != "env"]
        if connected_sql_ids and not ws.sheets:
            for cid in connected_sql_ids:
                try:
                    ENTERPRISE_AUTH.authorize_datasource_action(user_id, cid, "execute_query")
                except DatabaseAuthorizationError as exc:
                    raise HTTPException(403, str(exc)) from exc
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    request_id = str(payload.request_id or uuid4())
    cancel_event = threading.Event()
    request_budget = ExecutionBudget.configured()
    request_budget.request_id = request_id
    now_ts = time.time()
    with ws.active_lock:
        if request_id in ws.active_requests:
            raise HTTPException(409, "This request is already running.")
        ws.active_requests[request_id] = cancel_event
        ws.active_jobs[request_id] = {
            "request_id": request_id,
            "chat_id": payload.chat_id,
            "status": "running",
            "started_at": now_ts,
            "updated_at": now_ts,
            "progress": None,
            "message_id": None,
        }
        # Keep recent job history bounded
        if len(ws.active_jobs) > 25:
            completed_keys = [
                k for k, v in ws.active_jobs.items()
                if k != request_id and v.get("status") != "running"
            ]
            for old_key in completed_keys[: max(0, len(ws.active_jobs) - 25)]:
                ws.active_jobs.pop(old_key, None)

    def _update_job(**fields: Any) -> None:
        with ws.active_lock:
            job = ws.active_jobs.get(request_id)
            if job is not None:
                job.update(fields)
                job["updated_at"] = time.time()

    def send(event: str, data: dict):
        if event == "progress":
            if data.get("component") == "dashboard" and data.get("detail"):
                _update_job(progress=str(data["detail"]))
        elif event == "answer":
            _update_job(
                status="completed",
                chat_id=data.get("chat_id"),
                message_id=data.get("message_id"),
            )
        elif event == "error":
            _update_job(
                status="error",
                chat_id=data.get("chat_id"),
            )
        elif event == "cancelled":
            _update_job(status="cancelled")
        if event == "answer":
            with request_budget.stage("result_serialization"):
                encoded = json.dumps(data, default=str)
        else:
            encoded = json.dumps(data, default=str)
        if not loop.is_closed():
            loop.call_soon_threadsafe(queue.put_nowait, (event, encoded))

    def execute():
        perf_log = logging.getLogger("atlas.performance")
        from agent.gemini_qwen_pipeline import active_answer_stream, active_table_stream, active_text_done
        budget_token = active_budget.set(request_budget)
        stream_token = active_answer_stream.set(lambda delta: send("token", {"delta": delta}) if delta else None)
        text_done_token = active_text_done.set(lambda: send("text_done", {}))
        table_token = active_table_stream.set(lambda payload: send("table", payload) if isinstance(payload, dict) else None)
        perf_log.info(
            "[ATLAS][REQ:%s][REQUEST_RECEIVED] correlation_id=%s chat_id=%s question_chars=%d",
            request_id,
            correlation_id,
            payload.chat_id,
            len(payload.question),
        )
        final_state = "failed"
        try:
            with cancellation_scope(cancel_event):
                check_cancelled()
                _restore_sheets(ws, user_id)
                check_cancelled()
                with ws.state_lock:
                    has_sources = bool(ws.connectors or ws.sheets or ws.lazy_file_sheets)
                if not has_sources:
                    send("error", {
                        "message": "Connect a database or upload a file to ask questions.",
                        "code": "NO_DATASOURCE",
                        "correlation_id": correlation_id,
                    })
                    return
                chat_id = payload.chat_id or CHATS.create_chat(payload.question[:80], user_id)
                _update_job(chat_id=chat_id)
                with budgeted_lock(ws.chat_lock(chat_id), request_budget):
                    check_cancelled()
                    t_ctx = time.perf_counter()
                    if payload.chat_id is not None:
                        current = CHATS.get_messages(chat_id, user_id)
                        history = [{"role": m["role"], "content": m["content"],
                                    "result": m.get("result"), "plan": m.get("plan")} for m in current[-8:]]
                        if not current:
                            CHATS.rename_chat(chat_id, payload.question[:80])
                    else:
                        history = []
                    perf_log.info(
                        "[ATLAS][REQ:%s][CONVERSATION_CONTEXT_RETRIEVAL] %.3fs correlation_id=%s chat_id=%s history_messages=%d",
                        request_id,
                        time.perf_counter() - t_ctx,
                        correlation_id,
                        chat_id,
                        len(history),
                    )
                    check_cancelled()
                    # Resolve a single authoritative datasource for this request so schemas
                    # are never merged across independent databases or spreadsheets.
                    explicit_source = str(payload.source_id or "").strip()
                    if explicit_source == "all":
                        explicit_source = ""
                    active_chat_dash = DASHBOARDS.get_latest_for_chat(chat_id, user_id)
                    available_dashes = DASHBOARDS.list_dashboards(user_id)

                    resolved_source_id: str | None = None
                    resolved_source_label: str | None = None
                    resolved_source_kind: str | None = None
                    resolved_source_category: str | None = None
                    with ws.state_lock:
                        if explicit_source:
                            try:
                                (
                                    resolved_source_id,
                                    resolved_source_label,
                                    resolved_source_kind,
                                    resolved_source_category,
                                    _,
                                    _,
                                ) = _resolve_source_scope_unlocked(ws, explicit_source)
                            except KeyError:
                                send("error", {
                                    "chat_id": chat_id,
                                    "message": "The selected data source is no longer connected. Please choose an active data source.",
                                    "code": "SOURCE_NOT_CONNECTED",
                                    "correlation_id": correlation_id,
                                })
                                return
                        else:
                            # 1. Preserve this conversation's prior datasource across follow-up turns
                            for prior_msg in reversed(history):
                                prior_sid = _extract_message_source_id(prior_msg)
                                if prior_sid:
                                    canonical_prior = _canonicalize_source_id_unlocked(ws, prior_sid)
                                    if canonical_prior:
                                        (
                                            resolved_source_id,
                                            resolved_source_label,
                                            resolved_source_kind,
                                            resolved_source_category,
                                            _,
                                            _,
                                        ) = _resolve_source_scope_unlocked(ws, canonical_prior)
                                        break
                            # 2. If asking about a dashboard, use its connected datasource
                            if resolved_source_id is None and isinstance(active_chat_dash, dict):
                                for dash_sid in _dashboard_referenced_source_ids(active_chat_dash):
                                    canonical_dash = _canonicalize_source_id_unlocked(ws, dash_sid)
                                    if canonical_dash:
                                        (
                                            resolved_source_id,
                                            resolved_source_label,
                                            resolved_source_kind,
                                            resolved_source_category,
                                            _,
                                            _,
                                        ) = _resolve_source_scope_unlocked(ws, canonical_dash)
                                        break
                            # 3. Deterministically select a single active datasource (never merge multiple)
                            if resolved_source_id is None:
                                all_sources = _workspace_sources_unlocked(ws)
                                if all_sources:
                                    first_sid = all_sources[0]["id"]
                                    (
                                        resolved_source_id,
                                        resolved_source_label,
                                        resolved_source_kind,
                                        resolved_source_category,
                                        _,
                                        _,
                                    ) = _resolve_source_scope_unlocked(ws, first_sid)

                    # When the user switches datasources inside a conversation, exclude prior
                    # turns tied to a different datasource so stale SQL/schema context never leaks.
                    scoped_history = []
                    if resolved_source_id:
                        with ws.state_lock:
                            for idx_h, msg_h in enumerate(history):
                                msg_sid = _extract_message_source_id(msg_h)
                                if msg_sid:
                                    canon_msg_sid = _canonicalize_source_id_unlocked(ws, msg_sid) or msg_sid
                                    if canon_msg_sid != resolved_source_id:
                                        continue
                                scoped_history.append(msg_h)
                    else:
                        scoped_history = history

                    CHATS.add_message(chat_id, "user", payload.question)
                    exec_auth_decision = None
                    if resolved_source_category == "sql" and resolved_source_id and resolved_source_id != "env":
                        try:
                            exec_auth_decision = ENTERPRISE_AUTH.authorize_datasource_action(
                                user_id, resolved_source_id, "execute_query"
                            )
                        except DatabaseAuthorizationError as exc:
                            send("error", {
                                "chat_id": chat_id,
                                "message": str(exc),
                                "code": "AUTHORIZATION_DENIED",
                                "correlation_id": correlation_id,
                            })
                            return
                    file_auth_decision = None
                    if resolved_source_category == "file" and resolved_source_id and resolved_source_id.startswith("file:"):
                        fname = resolved_source_id[len("file:"):]
                        try:
                            file_auth_decision = ENTERPRISE_AUTH.authorize_file_resource(
                                user_id, fname, "execute_query", raise_on_deny=True
                            )
                        except DatabaseAuthorizationError as exc:
                            send("error", {
                                "chat_id": chat_id,
                                "message": str(exc),
                                "code": "AUTHORIZATION_DENIED",
                                "correlation_id": correlation_id,
                            })
                            return
                        _ensure_file_loaded(ws, user_id, fname)
                    agent = isolated_agent_for_request(ws, source_id=resolved_source_id)
                    if file_auth_decision is not None and file_auth_decision.restrictions and agent.excel_sources:
                        allowed_sheets = {str(s).lower() for s in (file_auth_decision.restrictions.get("allowed_sheets") or [])}
                        denied_flat = {str(c).lower() for c in (file_auth_decision.restrictions.get("denied_columns_flat") or [])}
                        denied_map = file_auth_decision.restrictions.get("denied_columns") or {}
                        filtered_excel = {}
                        for skey, df in agent.excel_sources.items():
                            attrs = getattr(df, "attrs", None) or {}
                            sname = str(attrs.get("source_sheet") or (skey.split("::", 1)[1] if "::" in skey else skey))
                            if allowed_sheets and sname.lower() not in allowed_sheets:
                                continue
                            sheet_denied = set(denied_flat) | {str(c).lower() for c in (denied_map.get(sname.lower()) or [])}
                            if sheet_denied and hasattr(df, "columns"):
                                keep_cols = [c for c in df.columns if str(c).lower() not in sheet_denied]
                                df = df[keep_cols].copy()
                                df.attrs = dict(attrs)
                            filtered_excel[skey] = df
                        agent.excel_sources = filtered_excel
                    if (
                        resolved_source_category == "file"
                        and resolved_source_id
                        and resolved_source_id.startswith("file:")
                        and getattr(agent, "_schema", None) is None
                    ):
                        try:
                            ent_file_schema, ent_file_meta = _resolve_enterprise_file_schema(
                                user_id, ws, resolved_source_id[len("file:"):], refresh=False
                            )
                            agent._schema = ent_file_schema
                            agent._sql_generation_schema = ent_file_schema
                            agent._schema_updated_at = time.monotonic()
                            agent._schema_enriched = True
                            agent.schema_resolution_mode = (
                                "enterprise_file_snapshot_reused"
                                if ent_file_meta.get("reused")
                                else "enterprise_file_snapshot_built"
                            )
                        except KeyError:
                            pass
                    if (
                        resolved_source_category == "sql"
                        and resolved_source_id
                        and exec_auth_decision is not None
                        and exec_auth_decision.org_id
                        and exec_auth_decision.canonical_db_id
                        and resolved_source_id in (agent.sql_connectors or {})
                    ):
                        ent_schema, ent_meta = _resolve_enterprise_sql_schema(
                            user_id,
                            resolved_source_id,
                            agent.sql_connectors[resolved_source_id],
                            exec_auth_decision,
                            refresh=False,
                        )
                        agent._schema = ent_schema
                        agent._sql_generation_schema = ent_schema
                        agent._schema_updated_at = time.monotonic()
                        agent._schema_enriched = True
                        agent.schema_resolution_mode = (
                            "enterprise_snapshot_reused" if ent_meta.get("reused") else "enterprise_snapshot_built"
                        )
                    agent.activity_callback = lambda component, phase, detail: send("progress", {
                        "component": component, "phase": phase, "detail": detail,
                    })
                    try:
                        plan, result, timing = agent.ask(
                            payload.question, scoped_history, analysis_scope=str(chat_id), authorization=str(user_id),
                            resume_id=payload.resume_id, mode=payload.analysis_mode,
                            chat_id=chat_id, request_id=request_id, correlation_id=correlation_id,
                            dashboard_store=DASHBOARDS, active_dashboard=active_chat_dash,
                            available_dashboards=available_dashes)
                        if isinstance(result, dict) and resolved_source_id:
                            result["source_id"] = resolved_source_id
                            if resolved_source_label:
                                result["source_label"] = resolved_source_label
                            if resolved_source_category == "file":
                                result.setdefault("source_kind", "spreadsheet")
                            elif resolved_source_category == "sql":
                                result.setdefault("source_kind", "sql")
                        if resolved_source_id and getattr(agent, "_schema", None) is not None and agent_for is _DEFAULT_AGENT_FOR:
                            import copy as _copy
                            with ws.state_lock:
                                ws.source_agent_schemas[resolved_source_id] = {
                                    "_schema": _copy.deepcopy(agent._schema),
                                    "_sql_generation_schema": _copy.deepcopy(agent._sql_generation_schema),
                                    "_schema_updated_at": agent._schema_updated_at,
                                    "_schema_enriched": agent._schema_enriched,
                                    "schema_resolution_mode": agent.schema_resolution_mode,
                                }
                        check_cancelled()
                        # Revalidate authorization before persisting or streaming results
                        # in case access was revoked while the query was already in-flight.
                        if resolved_source_category == "sql" and resolved_source_id and resolved_source_id != "env":
                            try:
                                ENTERPRISE_AUTH.authorize_datasource_action(user_id, resolved_source_id, "execute_query")
                            except DatabaseAuthorizationError as exc:
                                send("error", {
                                    "chat_id": chat_id,
                                    "message": str(exc),
                                    "code": "AUTHORIZATION_DENIED",
                                    "correlation_id": correlation_id,
                                })
                                return
                        elif resolved_source_category == "file" and resolved_source_id and resolved_source_id.startswith("file:"):
                            try:
                                ENTERPRISE_AUTH.authorize_file_resource(
                                    user_id, resolved_source_id[len("file:"):], "execute_query", raise_on_deny=True
                                )
                            except DatabaseAuthorizationError as exc:
                                send("error", {
                                    "chat_id": chat_id,
                                    "message": str(exc),
                                    "code": "AUTHORIZATION_DENIED",
                                    "correlation_id": correlation_id,
                                })
                                return
                        if result.get("error"):
                            err_obj = result.get("error") if isinstance(result.get("error"), dict) else {"message": str(result.get("error"))}
                            err_code = str(err_obj.get("code") or "QUERY_WORKFLOW_FAILED")
                            err_stage = str(err_obj.get("stage") or "")
                            err_category = str(err_obj.get("category") or "analysis")
                            raw_answer = getattr(plan, "answer", None) or err_obj.get("message") or ""
                            is_provider_err = (
                                err_stage == "model_gateway"
                                or any(k in err_code.lower() or k in err_category.lower() for k in ("model", "provider", "llm", "gateway", "auth", "nvidia", "gemini", "openai", "amd", "qwen", "rate", "timeout", "transport", "invalid_output", "backpressure"))
                            )
                            is_db_err = any(k in err_code.lower() or k in err_category.lower() for k in ("sql", "db", "database", "query"))
                            fallback_msg = (
                                SAFE_MESSAGES["AI_PROVIDER_ERROR"]
                                if is_provider_err
                                else SAFE_MESSAGES["DATABASE_ERROR"]
                                if is_db_err
                                else DEFAULT_USER_ERROR
                            )
                            safe_answer = (
                                SAFE_MESSAGES["AI_PROVIDER_ERROR"]
                                if is_provider_err
                                else sanitize_user_message(raw_answer, fallback_msg)
                            )
                            log_server_error(
                                None,
                                correlation_id=correlation_id,
                                category=err_category,
                                code=err_code,
                                stage=request_budget.current_stage,
                                provider=ws.sql_provider,
                                operation="chat_ask",
                                extra_detail=f"{raw_answer} | {err_obj}",
                            )
                            from agent.followup_suggestions import generate_recovery_follow_up_suggestions
                            recovery_category = "ai_provider" if is_provider_err else "database" if is_db_err else "internal"
                            recovery_suggestions = generate_recovery_follow_up_suggestions(
                                payload.question,
                                error_category=recovery_category,
                                has_dashboard=bool(active_chat_dash),
                            )
                            sanitized_result = {
                                **result,
                                "answer": safe_answer,
                                "description": None,
                                "follow_up_suggestions": recovery_suggestions,
                                "error": {"code": err_code, "message": safe_answer, "correlation_id": correlation_id},
                            }
                            CHATS.add_message(chat_id, "assistant", safe_answer, result=sanitized_result, plan=plan)
                            send("error", {
                                "chat_id": chat_id,
                                "message": safe_answer,
                                "result": public_result(sanitized_result),
                                "follow_up_suggestions": recovery_suggestions,
                                "code": err_code,
                                "correlation_id": correlation_id,
                            })
                            return
                        conversion = result.get("currency_conversion")
                        conversion_limits = []
                        if not conversion and not result.get("dashboard"):
                            conversion, conversion_limits = presentation_context(
                                result,
                                payload.question,
                                history,
                                target_currency=result.get("requested_display_currency"),
                            )
                        if conversion_limits:
                            result["limitations"] = list(dict.fromkeys((result.get("limitations") or []) + conversion_limits))
                        display_result = dict(result)
                        if conversion:
                            result["column_semantics"] = conversion["column_semantics"]
                            display_result["column_semantics"] = conversion["column_semantics"]
                            display_result["rows"] = result.get("display_rows") or converted_rows(result.get("rows") or [], conversion)
                            display_result["currency_conversion"] = conversion
                            result["currency_conversion"] = conversion
                            result["display_rows"] = display_result["rows"]
                        if isinstance(plan, ChatResponse):
                            # ResultInterpreter validates answer and description separately; only the
                            # direct answer belongs in the chat message above the result view.
                            answer = plan.answer
                        else:
                            answer = format_answer(display_result, payload.question)
                        if not result.get("follow_up_suggestions") and not result.get("error") and not result.get("dashboard"):
                            t_fu = time.perf_counter()
                            try:
                                from agent.followup_suggestions import generate_follow_up_suggestions
                                result["follow_up_suggestions"] = generate_follow_up_suggestions(
                                    payload.question,
                                    answer,
                                    display_result,
                                    schema=getattr(agent, "_schema", None),
                                    history=history,
                                )
                                perf_log.info(
                                    "[ATLAS][REQ:%s][FOLLOWUP_GENERATION] %.3fs correlation_id=%s status=SUCCESS count=%d",
                                    request_id,
                                    time.perf_counter() - t_fu,
                                    correlation_id,
                                    len(result.get("follow_up_suggestions") or []),
                                )
                            except Exception as fu_exc:
                                # Never let follow-up generation failure break or overwrite a successful answer.
                                result["follow_up_suggestions"] = []
                                perf_log.warning(
                                    "[ATLAS][REQ:%s][FOLLOWUP_GENERATION] %.3fs correlation_id=%s status=FAILED error_type=%s",
                                    request_id,
                                    time.perf_counter() - t_fu,
                                    correlation_id,
                                    type(fu_exc).__name__,
                                )
                        elapsed_ms = round((time.perf_counter() - response_started) * 1000)
                        result.setdefault("performance", {})["response_time_ms"] = elapsed_ms
                        # Record verified analytical usage (never schema discovery or failed auth)
                        if resolved_source_id and not result.get("error"):
                            try:
                                usage_org = _resolve_user_org_id(user_id)
                                if resolved_source_category == "sql" and exec_auth_decision is not None:
                                    res_id = exec_auth_decision.registry_id or resolved_source_id
                                    res_type = str(result.get("dialect") or resolved_source_kind or "SQL")
                                    ENTERPRISE_AUTH.record_resource_usage(
                                        org_id=exec_auth_decision.org_id or usage_org,
                                        user_id=user_id,
                                        resource_id=res_id,
                                        resource_kind="database",
                                        resource_name=resolved_source_label or resolved_source_id,
                                        resource_type=res_type,
                                        activity_type="AI Query (SQL)",
                                        detail=(payload.question or "")[:200],
                                        table_or_sheet=str(result.get("table") or ""),
                                        execution_status="success",
                                    )
                                elif resolved_source_category == "file" and resolved_source_id.startswith("file:"):
                                    fname = resolved_source_id[len("file:"):]
                                    fres = ENTERPRISE_AUTH.find_file_resource_by_name(usage_org, fname, owner_user_id=user_id)
                                    res_id = fres["id"] if fres else resolved_source_id
                                    res_name = (fres["original_filename"] if fres else None) or resolved_source_label or fname
                                    res_type = "CSV File" if fname.lower().endswith(".csv") else "Excel Workbook"
                                    ENTERPRISE_AUTH.record_resource_usage(
                                        org_id=usage_org,
                                        user_id=user_id,
                                        resource_id=res_id,
                                        resource_kind="file",
                                        resource_name=res_name,
                                        resource_type=res_type,
                                        activity_type="File Read",
                                        detail=(payload.question or "")[:200],
                                        table_or_sheet=str(result.get("sheet") or ""),
                                        execution_status="success",
                                    )
                            except Exception:
                                pass
                        check_cancelled()
                        persisted_result = result
                        if isinstance(result.get("dashboard"), dict) and result["dashboard"].get("dashboard_id"):
                            # Store compact dashboard reference in message history; live version/rows hydrate from DashboardStore + ResultStore.
                            dash_ref = {
                                "dashboard_id": result["dashboard"]["dashboard_id"],
                                "title": result["dashboard"].get("title"),
                                "version": result["dashboard"].get("version"),
                            }
                            persisted_result = {**result, "dashboard": dash_ref}
                        CHATS.add_message(chat_id, "assistant", answer, result=persisted_result, plan=plan)
                        messages = CHATS.get_messages(chat_id, user_id)
                        msg_id = messages[-1]["id"]
                        if isinstance(result.get("dashboard"), dict) and result["dashboard"].get("dashboard_id"):
                            try:
                                DASHBOARDS.link_message(str(result["dashboard"]["dashboard_id"]), user_id, chat_id, msg_id)
                            except Exception:
                                pass
                        final_state = "completed"
                        send("answer", {"chat_id": chat_id, "message_id": msg_id,
                                        "answer": answer, "result": public_result(result)})
                    except CancelledGeneration:
                        final_state = "cancelled"
                        send("cancelled", {})
                    except BudgetExceeded as exc:
                        stage = exc.stage or request_budget.failure_stage or request_budget.current_stage
                        safe_msg = sanitize_user_message(str(exc), SAFE_MESSAGES["ANALYSIS_TIMEOUT"])
                        log_server_error(
                            exc,
                            correlation_id=correlation_id,
                            category="timeout",
                            code=exc.code,
                            stage=stage,
                            provider=ws.sql_provider,
                            operation="chat_ask",
                        )
                        from agent.followup_suggestions import generate_recovery_follow_up_suggestions
                        recovery = generate_recovery_follow_up_suggestions(payload.question, error_category="timeout")
                        send("error", {
                            "chat_id": chat_id,
                            "message": safe_msg,
                            "code": exc.code,
                            "stage": stage,
                            "correlation_id": correlation_id,
                            "follow_up_suggestions": recovery,
                            "remaining_budget": request_budget.remaining if request_budget.timeout_seconds is not None else None,
                        })
                    except Exception as exc:
                        if cancel_event.is_set():
                            final_state = "cancelled"
                            send("cancelled", {})
                        else:
                            stage = request_budget.current_stage or "analysis"
                            sanitized = classify_exception(exc, correlation_id=correlation_id, stage=stage)
                            log_server_error(
                                exc,
                                correlation_id=sanitized.correlation_id,
                                category=sanitized.category,
                                code=sanitized.code,
                                stage=stage,
                                provider=getattr(exc, "provider", None) or ws.sql_provider,
                                operation="chat_ask",
                            )
                            from agent.followup_suggestions import generate_recovery_follow_up_suggestions
                            recovery = generate_recovery_follow_up_suggestions(payload.question, error_category=sanitized.category)
                            err_result = {
                                "rows": [],
                                "columns": [],
                                "row_count": 0,
                                "follow_up_suggestions": recovery,
                                "error": {"code": sanitized.code, "message": sanitized.message, "correlation_id": sanitized.correlation_id},
                            }
                            CHATS.add_message(
                                chat_id,
                                "assistant",
                                "⚠️ " + sanitized.message,
                                result=err_result,
                            )
                            send(
                                "error",
                                {
                                    "chat_id": chat_id,
                                    "message": sanitized.message,
                                    "code": sanitized.code,
                                    "correlation_id": sanitized.correlation_id,
                                    "follow_up_suggestions": recovery,
                                    "result": public_result(err_result),
                                },
                            )

                    finally:
                        agent.activity_callback = None
        except CancelledGeneration:
            final_state = "cancelled"
            send("cancelled", {})
        except BudgetExceeded as exc:
            stage = exc.stage or request_budget.failure_stage or request_budget.current_stage
            safe_msg = sanitize_user_message(str(exc), SAFE_MESSAGES["ANALYSIS_TIMEOUT"])
            log_server_error(
                exc,
                correlation_id=correlation_id,
                category="timeout",
                code=exc.code,
                stage=stage,
                provider=ws.sql_provider,
                operation="chat_ask",
            )
            from agent.followup_suggestions import generate_recovery_follow_up_suggestions
            recovery = generate_recovery_follow_up_suggestions(payload.question, error_category="timeout")
            send("error", {
                "chat_id": payload.chat_id,
                "message": safe_msg,
                "code": exc.code,
                "stage": stage,
                "correlation_id": correlation_id,
                "follow_up_suggestions": recovery,
                "remaining_budget": request_budget.remaining if request_budget.timeout_seconds is not None else None,
            })
        except Exception as exc:
            sanitized = classify_exception(exc, correlation_id=correlation_id, stage=request_budget.current_stage or "chat_worker")
            log_server_error(
                exc,
                correlation_id=sanitized.correlation_id,
                category=sanitized.category,
                code=sanitized.code,
                stage=request_budget.current_stage or "chat_worker",
                provider=getattr(exc, "provider", None) or ws.sql_provider,
                operation="chat_ask",
            )
            from agent.followup_suggestions import generate_recovery_follow_up_suggestions
            recovery = generate_recovery_follow_up_suggestions(payload.question, error_category=sanitized.category)
            send("error", {
                "chat_id": payload.chat_id,
                "message": sanitized.message,
                "code": sanitized.code,
                "correlation_id": sanitized.correlation_id,
                "follow_up_suggestions": recovery,
            })
        finally:
            perf_log.info(
                "[ATLAS][REQ:%s][RESPONSE_COMPLETION] %.3fs correlation_id=%s state=%s",
                request_id,
                time.perf_counter() - response_started,
                correlation_id,
                final_state,
            )
            active_table_stream.reset(table_token)
            active_text_done.reset(text_done_token)
            active_answer_stream.reset(stream_token)
            active_budget.reset(budget_token)
            with ws.active_lock:
                ws.active_requests.pop(request_id, None)
            send("end", {})

    task = asyncio.create_task(asyncio.to_thread(execute))

    async def events():
        try:
            while True:
                try:
                    event, data = await asyncio.wait_for(queue.get(), timeout=min(15.0, max(0.01, request_budget.remaining)))
                except asyncio.TimeoutError:
                    if request_budget.remaining <= 0:
                        cancel_event.set()
                        stage = request_budget.failure_stage or request_budget.current_stage
                        log_server_error(
                            None,
                            correlation_id=correlation_id,
                            category="timeout",
                            code="ANALYSIS_DEADLINE",
                            stage=stage,
                            provider=ws.sql_provider,
                            operation="chat_ask_stream_timeout",
                            extra_detail="SSE stream deadline expired",
                        )
                        data = json.dumps({
                            "chat_id": payload.chat_id,
                            "message": SAFE_MESSAGES["ANALYSIS_TIMEOUT"],
                            "code": "ANALYSIS_DEADLINE",
                            "stage": stage,
                            "correlation_id": correlation_id,
                            "remaining_budget": 0,
                        })
                        yield f"event: error\ndata: {data}\n\n"
                        break
                    yield ": heartbeat\n\n"
                    progress = json.dumps({"component": request_budget.current_stage, "phase": "running",
                        "detail": f"{request_budget.current_stage.replace('_', ' ').capitalize()} is running; {int(time.monotonic() - request_budget.started)} seconds elapsed. You can cancel this analysis."})
                    yield f"event: progress\ndata: {progress}\n\n"
                    continue
                if event == "end":
                    break
                yield f"event: {event}\ndata: {data}\n\n"
            if task.done():
                await task
        finally:
            # Do NOT set cancel_event on ordinary SSE disconnect (tab switch,
            # navigation, or transient client drop). Let the background worker
            # finish and persist its answer to CHATS. Cancellation happens ONLY
            # via explicit POST /api/chat/stop or ExecutionBudget deadline expiry.
            pass

    return StreamingResponse(
        events(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
            "X-Correlation-ID": correlation_id,
        },
    )


@app.get("/api/results/{result_id}")
def result_page(result_id: str, page: int = Query(1, ge=1), page_size: int = Query(RESULT_PAGE_SIZE, ge=1, le=500), user: dict = Depends(_current_user)):
    try:
        return RESULTS.page(result_id, user["id"], page=page, page_size=page_size)
    except ResultUnavailable as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/results/{result_id}/export")
def result_export(result_id: str, user: dict = Depends(_current_user)):
    _authorize_active_user(user["id"])
    ws = workspace(user["id"])
    with ws.state_lock:
        connected_sql_ids = list(ws.connectors.keys())
        loaded_file_names = sorted({_sheet_file_name(k, df) for k, df in ws.sheets.items()} | set(ws.lazy_file_sheets.keys()))
    exported_resource_info: tuple[str, str, str, str] | None = None
    for cid in connected_sql_ids:
        if cid == "env":
            continue
        try:
            dec = ENTERPRISE_AUTH.authorize_datasource_action(user["id"], cid, "export_results")
            if exported_resource_info is None:
                exported_resource_info = (dec.registry_id or cid, "database", cid, "SQL")
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
    for fname in loaded_file_names:
        if not fname:
            continue
        try:
            fdec = ENTERPRISE_AUTH.authorize_file_resource(user["id"], fname, "export_results", raise_on_deny=True)
            if exported_resource_info is None:
                rtype = "CSV File" if fname.lower().endswith(".csv") else "Excel Workbook"
                exported_resource_info = (fdec.registry_id or f"file:{fname}", "file", fname, rtype)
        except DatabaseAuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
    try:
        # Check ownership/expiry before committing streaming headers.
        RESULTS.page(result_id, user["id"], page_size=1)
    except ResultUnavailable as exc:
        raise HTTPException(404, str(exc)) from exc
    if exported_resource_info is not None:
        rid, rkind, rname, rtype = exported_resource_info
        ENTERPRISE_AUTH.record_resource_usage(
            org_id=_resolve_user_org_id(user["id"]),
            user_id=user["id"],
            resource_id=rid,
            resource_kind=rkind,
            resource_name=rname,
            resource_type=rtype,
            activity_type="Export",
            detail=f"Exported result {result_id} to CSV",
            execution_status="success",
        )
    async def chunks():
        iterator = RESULTS.csv_chunks(result_id, user["id"])
        try:
            for chunk in iterator:
                yield chunk
        finally:
            iterator.close()
    safe_rid = re.sub(r"[^a-zA-Z0-9_-]", "", result_id) or "export"
    return StreamingResponse(chunks(), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="atlas-result-{safe_rid}.csv"', "X-Accel-Buffering": "no"})


# =============================================================================
# NATIVE BI DASHBOARD ENDPOINTS (OWNER / ROLE AUTHORIZED)
# =============================================================================

def _dashboard_orchestrator(ws: Workspace):
    from agent.dashboard.orchestrator import DashboardOrchestrator
    agent = agent_for(ws)
    return agent, DashboardOrchestrator(agent.pipeline, store=DASHBOARDS, result_store=RESULTS)


@app.get("/api/dashboards")
def dashboards_list(chat_id: int | None = Query(default=None), user: dict = Depends(_current_user)):
    return DASHBOARDS.list_dashboards(user["id"], chat_id=chat_id)


_dashboard_refresh_lock = threading.Lock()
_active_dashboard_refreshes: dict[tuple[int, str], threading.Event] = {}


@app.get("/api/dashboards/{dashboard_id}")
def dashboard_get(dashboard_id: str, version: int | None = Query(default=None, ge=1), user: dict = Depends(_current_user)):
    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"], version=version)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    from agent.dashboard.orchestrator import DashboardOrchestrator
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(
        record, user["id"], schema=cached_schema
    )
    return public_dashboard(hydrated)


@app.get("/api/dashboards/{dashboard_id}/quality")
def dashboard_quality_get(dashboard_id: str, version: int | None = Query(default=None, ge=1), user: dict = Depends(_current_user)):
    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"], version=version)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    from agent.dashboard.orchestrator import DashboardOrchestrator
    from agent.dashboard.quality_validator import validate_dashboard_quality
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(
        record, user["id"], schema=cached_schema
    )
    return hydrated.get("quality") or validate_dashboard_quality(hydrated, apply_safe_corrections=False).to_dict()


@app.patch("/api/dashboards/{dashboard_id}")
def dashboard_patch(dashboard_id: str, payload: DashboardPatchInput, user: dict = Depends(_current_user)):
    from agent.dashboard.orchestrator import DashboardOrchestrator
    from web_api.currency import currency_code as _currency_code

    has_structural_edit = any(
        val is not None for val in (payload.title, payload.description, payload.filters, payload.layout, payload.widgets)
    )
    try:
        # Fast, zero-SQL presentation-only currency switch (user-scoped, viewer+ allowed!)
        if payload.display_currency is not None:
            norm_curr = _currency_code(payload.display_currency)
            if not norm_curr:
                raise HTTPException(400, f"Unsupported currency code: {payload.display_currency}")
            DASHBOARDS.set_user_currency_preference(
                dashboard_id, user["id"], norm_curr, rate_date=payload.rate_date
            )
            if not has_structural_edit:
                current = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
                hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(current, user["id"])
                return public_dashboard(hydrated)

        current = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
        next_widgets = None
        if payload.widgets is not None:
            by_id = {w["id"]: w for w in current["widgets"]}
            merged = []
            for incoming in payload.widgets:
                wid = str(incoming.get("id") or "")
                base = dict(by_id.get(wid, {}))
                if not base:
                    continue
                for safe_key in ("title", "description", "widget_type", "visualization", "config", "layout"):
                    if safe_key in incoming and incoming[safe_key] is not None:
                        base[safe_key] = incoming[safe_key]
                merged.append(base)
            next_widgets = merged
        updated = DASHBOARDS.update_dashboard(
            dashboard_id,
            user["id"],
            title=payload.title,
            description=payload.description,
            filters=payload.filters,
            layout=payload.layout,
            widgets=next_widgets,
            change_summary=payload.change_summary,
        )
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    DASHBOARDS.invalidate_intelligence_cache(dashboard_id)
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(updated, user["id"])
    return public_dashboard(hydrated)


@app.post("/api/dashboards/{dashboard_id}/refresh")
async def dashboard_refresh(dashboard_id: str, payload: DashboardRefreshInput, user: dict = Depends(_current_user)):
    try:
        DASHBOARDS.authorize(dashboard_id, user["id"], required_role="viewer")
        record_for_auth = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
        _authorize_dashboard_sources(user["id"], record_for_auth, "dashboard_refresh")
    except (DashboardAccessError, DatabaseAuthorizationError) as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    req_id = uuid4().hex[:12]
    refresh_key = (user["id"], str(dashboard_id))
    cancel_event = threading.Event()

    # Cancel any earlier in-flight filter refresh for this user+dashboard so rapid clicks never queue up.
    if payload.widget_id is None:
        with _dashboard_refresh_lock:
            previous = _active_dashboard_refreshes.get(refresh_key)
            if previous is not None:
                previous.set()
            _active_dashboard_refreshes[refresh_key] = cancel_event

    def run():
        try:
            # Revalidate permissions right before executing background/worker refresh
            _authorize_dashboard_sources(user["id"], record_for_auth, "dashboard_refresh")
            with ws.state_lock:
                _restore_sheets(ws, user["id"])
                agent, orch = _dashboard_orchestrator(ws)
                cached_schema = getattr(agent, "_schema", None)
            # Reuse cached physical schema (enrich=False: never trigger Qwen enrichment on filter clicks).
            schema = cached_schema if isinstance(cached_schema, dict) and (cached_schema.get("sql") or cached_schema.get("excel")) else agent.build_schema_context(enrich=False)
            agent.pipeline.sql_connectors = agent.sql_connectors
            agent.pipeline.excel_sources = agent.excel_sources
            with cancellation_scope(cancel_event):
                return orch.refresh_dashboard(
                    dashboard_id,
                    user["id"],
                    schema,
                    widget_id=payload.widget_id,
                    filters=payload.filters,
                    changed_filter_ids=payload.changed_filter_ids,
                    bypass_cache=payload.bypass_cache,
                    request_id=req_id,
                    request_version=payload.request_version,
                    cancel_event=cancel_event,
                )
        finally:
            if payload.widget_id is None:
                with _dashboard_refresh_lock:
                    if _active_dashboard_refreshes.get(refresh_key) is cancel_event:
                        _active_dashboard_refreshes.pop(refresh_key, None)

    try:
        refreshed = await asyncio.to_thread(run)
    except CancelledGeneration:
        return {"dashboard_id": dashboard_id, "stale": True, "request_version": payload.request_version}
    except (DashboardAccessError, DatabaseAuthorizationError) as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    if refreshed.get("stale"):
        return {"dashboard_id": dashboard_id, "stale": True, "request_version": payload.request_version}
    try:
        for sid in _dashboard_referenced_source_ids(record_for_auth):
            if sid == "env":
                continue
            rkind = "file" if sid.startswith("file:") else "database"
            rname = sid[len("file:"):] if sid.startswith("file:") else sid
            ENTERPRISE_AUTH.record_resource_usage(
                org_id=_resolve_user_org_id(user["id"]),
                user_id=user["id"],
                resource_id=sid,
                resource_kind=rkind,
                resource_name=rname,
                resource_type="File" if rkind == "file" else "SQL",
                activity_type="Dashboard Refresh",
                detail=f"Refreshed dashboard {record_for_auth.get('title') or dashboard_id}",
                execution_status="success",
            )
    except Exception:
        pass
    return public_dashboard(refreshed)


@app.post("/api/dashboards/{dashboard_id}/widgets")
async def dashboard_add_widget(dashboard_id: str, payload: DashboardWidgetAddInput, user: dict = Depends(_current_user)):
    try:
        DASHBOARDS.authorize(dashboard_id, user["id"], required_role="editor")
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    ws = workspace(user["id"])

    def run():
        with ws.lock:
            _restore_sheets(ws, user["id"])
            agent, orch = _dashboard_orchestrator(ws)
            schema = agent.build_schema_context(enrich=True)
            agent.pipeline.sql_connectors = agent.sql_connectors
            agent.pipeline.excel_sources = agent.excel_sources
            return orch.add_widget_to_dashboard(
                dashboard_id,
                user["id"],
                payload.question,
                schema,
                widget_type=payload.widget_type,
                preferred_chart_type=payload.preferred_chart_type,
            )

    try:
        updated = await asyncio.to_thread(run)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return public_dashboard(updated)


@app.post("/api/dashboards/{dashboard_id}/widgets/{widget_id}/drilldown")
async def dashboard_widget_drilldown(
    dashboard_id: str,
    widget_id: str,
    payload: DashboardDrilldownInput,
    user: dict = Depends(_current_user),
):
    try:
        DASHBOARDS.authorize(dashboard_id, user["id"], required_role="viewer")
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    ws = workspace(user["id"])

    def run():
        with ws.lock:
            _restore_sheets(ws, user["id"])
            agent, orch = _dashboard_orchestrator(ws)
            schema = agent.build_schema_context(enrich=True)
            agent.pipeline.sql_connectors = agent.sql_connectors
            agent.pipeline.excel_sources = agent.excel_sources
            return orch.drilldown_widget(
                dashboard_id,
                user["id"],
                widget_id,
                payload.dimension_column,
                payload.dimension_value,
                schema,
            )

    try:
        return await asyncio.to_thread(run)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.get("/api/dashboards/{dashboard_id}/versions")
def dashboard_versions(dashboard_id: str, user: dict = Depends(_current_user)):
    try:
        return {"dashboard_id": dashboard_id, "versions": DASHBOARDS.list_versions(dashboard_id, user["id"])}
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc


@app.post("/api/dashboards/{dashboard_id}/restore/{version_number}")
def dashboard_restore_version(dashboard_id: str, version_number: int, user: dict = Depends(_current_user)):
    try:
        restored = DASHBOARDS.restore_version(dashboard_id, user["id"], version_number)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    from agent.dashboard.orchestrator import DashboardOrchestrator
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(restored, user["id"])
    return public_dashboard(hydrated)


@app.post("/api/dashboards/{dashboard_id}/permissions")
def dashboard_grant_permission(dashboard_id: str, payload: DashboardPermissionInput, user: dict = Depends(_current_user)):
    try:
        DASHBOARDS.grant_permission(dashboard_id, user["id"], payload.target_user_id, payload.role)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@app.get("/api/dashboards/{dashboard_id}/export")
def dashboard_export(
    dashboard_id: str,
    converted: bool = Query(default=False),
    currency: str | None = Query(default=None, max_length=16),
    user: dict = Depends(_current_user),
):
    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
        _authorize_dashboard_sources(user["id"], record, "export_results")
    except (DashboardAccessError, DatabaseAuthorizationError) as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    import csv as _csv
    import io as _io
    from web_api.currency import (
        converted_rows as _conv_rows,
        currency_code as _currency_code,
        presentation_context as _pres_ctx,
    )

    from config import ATLAS_DEFAULT_CURRENCY
    pref = DASHBOARDS.get_user_currency_preference(dashboard_id, user["id"])
    explicit_curr = _currency_code(currency) if currency else None
    pref_curr = pref.get("display_currency") or ATLAS_DEFAULT_CURRENCY
    target_curr = explicit_curr or (pref_curr if converted else None)
    rate_date = pref.get("rate_date") if (converted or explicit_curr) else None
    active_filter_notes = _format_active_filters(record.get("filters") or [])

    buf = _io.StringIO(newline="")
    writer = _csv.writer(buf)
    header_meta = ["Dashboard", record["title"], "Version", record["version"]]
    if target_curr:
        header_meta.extend(["Display Currency", target_curr])
        if rate_date:
            header_meta.extend(["Rate Date", rate_date])
    writer.writerow(header_meta)
    if active_filter_notes:
        writer.writerow(["Active Filters", "; ".join(active_filter_notes)])
    writer.writerow([])
    for w in record.get("widgets") or []:
        writer.writerow(["Widget", w["title"], "Type", w["widget_type"]])
        rid = w.get("result_id")
        if rid:
            try:
                rows, cols, _ = RESULTS.all_rows(rid, user["id"])
                export_rows = rows[:5000]
                if target_curr and export_rows:
                    ctx, _ = _pres_ctx(
                        {"rows": export_rows, "columns": cols, "sql": w.get("sql"), "dialect": w.get("dialect")},
                        question=w.get("question") or w.get("title") or "",
                        target_currency=target_curr,
                        rate_date=rate_date,
                    )
                    if ctx and ctx.get("conversions"):
                        export_rows = _conv_rows(export_rows, ctx)
                        sample_conv = next(iter(ctx["conversions"].values()))
                        writer.writerow([
                            "Currency Conversion",
                            f"{sample_conv.get('source_currency')} -> {target_curr}",
                            "Rate",
                            sample_conv.get("rate"),
                            "Provider",
                            sample_conv.get("provider"),
                        ])
                writer.writerow(cols)
                for r in export_rows:
                    vals = [r.get(c) for c in cols]
                    vals = ["'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@", "\t", "\r")) else v for v in vals]
                    writer.writerow(vals)
            except ResultUnavailable:
                writer.writerow(["Snapshot expired; refresh dashboard to export latest rows."])
        writer.writerow([])
    safe_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", record["title"])[:40] or "dashboard"
    suffix = f"-{target_curr.lower()}" if target_curr else ""
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="atlas-{safe_name}{suffix}.csv"'},
    )


def _hydrate_dashboard_for_pdf(
    dashboard_id: str,
    user_id: int,
    *,
    requested_currency: str | None = None,
    filters_override: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], str, list[str]]:
    from agent.dashboard.orchestrator import DashboardOrchestrator
    from config import ATLAS_DEFAULT_CURRENCY
    from web_api.currency import currency_code as _currency_code

    record = DASHBOARDS.get_dashboard(dashboard_id, user_id)
    if requested_currency:
        norm = _currency_code(requested_currency)
        if norm:
            DASHBOARDS.set_user_currency_preference(dashboard_id, user_id, norm)
    ws = workspace(user_id)
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(
        record, user_id, schema=cached_schema
    )
    if filters_override is not None:
        hydrated["filters"] = filters_override
    effective_currency = (
        _currency_code(requested_currency)
        or hydrated.get("display_currency")
        or ATLAS_DEFAULT_CURRENCY
    )
    active_filter_notes = _format_active_filters(hydrated.get("filters") or [])
    return hydrated, effective_currency, active_filter_notes


@app.get("/api/dashboards/{dashboard_id}/export/pdf")
def dashboard_export_pdf(
    dashboard_id: str,
    currency: str | None = Query(default=None, max_length=16),
    user: dict = Depends(_current_user),
):
    try:
        hydrated, effective_currency, _ = _hydrate_dashboard_for_pdf(
            dashboard_id, user["id"], requested_currency=currency
        )
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    pdf_bytes = build_dashboard_pdf(
        hydrated,
        display_currency=effective_currency,
        active_filters=hydrated.get("filters") or [],
    )
    safe_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(hydrated.get("title") or "dashboard"))[:40] or "dashboard"
    suffix = f"-{effective_currency.lower()}" if effective_currency else ""
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="atlas-{safe_name}{suffix}.pdf"'},
    )


@app.post("/api/dashboards/{dashboard_id}/email")
async def dashboard_email(
    dashboard_id: str,
    payload: DashboardEmailInput,
    user: dict = Depends(_current_user),
):
    _enforce_rate_limit("email_send", str(user["id"]), limit=15, window_seconds=300)
    recipients, invalid = parse_recipients(payload.recipients)
    if invalid or not recipients:
        raise HTTPException(400, "Please check the recipient email addresses.")
    try:
        credentials = EMAILS.get_credentials(user["id"], payload.sender_id)
        hydrated, effective_currency, active_filter_notes = _hydrate_dashboard_for_pdf(
            dashboard_id,
            user["id"],
            requested_currency=payload.currency if (payload.currency or payload.converted) else None,
            filters_override=payload.filters,
        )
        pdf_bytes = await asyncio.to_thread(
            build_dashboard_pdf,
            hydrated,
            display_currency=effective_currency,
            active_filters=hydrated.get("filters") or [],
        )
        safe_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(hydrated.get("title") or "dashboard"))[:40] or "dashboard"
        pdf_filename = f"atlas-{safe_name}-{effective_currency.lower()}.pdf"
        message = build_dashboard_email_message(
            sender_email=credentials["email"],
            sender_name=user["name"],
            recipients=recipients,
            subject=payload.subject,
            body=payload.body,
            dashboard_title=str(hydrated.get("title") or "Atlas Dashboard"),
            pdf_bytes=pdf_bytes,
            pdf_filename=pdf_filename,
            display_currency=effective_currency,
            active_filters=active_filter_notes,
            widget_count=len(hydrated.get("widgets") or []),
        )
        await asyncio.to_thread(send_message, message, credentials, SMTP_TIMEOUT_SECONDS, request_id=str(uuid4()))
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "recipients": recipients, "filename": pdf_filename}


@app.delete("/api/dashboards/{dashboard_id}")
def dashboard_delete(dashboard_id: str, user: dict = Depends(_current_user)):
    try:
        result = DASHBOARDS.delete_dashboard(dashboard_id, user["id"])
    except DashboardNotFoundError as exc:
        raise HTTPException(404, "Dashboard not found.") from exc
    except DashboardAccessError as exc:
        raise HTTPException(403, "You do not have permission to delete this dashboard.") from exc
    return {"ok": True, "dashboard_id": result["dashboard_id"], "deleted": True}


class DashboardIntelligenceRefreshInput(BaseModel):
    filters: list[dict[str, Any]] | None = None
    use_qwen: bool = False


class DashboardRecommendationDismissInput(BaseModel):
    recommendation_id: str = Field(min_length=1, max_length=180)


class DashboardAskInput(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    widget_id: str | None = None
    filters: list[dict[str, Any]] | None = None
    conversation: list[dict[str, Any]] | None = None


@app.get("/api/dashboards/{dashboard_id}/intelligence")
def dashboard_intelligence_get(
    dashboard_id: str,
    use_qwen: bool = Query(default=False),
    user: dict = Depends(_current_user),
):
    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    from agent.dashboard.orchestrator import DashboardOrchestrator
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(
        record, user["id"], schema=cached_schema
    )
    qwen_client = getattr(getattr(ws.agent, "pipeline", None), "qwen", None) if ws.agent else None
    return DASHBOARD_INTELLIGENCE.get_or_refresh(
        hydrated,
        user["id"],
        filters=hydrated.get("filters"),
        force_refresh=False,
        use_qwen=use_qwen,
        qwen=qwen_client,
        schedule_background_qwen=bool(qwen_client is not None),
    )


@app.post("/api/dashboards/{dashboard_id}/intelligence/refresh")
def dashboard_intelligence_refresh(
    dashboard_id: str,
    payload: DashboardIntelligenceRefreshInput,
    user: dict = Depends(_current_user),
):
    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    ws = workspace(user["id"])
    cached_schema = getattr(ws.agent, "_schema", None) if ws.agent else None
    from agent.dashboard.orchestrator import DashboardOrchestrator
    hydrated = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS).hydrate_dashboard(
        record, user["id"], schema=cached_schema
    )
    active_filters = payload.filters if payload.filters is not None else hydrated.get("filters")
    qwen_client = getattr(getattr(ws.agent, "pipeline", None), "qwen", None) if ws.agent else None
    return DASHBOARD_INTELLIGENCE.get_or_refresh(
        hydrated,
        user["id"],
        filters=active_filters,
        force_refresh=True,
        use_qwen=payload.use_qwen,
        qwen=qwen_client,
        schedule_background_qwen=bool(qwen_client is not None and not payload.use_qwen),
    )


@app.post("/api/dashboards/{dashboard_id}/intelligence/dismiss")
def dashboard_intelligence_dismiss(
    dashboard_id: str,
    payload: DashboardRecommendationDismissInput,
    user: dict = Depends(_current_user),
):
    try:
        DASHBOARDS.dismiss_recommendation(dashboard_id, user["id"], payload.recommendation_id)
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "recommendation_id": payload.recommendation_id}


def _dashboard_referenced_source_ids(record: dict) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for raw_sid in (record.get("source_ids") or []):
        sid = str(raw_sid or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            ordered.append(sid)
    for w in (record.get("widgets") or []):
        if not isinstance(w, dict):
            continue
        sid = str(w.get("source_id") or "").strip()
        if sid and sid not in seen:
            seen.add(sid)
            ordered.append(sid)
    return ordered


def _schema_covers_sources(schema: Any, required_source_ids: list[str]) -> bool:
    from agent.gemini_qwen_pipeline import SchemaUnavailableError, validate_analytical_schema

    try:
        valid = validate_analytical_schema(schema)
    except SchemaUnavailableError:
        return False
    if not required_source_ids:
        return True
    sql_dbs = (valid.get("sql") or {}).get("databases") or {}
    excel_srcs = valid.get("excel") or {}
    available = {
        str(k) for k, v in sql_dbs.items()
        if isinstance(v, dict) and isinstance(v.get("tables"), dict) and v["tables"]
    } | {
        str(k) for k, v in excel_srcs.items()
        if isinstance(v, dict) and isinstance(v.get("columns"), dict) and v["columns"]
    }
    return any(sid in available for sid in required_source_ids)


def _resolve_dashboard_ask_agent_and_schema(
    ws: Workspace,
    user_id: int,
    record: dict,
    *,
    correlation_id: str,
) -> tuple[DataAgent, dict]:
    """Ensure authorized dashboard datasources are connected and a valid schema is loaded.

    Never reuses another user's schema/connector, never silently continues with an empty
    or None schema, and respects existing SchemaMetadataCache single-flight guarantees.
    """
    from agent.gemini_qwen_pipeline import (
        SCHEMA_UNAVAILABLE_MESSAGE,
        SchemaUnavailableError,
        validate_analytical_schema,
    )

    _restore_sheets(ws, user_id)
    required_sources = _dashboard_referenced_source_ids(record)
    unauthorized_sources: list[str] = []

    # Check and reconnect any authorized SQL datasource referenced by the dashboard
    # (for example, right after an application restart before the user opens Sources).
    if required_sources:
        owned_rows = DBS.list_connections(user_id)
        owned_ids = {str(r["id"]) for r in owned_rows}
        for sid in required_sources:
            with ws.state_lock:
                already_present = (sid in ws.connectors) or (sid in ws.sheets)
            if already_present:
                continue
            if sid in owned_ids:
                try:
                    connector = DBS.build_connector(user_id, sid)
                    with ws.state_lock:
                        if sid in ws.connectors:
                            # Another concurrent request attached it first; close extra engine.
                            extra = connector
                        else:
                            ws.connectors[sid] = connector
                            extra = None
                            ws.agent = None
                    if extra is not None:
                        try:
                            extra.close()
                        except Exception:
                            pass
                except Exception as exc:
                    logging.getLogger("atlas.pipeline").warning(
                        "dashboard_ask_datasource_reconnect_failed correlation_id=%s source_id=%s error_type=%s",
                        correlation_id, sid, type(exc).__name__,
                    )
            else:
                # Verify whether this datasource belongs to another user (strict isolation).
                try:
                    with DBS._connect() as conn:
                        exists_elsewhere = conn.execute(
                            "SELECT 1 FROM database_connections WHERE id = ? AND user_id != ?",
                            (sid, user_id),
                        ).fetchone()
                    if exists_elsewhere:
                        unauthorized_sources.append(sid)
                except Exception:
                    pass

    if unauthorized_sources:
        # Strict authorization: reject mixed authorized/unauthorized datasource references
        # rather than silently processing only the authorized subset.
        logging.getLogger("atlas.errors").warning(
            "dashboard_ask_unauthorized_datasource correlation_id=%s user_id=%s dashboard_id=%s unauthorized_count=%d",
            correlation_id, user_id, record.get("dashboard_id"), len(unauthorized_sources),
        )
        raise HTTPException(403, "You do not have permission to access one or more datasources referenced by this dashboard.")

    scoped_dash_source = required_sources[0] if len(required_sources) == 1 else None
    try:
        agent_instance = isolated_agent_for_request(ws, source_id=scoped_dash_source)
    except KeyError:
        agent_instance = isolated_agent_for_request(ws)
    # Use cached schema only when present, valid, and covering the dashboard's sources.
    schema = getattr(agent_instance, "_schema", None)
    if not _schema_covers_sources(schema, required_sources):
        has_sources = bool(getattr(agent_instance, "sql_connectors", None) or getattr(agent_instance, "excel_sources", None))
        if not has_sources:
            raise SchemaUnavailableError(SCHEMA_UNAVAILABLE_MESSAGE, reason="no_connected_datasource")
        try:
            schema = agent_instance.build_schema_context(force=True, enrich=True)
        except Exception as exc:
            logging.getLogger("atlas.errors").error(
                "dashboard_ask_schema_reload_failed correlation_id=%s dashboard_id=%s error_type=%s",
                correlation_id, record.get("dashboard_id"), type(exc).__name__,
            )
            raise SchemaUnavailableError(SCHEMA_UNAVAILABLE_MESSAGE, reason="schema_reload_failed") from exc

        # Validate reloaded schema before exposing to pipeline or caching back on workspace.
        schema = validate_analytical_schema(schema)
        if required_sources and not _schema_covers_sources(schema, required_sources):
            raise SchemaUnavailableError(SCHEMA_UNAVAILABLE_MESSAGE, reason="dashboard_source_schema_unavailable")

        # Safely warm this user's own workspace agent snapshot so subsequent requests reuse it.
        import copy as _copy
        with ws.state_lock:
            if ws.agent is None:
                ws.agent = DataAgent(
                    sql_connectors=dict(ws.connectors),
                    excel_sources=dict(ws.sheets),
                    llm_provider=agent_instance.llm_provider,
                    sql_model=agent_instance.sql_model,
                    authorization_context=ws.authorization_context,
                    knowledge_store=KNOWLEDGE,
                )
            if (
                ws.agent is not None
                and ws.agent.llm_provider == agent_instance.llm_provider
                and ws.agent.sql_model == agent_instance.sql_model
            ):
                ws.agent._schema = _copy.deepcopy(schema)
                if agent_instance._sql_generation_schema is not None:
                    ws.agent._sql_generation_schema = _copy.deepcopy(agent_instance._sql_generation_schema)
                ws.agent._schema_updated_at = agent_instance._schema_updated_at
                ws.agent._schema_enriched = agent_instance._schema_enriched
                ws.agent.schema_resolution_mode = agent_instance.schema_resolution_mode

    schema = validate_analytical_schema(schema)
    return agent_instance, schema


def _dashboard_evidence_can_answer(
    question: str,
    hydrated: dict[str, Any],
    *,
    requested_filters: list[dict[str, Any]] | None,
    focused_widget: dict[str, Any] | None,
    conversation: list[dict[str, Any]],
) -> tuple[bool, str, list[dict[str, Any]]]:
    """Decide whether existing hydrated widget evidence can answer `question` without SQL generation.

    Returns (can_answer, scope_mode, target_widgets).
    Conservative by design: never fabricates answers when requested dimensions, filters,
    or rankings are missing from hydrated widget rows.
    """
    ready_widgets = [
        w for w in (hydrated.get("widgets") or [])
        if isinstance(w, dict)
        and w.get("status") == "ready"
        and len(w.get("display_rows") or w.get("rows") or []) > 0
    ]
    if not ready_widgets:
        return False, "no_hydrated_widgets", []

    # If the caller supplied filter values that differ from the hydrated dashboard filters,
    # hydrated widget rows do not reflect those filters -> require SQL execution.
    if requested_filters is not None:
        def _norm_filters(flist):
            return {
                str(f.get("id") or f.get("column") or ""): f.get("value")
                for f in (flist or [])
                if isinstance(f, dict) and f.get("value") not in (None, "", [])
            }
        if _norm_filters(requested_filters) != _norm_filters(hydrated.get("filters")):
            return False, "filters_changed", []

    lower = question.casefold()
    # Explicit requests for a specific dimension/breakdown ("which cities...", "by customer", "by broker", etc.):
    # verify that at least one ready widget actually contains that dimension in its columns/title!
    dim_match = re.search(
        r"\b(?:which|by|per|across|for\s+each)\s+([a-z][a-z0-9_]{2,24})\b",
        lower,
    )
    requested_dim_stem = ""
    if dim_match:
        cand = dim_match.group(1).strip()
        if cand not in {"widget", "chart", "metric", "dashboard", "the", "this", "that", "top", "most", "highest", "lowest", "best", "worst", "total", "sales", "revenue"}:
            # Handle simple plural -> singular ("cities" -> "cit", "projects" -> "project")
            requested_dim_stem = cand[:-3] if cand.endswith("ies") and len(cand) > 4 else cand.rstrip("s")

    def _widget_covers_dim(w: dict[str, Any], stem: str) -> bool:
        if not stem:
            return True
        cols = w.get("columns") or []
        hay = f"{w.get('title', '')} {' '.join(str(c) for c in cols)}".casefold()
        return stem in hay

    # If user explicitly asks for a specific top-N ranking ("top 5 projects", "top 10 cities")
    # check if a multi-row widget already has that dimension and enough rows.
    top_n_match = re.search(r"\btop\s+(\d+)\b", lower)
    requested_top_n = int(top_n_match.group(1)) if top_n_match else 0

    from agent.dashboard.orchestrator import DashboardOrchestrator
    orch = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS)

    if focused_widget is not None and focused_widget in ready_widgets:
        rows = focused_widget.get("display_rows") or focused_widget.get("rows") or []
        if _widget_covers_dim(focused_widget, requested_dim_stem) and (not requested_top_n or len(rows) >= requested_top_n):
            return True, "widget", [focused_widget]

    resolution = orch._resolve_explain_targets(question, hydrated, conversation)
    mode = resolution.get("mode")
    targets = [w for w in (resolution.get("widgets") or []) if w in ready_widgets]
    if mode not in {"widget", "widget_with_context", "dashboard"} or not targets:
        return False, str(mode or "fallback_to_sql"), []

    if requested_dim_stem:
        matching = [w for w in targets if _widget_covers_dim(w, requested_dim_stem) and len(w.get("display_rows") or w.get("rows") or []) >= max(2, requested_top_n)]
        if not matching:
            return False, "missing_requested_dimension", []
        return True, "widget" if len(matching) == 1 else "dashboard", matching

    # General contributor / overview / explain question (e.g. "What are the top contributors in Real Estate Business Overview?"):
    # require at least one multi-row contributor widget with real data.
    multi_row_targets = [w for w in targets if len(w.get("display_rows") or w.get("rows") or []) >= 2]
    if not multi_row_targets:
        return False, "no_multi_row_evidence", []
    if requested_top_n and not any(len(w.get("display_rows") or w.get("rows") or []) >= requested_top_n for w in multi_row_targets):
        return False, "insufficient_rows_for_top_n", []
    return True, "widget" if len(multi_row_targets) == 1 else "dashboard", multi_row_targets


@app.post("/api/dashboards/{dashboard_id}/ask")
def dashboard_ask(
    dashboard_id: str,
    payload: DashboardAskInput,
    request: Request,
    user: dict = Depends(_current_user),
):
    """Dashboard-aware conversational analysis using evidence-first routing and Atlas's authoritative SQL/inference pipeline."""
    started = time.perf_counter()
    correlation_id = getattr(request.state, "correlation_id", None) or new_correlation_id("req")
    stages_ms: dict[str, float] = {}
    perf_log = logging.getLogger("atlas.performance")

    try:
        record = DASHBOARDS.get_dashboard(dashboard_id, user["id"])
    except DashboardAccessError as exc:
        raise HTTPException(403, str(exc)) from exc
    except DashboardNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc

    ws = workspace(user["id"])
    t_schema = time.perf_counter()
    agent_instance, schema = _resolve_dashboard_ask_agent_and_schema(
        ws, user["id"], record, correlation_id=correlation_id
    )
    stages_ms["schema_and_auth_ms"] = round((time.perf_counter() - t_schema) * 1000.0, 2)

    from agent.dashboard.orchestrator import DashboardOrchestrator
    from agent.dashboard.intelligence import build_dashboard_intelligence_context
    from agent.inference.rust_transport import is_rust_transport_enabled

    t_ctx = time.perf_counter()
    orch = DashboardOrchestrator(None, store=DASHBOARDS, result_store=RESULTS)
    hydrated = orch.hydrate_dashboard(record, user["id"], schema=schema)
    active_filters = payload.filters if payload.filters is not None else hydrated.get("filters")
    dash_ctx = build_dashboard_intelligence_context(hydrated, filters=active_filters, schema=schema)
    focused_widget = None
    if payload.widget_id:
        focused_widget = next((w for w in hydrated.get("widgets") or [] if str(w.get("id")) == str(payload.widget_id)), None)
    stages_ms["dashboard_context_ms"] = round((time.perf_counter() - t_ctx) * 1000.0, 2)

    # Sanitize conversation history while preserving prior dashboard analytical context for follow-ups.
    clean_conv = []
    for msg in (payload.conversation or [])[-8:]:
        if isinstance(msg, dict) and msg.get("role") in {"user", "assistant"}:
            entry = {"role": msg["role"], "content": str(msg.get("content") or "")[:1000]}
            if isinstance(msg.get("result"), dict):
                r = msg["result"]
                entry["result"] = {k: v for k, v in r.items() if k in {"sql", "columns", "analysis_context", "provenance"}}
            clean_conv.append(entry)

    provider_name = getattr(agent_instance, "llm_provider", ws.sql_provider)
    model_name = getattr(agent_instance, "sql_model", ws.sql_model)
    transport_name = "rust" if is_rust_transport_enabled() else "python"

    # Evidence-first check: answer directly from hydrated widget rows when sufficient (zero SQL calls).
    t_ev = time.perf_counter()
    can_answer_from_evidence, ev_mode, ev_targets = _dashboard_evidence_can_answer(
        payload.question,
        hydrated,
        requested_filters=payload.filters,
        focused_widget=focused_widget,
        conversation=clean_conv,
    )
    stages_ms["evidence_evaluation_ms"] = round((time.perf_counter() - t_ev) * 1000.0, 2)

    if can_answer_from_evidence and ev_targets:
        t_exp = time.perf_counter()
        explanation = orch._build_business_explanation(
            payload.question,
            hydrated,
            ev_targets,
            scope=ev_mode,
            conversation=clean_conv,
        )
        stages_ms["evidence_interpretation_ms"] = round((time.perf_counter() - t_exp) * 1000.0, 2)
        stages_ms["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
        primary = ev_targets[0]
        primary_rows = (primary.get("display_rows") or primary.get("rows") or [])[:50]
        primary_cols = primary.get("columns") or (list(primary_rows[0]) if primary_rows else [])
        perf_log.info(
            "DASHBOARD_ASK_COMPLETED correlation_id=%s dashboard_id=%s route=dashboard_evidence mode=%s "
            "targets=%d provider=%s model=%s transport=%s model_calls=0 total_ms=%.2f",
            correlation_id, dashboard_id, ev_mode, len(ev_targets),
            provider_name, model_name, transport_name, stages_ms["total_ms"],
        )
        from agent.followup_suggestions import generate_dashboard_follow_up_suggestions
        dash_followups = generate_dashboard_follow_up_suggestions(
            hydrated,
            question=payload.question,
            targets=ev_targets,
            active_filters=dash_ctx.get("active_filters"),
            max_suggestions=4,
        )
        return {
            "dashboard_id": dashboard_id,
            "widget_id": payload.widget_id or primary.get("id"),
            "question": payload.question,
            "answer": explanation,
            "description": f"Answered directly from hydrated widget evidence ({primary.get('title')}).",
            "sql": None,
            "columns": primary_cols,
            "rows": primary_rows,
            "row_count": len(primary.get("display_rows") or primary.get("rows") or []),
            "visualization": primary.get("visualization") or {"recommended": False},
            "limitations": [],
            "follow_up_suggestions": dash_followups,
            "applied_filters": dash_ctx["active_filters"],
            "route": "dashboard_evidence",
            "correlation_id": correlation_id,
            "performance": {
                "route": "dashboard_evidence",
                "provider": provider_name,
                "model": model_name,
                "transport": transport_name,
                "model_calls": 0,
                "stages_ms": stages_ms,
                "total_seconds": round(stages_ms["total_ms"] / 1000.0, 4),
            },
            "error": None,
        }

    # Otherwise invoke Atlas's authoritative SQL + verification + interpretation pipeline with
    # the EXACT same ExecutionBudget, cancellation_scope, and correlation_id as normal chat.
    extra_context = {
        "dashboard_intelligence_context": {
            "dashboard_id": dash_ctx["dashboard_id"],
            "dashboard_title": dash_ctx["title"],
            "display_currency": dash_ctx["display_currency"],
            "active_filters": dash_ctx["active_filters"],
            "widgets": [
                {
                    "id": w["id"],
                    "title": w["title"],
                    "metrics": [m["column"] for m in w["numeric_metrics"]],
                    "dimensions": w["dimensions"],
                    "source_id": w["source_id"],
                }
                for w in dash_ctx["widgets"]
            ],
            "focused_widget": (
                {
                    "id": focused_widget.get("id"),
                    "title": focused_widget.get("title"),
                    "sql": focused_widget.get("sql"),
                    "columns": focused_widget.get("columns"),
                }
                if focused_widget
                else None
            ),
        }
    }

    request_budget = ExecutionBudget.configured()
    request_budget.request_id = correlation_id
    cancel_event = threading.Event()
    budget_token = active_budget.set(request_budget)
    try:
        with cancellation_scope(cancel_event):
            plan, result, timing = agent_instance.pipeline.run(
                payload.question,
                schema,
                owner=str(user["id"]),
                scope=f"dashboard_{dashboard_id}",
                conversation=clean_conv,
                sql_generation_schema=getattr(agent_instance, "_sql_generation_schema", None),
                schema_resolution_mode=getattr(agent_instance, "schema_resolution_mode", None),
                extra_context=extra_context,
            )
    finally:
        active_budget.reset(budget_token)

    stages_ms["pipeline_ms"] = round((timing or {}).get("total_seconds", 0.0) * 1000.0, 2)
    stages_ms["total_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    err_obj = result.get("error")
    if isinstance(err_obj, dict):
        err_obj = {**err_obj, "correlation_id": correlation_id}
    perf_log.info(
        "DASHBOARD_ASK_COMPLETED correlation_id=%s dashboard_id=%s route=analytical_sql reason=%s "
        "provider=%s model=%s transport=%s model_calls=%s error_code=%s total_ms=%.2f",
        correlation_id, dashboard_id, ev_mode, provider_name, model_name, transport_name,
        (timing or {}).get("model_calls", 0),
        err_obj.get("code") if isinstance(err_obj, dict) else None,
        stages_ms["total_ms"],
    )
    return {
        "dashboard_id": dashboard_id,
        "widget_id": payload.widget_id,
        "question": payload.question,
        "answer": str(getattr(plan, "answer", "") or result.get("answer") or ""),
        "description": str(result.get("description") or ""),
        "sql": result.get("sql"),
        "columns": result.get("columns") or [],
        "rows": (result.get("display_rows") or result.get("rows") or [])[:50],
        "row_count": result.get("row_count", len(result.get("rows") or [])),
        "visualization": result.get("visualization") or {"recommended": False},
        "limitations": result.get("limitations") or [],
        "follow_up_suggestions": result.get("follow_up_suggestions") or [],
        "applied_filters": dash_ctx["active_filters"],
        "route": "analytical_sql",
        "correlation_id": correlation_id,
        "performance": {
            **(timing or {}),
            "route": "analytical_sql",
            "fallback_reason": ev_mode,
            "provider": provider_name,
            "model": model_name,
            "transport": transport_name,
            "stages_ms": stages_ms,
        },
        "error": err_obj,
    }


@app.get("/api/email/accounts")
def email_accounts(user: dict = Depends(_current_user)):
    return EMAILS.list_accounts(user["id"])


@app.post("/api/email/accounts")
def email_add(payload: EmailInput, user: dict = Depends(_current_user)):
    try:
        return EMAILS.add_account(user["id"], payload.email, payload.password,
                                  payload.smtp_host, payload.smtp_port)
    except (AuthError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/email/accounts/{account_id}")
def email_delete(account_id: int, user: dict = Depends(_current_user)):
    try:
        EMAILS.get_credentials(user["id"], account_id)
    except AuthError:
        raise HTTPException(404, "Email account not found.")
    EMAILS.delete_account(user["id"], account_id)
    return {"ok": True}


@app.post("/api/email/accounts/{account_id}/default")
def email_default(account_id: int, user: dict = Depends(_current_user)):
    try:
        EMAILS.get_credentials(user["id"], account_id)
    except AuthError:
        raise HTTPException(404, "Email account not found.")
    EMAILS.set_default(user["id"], account_id)
    return {"ok": True}


@app.get("/api/email/draft/{chat_id}/{message_id}")
async def email_draft(chat_id: int, message_id: int, user: dict = Depends(_current_user)):
    messages = _chat_messages(chat_id, user)
    target = next((m for m in messages if m["id"] == message_id and m["role"] == "assistant"), None)
    if not target or not (target.get("result") or {}).get("rows"):
        raise HTTPException(404, "This answer does not contain a data table.")
    idx = messages.index(target)
    question = next((m["content"] for m in reversed(messages[:idx]) if m["role"] == "user"), "")
    def draft_with_budget():
        budget = ExecutionBudget.configured()
        budget.request_id = str(uuid4())
        token = active_budget.set(budget)
        try:
            with budget.substage("email_content_generation"):
                return generate_draft(question, target["result"], target["content"], "ollama")
        finally:
            active_budget.reset(token)
    return await asyncio.to_thread(draft_with_budget)


@app.post("/api/email/send")
async def email_send(payload: EmailSendInput, user: dict = Depends(_current_user)):
    _enforce_rate_limit("email_send", str(user["id"]), limit=15, window_seconds=300)
    messages = _chat_messages(payload.chat_id, user)
    target = next((m for m in messages if m["id"] == payload.message_id and m["role"] == "assistant"), None)
    if not target or not (target.get("result") or {}).get("rows"):
        raise HTTPException(404, "Select an answer that contains a data table.")
    recipients, invalid = parse_recipients(payload.recipients)
    if invalid:
        raise HTTPException(400, "Please check the recipient email addresses.")
    try:
        credentials = EMAILS.get_credentials(user["id"], payload.sender_id)
        email_result = dict(target["result"])
        result_id = email_result.get("result_id")
        if result_id:
            rows, columns, total_rows = RESULTS.all_rows(result_id, user["id"])
            if len(rows) != total_rows:
                raise AuthError("The complete result snapshot could not be read; no email was sent.")
            email_result.update(rows=rows, columns=columns, row_count=len(rows), total_row_count=total_rows,
                                pagination=None, truncated=False)
        elif email_result.get("pagination") and email_result.get("total_row_count", len(email_result.get("rows", []))) > len(email_result.get("rows", [])):
            raise AuthError("The complete result snapshot is unavailable; no partial email was sent.")
        message = build_message(
            sender_email=credentials["email"], sender_name=user["name"],
            recipients=recipients, subject=payload.subject, body=payload.body,
            result=email_result, attach_excel=payload.attach_excel,
        )
        await asyncio.to_thread(send_message, message, credentials, SMTP_TIMEOUT_SECONDS, request_id=str(uuid4()))
    except AuthError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


# In production, a built frontend is served by the same FastAPI origin.
# During development Vite runs on :5173 with a proxy for /api.
DIST = BASE / "frontend" / "dist"
if DIST.is_dir():
    assets = DIST / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    DIST_RESOLVED = DIST.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def spa_fallback(path: str):
        if path and not path.startswith(("/", "\\")) and "\x00" not in path and ":" not in path:
            raw_path = Path(path)
            if not raw_path.is_absolute() and ".." not in raw_path.parts:
                try:
                    candidate = (DIST_RESOLVED / raw_path).resolve()
                    if candidate.is_relative_to(DIST_RESOLVED) and candidate.is_file():
                        return FileResponse(candidate)
                except (OSError, ValueError):
                    pass
        return FileResponse(DIST_RESOLVED / "index.html")
