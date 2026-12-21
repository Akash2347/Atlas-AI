"""Centralized error sanitization, classification, and redacted logging for Atlas AI."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
import smtplib
import sqlite3
import traceback
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

LOG = logging.getLogger("atlas.errors")

DEFAULT_USER_ERROR = "Something went wrong while processing your request. Please try again."

SAFE_MESSAGES: dict[str, str] = {
    "INTERNAL_ERROR": DEFAULT_USER_ERROR,
    "AI_PROVIDER_ERROR": "Atlas AI couldn't complete your request. Please try again.",
    "AI_PROVIDER_TIMEOUT": "Atlas AI took too long to respond. Please try again.",
    "AI_PROVIDER_RATE_LIMIT": "Atlas AI is temporarily busy. Please wait a moment and try again.",
    "DATABASE_ERROR": "We couldn't retrieve your data. Please try again.",
    "DATABASE_CONNECTION_ERROR": "We couldn't connect to the database. Please check your connection settings and try again.",
    "SCHEMA_ERROR": "We couldn't inspect the database schema. Please try again.",
    "SCHEMA_UNAVAILABLE": "The datasource schema is currently unavailable. Refresh or reconnect the datasource and try again.",
    "FILE_UPLOAD_ERROR": "We couldn't process this file. Please check the file and try again.",
    "AUTH_SESSION_EXPIRED": "Your session has expired. Please sign in again.",
    "AUTH_REQUIRED": "Please sign in.",
    "AUTH_INVALID_CREDENTIALS": "Invalid email or password.",
    "VALIDATION_ERROR": "Please check your input and try again.",
    "FORBIDDEN": "You do not have permission to perform this action.",
    "NOT_FOUND": "The requested resource could not be found.",
    "CONFLICT": "This action conflicts with an active operation. Please try again.",
    "PAYLOAD_TOO_LARGE": "The uploaded file exceeds the allowed size limit.",
    "RATE_LIMITED": "Too many requests. Please wait a moment and try again.",
    "EMAIL_DELIVERY_ERROR": "We couldn't send the email right now. Please check your email settings and try again.",
    "ANALYSIS_TIMEOUT": "The request took too long to complete. Please try again.",
    "STREAM_ERROR": DEFAULT_USER_ERROR,
}

# Patterns for redacting secrets before writing to server-side logs.
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Authorization / API key headers
    (re.compile(r"(?i)(authorization\s*[:=]\s*)(?:bearer|basic|token)\s+[^\s,;\"'\}]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(x-api-key\s*[:=]\s*)[^\s,;\"'\}]+"), r"\1<redacted>"),
    (re.compile(r"(?i)(x-atlas-internal-token\s*[:=]\s*)[^\s,;\"'\}]+"), r"\1<redacted>"),
    (re.compile(r"(?i)((?:set-)?cookie\s*[:=]\s*)[^\r\n]+"), r"\1<redacted>"),
    # Bearer / Basic tokens standalone
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "Bearer <redacted>"),
    (re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}"), "Basic <redacted>"),
    # Known provider API key formats
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|nvapi-[A-Za-z0-9_-]{12,}|AIza[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{16,}|xox[baprs]-[A-Za-z0-9-]{10,})\b"), "<redacted_key>"),
    # Database connection strings / URLs with credentials
    (re.compile(r"(?i)\b(?:postgresql|postgres|mysql|mariadb|mssql|oracle|sqlite)(?:\+[a-z0-9_]+)?://[^\s\"'<>]+"), "<redacted_dsn>"),
    # ODBC connection string key=value secrets
    (re.compile(r"(?i)\b(PWD|PASSWORD|UID|USER\s*ID|TOKEN|SECRET|API_KEY|APIKEY|ACCESS_TOKEN|REFRESH_TOKEN|ENCRYPTION_KEY)\s*=\s*[^;&\s\"'\}]+"), r"\1=<redacted>"),
    # JSON-style secret fields
    (re.compile(r'(?i)("(?:api_?key|password|passwd|pwd|secret|token|access_token|refresh_token|authorization|session_token|encryption_key|connection_string|dsn)"\s*:\s*)"[^"]*"'), r'\1"<redacted>"'),
    # Key=value secret pairs with colon
    (re.compile(r"(?i)\b(api_?key|password|passwd|secret|access_token|refresh_token|session_token|encryption_key)\s*[:=]\s*['\"]?[^\s,'\"\}]+['\"]?"), r"\1=<redacted>"),
)

_ENV_SECRET_NAMES = (
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "NVIDIA_API_KEY",
    "AMD_API_KEY",
    "ATLAS_INFERENCE_TOKEN",
    "WEB_SESSION_SECRET",
    "ATLAS_ENCRYPTION_KEY",
    "DATABASE_URL",
    "DB_PASSWORD",
    "SMTP_PASSWORD",
)

# Patterns that indicate an error string contains internal/technical/sensitive details
# and must NEVER be shown directly to frontend users.
_UNSAFE_USER_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Stack traces & Python frames
    re.compile(r"traceback\s*\(most recent call last\)", re.I),
    re.compile(r'File\s+"[^"]+\.py",\s+line\s+\d+', re.I),
    # Internal Python/DB/HTTP exception class names
    re.compile(
        r"\b(?:OperationalError|ProgrammingError|IntegrityError|InterfaceError|DataError|"
        r"DatabaseError|DBAPIError|SQLAlchemyError|ModelGatewayError|HTTPError|URLError|"
        r"UnboundLocalError|AttributeError|TypeError|RuntimeError|KeyError|IndexError|"
        r"ZeroDivisionError|ImportError|ModuleNotFoundError|PermissionError|FileNotFoundError|"
        r"JSONDecodeError|SMTPException|SMTPAuthenticationError|SMTPConnectError|"
        r"ConnectionRefusedError|ConnectionResetError|BrokenPipeError|SSLError|"
        r"TimeoutError|OSError|AssertionError|NotImplementedError|ValueError)\b"
    ),
    # Driver / library names
    re.compile(r"\b(?:pyodbc|pymysql|psycopg2?|sqlite3|sqlalchemy|urllib3|httpx|aiohttp|uvicorn|starlette|fastapi|pydantic|openpyxl|sqlglot)\b", re.I),
    # Raw SQL statements
    re.compile(r"\b(?:SELECT\s+.+?\s+FROM|INSERT\s+INTO|UPDATE\s+\S+\s+SET|DELETE\s+FROM|CREATE\s+TABLE|DROP\s+TABLE|ALTER\s+TABLE)\b", re.I | re.S),
    # Database connection strings / DSNs
    re.compile(r"(?:postgresql|postgres|mysql|mariadb|mssql|oracle|sqlite)(?:\+[a-z0-9_]+)?://", re.I),
    re.compile(r"\bDRIVER\s*=\s*\{|\bSERVER\s*=|\bPWD\s*=|\bUID\s*=", re.I),
    # Secrets / keys / auth headers / env vars
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|nvapi-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{12,}|gsk_[A-Za-z0-9_-]{8,})\b"),
    re.compile(r"\b(?:OPENAI_API_KEY|GEMINI_API_KEY|NVIDIA_API_KEY|AMD_API_KEY|ATLAS_INFERENCE_TOKEN|WEB_SESSION_SECRET|ATLAS_ENCRYPTION_KEY|DATABASE_URL)\b"),
    re.compile(r"(?i)\b(?:authorization\s*:|bearer\s+[A-Za-z0-9._~+/=-]{8,}|x-api-key\s*:|invalid_api_key|incorrect api key)"),
    # Internal URLs, loopback, or internal service ports
    re.compile(r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::1\]|api\.openai\.com|integrate\.api\.nvidia\.com|generativelanguage\.googleapis\.com)", re.I),
    re.compile(r":(?:11434|5432|1433|3306|6379)\b"),
    # Filesystem paths (Windows or Unix)
    re.compile(r"(?:[A-Za-z]:\\(?:Users|Windows|Program Files|Projects|app|src|var|tmp)[^\s]*|/(?:Users|home|var|etc|app|opt|usr|tmp)/[^\s]+|site-packages)", re.I),
    # Raw JSON / provider error dumps / internal diagnostics
    re.compile(r'"error"\s*:\s*\{', re.I),
    re.compile(r"\b(?:status_code\s*=|provider_code\s*=|RESOURCE_EXHAUSTED|MODEL_GATEWAY_FAILURE|check the backend error log)\b", re.I),
    re.compile(r"<html[\s>]|<!doctype\s+html", re.I),
)


@dataclass(frozen=True)
class SanitizedError:
    status_code: int
    code: str
    category: str
    message: str
    correlation_id: str


def new_correlation_id(prefix: str = "err") -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def redact_sensitive(text: str | None) -> str:
    """Redact API keys, passwords, tokens, DSNs, and headers from text before logging."""
    if not text:
        return ""
    cleaned = str(text)
    for env_name in _ENV_SECRET_NAMES:
        val = os.getenv(env_name, "").strip()
        if len(val) >= 8:
            cleaned = cleaned.replace(val, "<redacted_env>")
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def is_unsafe_error_text(text: str | None) -> bool:
    """Return True if text appears to contain internal technical details or secrets."""
    if not text or not isinstance(text, str):
        return True
    stripped = text.strip()
    if not stripped:
        return True
    if len(stripped) > 360 or "\n" in stripped:
        return True
    return any(pattern.search(stripped) for pattern in _UNSAFE_USER_PATTERNS)


def sanitize_user_message(message: Any, fallback: str = DEFAULT_USER_ERROR) -> str:
    """Return a safe user-facing message, falling back when raw/technical text is detected."""
    if message is None:
        return fallback
    text = str(message).strip()
    if not text or is_unsafe_error_text(text):
        return fallback
    return text


def log_server_error(
    exc: BaseException | None,
    *,
    correlation_id: str,
    category: str,
    code: str,
    stage: str = "http_request",
    provider: str | None = None,
    operation: str | None = None,
    extra_detail: str | None = None,
) -> None:
    """Log full redacted diagnostic details server-side for developers."""
    exc_type = type(exc).__name__ if exc is not None else "None"
    raw_msg = extra_detail or (str(exc) if exc is not None else "")
    redacted_msg = redact_sensitive(raw_msg)[:1500]
    tb_text = ""
    if exc is not None:
        try:
            tb_text = redact_sensitive("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))[:4000]
        except Exception:
            tb_text = "<traceback unavailable>"
    LOG.error(
        "atlas_error correlation_id=%s code=%s category=%s stage=%s provider=%s operation=%s "
        "exception_type=%s detail=%r%s",
        correlation_id,
        code,
        category,
        stage,
        provider or "none",
        operation or "unknown",
        exc_type,
        redacted_msg,
        f"\n{tb_text}" if tb_text else "",
    )


def classify_exception(
    exc: BaseException,
    *,
    correlation_id: str | None = None,
    stage: str = "http_request",
) -> SanitizedError:
    """Map an arbitrary backend exception to a stable code, HTTP status, and safe message."""
    cid = correlation_id or new_correlation_id()
    exc_name = type(exc).__name__

    # LLM / AI provider failures
    if exc_name == "ModelGatewayError":
        cat = str(getattr(exc, "category", "") or "").lower()
        if cat == "rate_limit":
            return SanitizedError(429, "AI_PROVIDER_RATE_LIMIT", "ai_provider", SAFE_MESSAGES["AI_PROVIDER_RATE_LIMIT"], cid)
        if cat in {"timeout", "deadline"}:
            return SanitizedError(504, "AI_PROVIDER_TIMEOUT", "ai_provider", SAFE_MESSAGES["AI_PROVIDER_TIMEOUT"], cid)
        return SanitizedError(502, "AI_PROVIDER_ERROR", "ai_provider", SAFE_MESSAGES["AI_PROVIDER_ERROR"], cid)

    # Execution budget / deadline exceeded
    if exc_name == "BudgetExceeded":
        code = str(getattr(exc, "code", None) or "ANALYSIS_TIMEOUT")
        return SanitizedError(504, code, "timeout", SAFE_MESSAGES["ANALYSIS_TIMEOUT"], cid)

    # Missing / unavailable datasource schema
    if exc_name == "SchemaUnavailableError":
        msg = sanitize_user_message(str(exc), SAFE_MESSAGES["SCHEMA_UNAVAILABLE"])
        return SanitizedError(503, "SCHEMA_UNAVAILABLE", "schema", msg, cid)

    # Database / SQL execution failures
    if isinstance(exc, (SQLAlchemyError, DBAPIError, sqlite3.Error)) or exc_name in {
        "DBIntegrityError",
        "SQLReferenceError",
        "SQLSyntaxVerificationError",
        "RelationshipVerificationError",
        "ResultVerificationError",
    }:
        return SanitizedError(502, "DATABASE_ERROR", "database", SAFE_MESSAGES["DATABASE_ERROR"], cid)

    # Email / SMTP failures
    if isinstance(exc, smtplib.SMTPException) or stage == "email_send":
        return SanitizedError(502, "EMAIL_DELIVERY_ERROR", "email", SAFE_MESSAGES["EMAIL_DELIVERY_ERROR"], cid)

    # Known domain validation / access / not-found errors
    if exc_name == "DocumentValidationError":
        msg = sanitize_user_message(str(exc), SAFE_MESSAGES["FILE_UPLOAD_ERROR"])
        return SanitizedError(400, "FILE_UPLOAD_ERROR", "upload", msg, cid)

    if exc_name == "AuthError":
        msg = sanitize_user_message(str(exc), SAFE_MESSAGES["VALIDATION_ERROR"])
        return SanitizedError(400, "VALIDATION_ERROR", "validation", msg, cid)

    if exc_name == "DashboardAccessError":
        msg = sanitize_user_message(str(exc), SAFE_MESSAGES["FORBIDDEN"])
        return SanitizedError(403, "FORBIDDEN", "authorization", msg, cid)

    if exc_name in {"DashboardNotFoundError", "ResultUnavailable", "KnowledgeStoreError"}:
        msg = sanitize_user_message(str(exc), SAFE_MESSAGES["NOT_FOUND"])
        return SanitizedError(404, "NOT_FOUND", "not_found", msg, cid)

    # Stage-specific fallback for unexpected errors
    if stage in {"schema_discovery", "schema_enrichment"}:
        return SanitizedError(502, "SCHEMA_ERROR", "schema", SAFE_MESSAGES["SCHEMA_ERROR"], cid)
    if stage in {"file_upload", "knowledge_upload"}:
        return SanitizedError(500, "FILE_UPLOAD_ERROR", "upload", SAFE_MESSAGES["FILE_UPLOAD_ERROR"], cid)
    if stage in {"sql_generation", "qwen_interpretation", "email_draft"}:
        return SanitizedError(502, "AI_PROVIDER_ERROR", "ai_provider", SAFE_MESSAGES["AI_PROVIDER_ERROR"], cid)
    if stage in {"sql_execution", "database_query"}:
        return SanitizedError(502, "DATABASE_ERROR", "database", SAFE_MESSAGES["DATABASE_ERROR"], cid)

    return SanitizedError(500, "INTERNAL_ERROR", "internal", DEFAULT_USER_ERROR, cid)


def _code_for_http_status(status_code: int, detail: str) -> tuple[str, str]:
    lower = detail.lower()
    if status_code == 401:
        if "expired" in lower or "signed out" in lower:
            return "AUTH_SESSION_EXPIRED", SAFE_MESSAGES["AUTH_SESSION_EXPIRED"]
        if "invalid" in lower or "password" in lower or "email" in lower:
            return "AUTH_INVALID_CREDENTIALS", SAFE_MESSAGES["AUTH_INVALID_CREDENTIALS"]
        return "AUTH_REQUIRED", SAFE_MESSAGES["AUTH_REQUIRED"]
    if status_code == 403:
        return "FORBIDDEN", SAFE_MESSAGES["FORBIDDEN"]
    if status_code == 404:
        return "NOT_FOUND", SAFE_MESSAGES["NOT_FOUND"]
    if status_code == 409:
        return "CONFLICT", SAFE_MESSAGES["CONFLICT"]
    if status_code == 413:
        return "PAYLOAD_TOO_LARGE", SAFE_MESSAGES["PAYLOAD_TOO_LARGE"]
    if status_code == 429:
        return "RATE_LIMITED", SAFE_MESSAGES["RATE_LIMITED"]
    if status_code == 400:
        return "VALIDATION_ERROR", SAFE_MESSAGES["VALIDATION_ERROR"]
    if status_code == 422:
        return "VALIDATION_ERROR", SAFE_MESSAGES["VALIDATION_ERROR"]
    if status_code == 504:
        return "ANALYSIS_TIMEOUT", SAFE_MESSAGES["ANALYSIS_TIMEOUT"]
    if status_code in {502, 503}:
        return "AI_PROVIDER_ERROR", SAFE_MESSAGES["AI_PROVIDER_ERROR"]
    return "INTERNAL_ERROR", DEFAULT_USER_ERROR


def error_response_payload(err: SanitizedError) -> dict[str, Any]:
    """Build backwards-compatible FastAPI JSON error payload with correlation metadata."""
    return {
        "detail": err.message,
        "error": {
            "code": err.code,
            "category": err.category,
            "message": err.message,
            "correlation_id": err.correlation_id,
        },
    }


def _format_validation_errors(errors: list[dict[str, Any]]) -> str:
    """Convert Pydantic validation errors into a safe, actionable message without raw values."""
    if not errors:
        return SAFE_MESSAGES["VALIDATION_ERROR"]
    first = errors[0]
    loc = [str(part) for part in (first.get("loc") or ()) if part not in {"body", "query", "path"}]
    field_name = loc[-1].replace("_", " ") if loc else "input"
    err_type = str(first.get("type") or "")
    if err_type == "missing":
        return f"Missing required field: {field_name}."
    if "string_too_short" in err_type:
        return f"The {field_name} field cannot be empty."
    if "string_too_long" in err_type:
        return f"The {field_name} field is too long."
    if "greater_than" in err_type or "less_than" in err_type:
        return f"The {field_name} value is out of the allowed range."
    if "literal_error" in err_type or "enum" in err_type:
        return f"Invalid value for {field_name}."
    if "uuid" in err_type:
        return f"Invalid identifier format for {field_name}."
    if "int_parsing" in err_type or "float_parsing" in err_type:
        return f"The {field_name} field must be a valid number."
    return f"Invalid value for {field_name}. Please check your input and try again."


def install_exception_handlers(app: FastAPI) -> None:
    """Register centralized FastAPI exception handlers and correlation ID support."""

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        cid = getattr(request.state, "correlation_id", None) or new_correlation_id()
        raw_detail = exc.detail if isinstance(exc.detail, str) else ""
        code, fallback = _code_for_http_status(exc.status_code, raw_detail)

        if exc.status_code >= 500:
            safe_msg = fallback
            log_server_error(
                exc,
                correlation_id=cid,
                category="http_server_error",
                code=code,
                stage="http_request",
                operation=f"{request.method} {request.url.path}",
                extra_detail=raw_detail,
            )
        else:
            safe_msg = sanitize_user_message(raw_detail, fallback)
            if raw_detail and safe_msg != raw_detail.strip():
                log_server_error(
                    exc,
                    correlation_id=cid,
                    category="sanitized_client_error",
                    code=code,
                    stage="http_request",
                    operation=f"{request.method} {request.url.path}",
                    extra_detail=raw_detail,
                )

        sanitized = SanitizedError(
            status_code=exc.status_code,
            code=code,
            category="client_error" if exc.status_code < 500 else "server_error",
            message=safe_msg,
            correlation_id=cid,
        )
        headers = dict(getattr(exc, "headers", None) or {})
        headers["X-Correlation-ID"] = cid
        return JSONResponse(status_code=exc.status_code, content=error_response_payload(sanitized), headers=headers)

    from agent.gemini_qwen_pipeline import SchemaUnavailableError

    @app.exception_handler(SchemaUnavailableError)
    async def _schema_unavailable_handler(request: Request, exc: SchemaUnavailableError) -> JSONResponse:
        cid = getattr(request.state, "correlation_id", None) or new_correlation_id()
        sanitized = classify_exception(exc, correlation_id=cid, stage="schema_discovery")
        log_server_error(
            exc,
            correlation_id=cid,
            category=sanitized.category,
            code=sanitized.code,
            stage="schema_discovery",
            operation=f"{request.method} {request.url.path}",
            extra_detail=f"reason={getattr(exc, 'reason', 'unknown')}",
        )
        return JSONResponse(
            status_code=sanitized.status_code,
            content=error_response_payload(sanitized),
            headers={"X-Correlation-ID": cid},
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        cid = getattr(request.state, "correlation_id", None) or new_correlation_id()
        safe_msg = _format_validation_errors(list(exc.errors()))
        sanitized = SanitizedError(
            status_code=422,
            code="VALIDATION_ERROR",
            category="validation",
            message=safe_msg,
            correlation_id=cid,
        )
        return JSONResponse(
            status_code=422,
            content=error_response_payload(sanitized),
            headers={"X-Correlation-ID": cid},
        )

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        cid = getattr(request.state, "correlation_id", None) or new_correlation_id()
        path = request.url.path
        stage = "http_request"
        if path.startswith("/api/schema"):
            stage = "schema_discovery"
        elif path.startswith("/api/email/send"):
            stage = "email_send"
        elif path.startswith("/api/email/draft"):
            stage = "email_draft"
        elif path.startswith("/api/files") or "/knowledge/documents" in path:
            stage = "file_upload"

        sanitized = classify_exception(exc, correlation_id=cid, stage=stage)
        log_server_error(
            exc,
            correlation_id=cid,
            category=sanitized.category,
            code=sanitized.code,
            stage=stage,
            provider=getattr(exc, "provider", None),
            operation=f"{request.method} {path}",
        )
        return JSONResponse(
            status_code=sanitized.status_code,
            content=error_response_payload(sanitized),
            headers={"X-Correlation-ID": cid},
        )
