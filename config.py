"""Environment-driven configuration for the AMD Token Lab / Gemini + local Qwen workflow."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")
AUTO_AUTHORIZE_INFERRED = os.getenv("ATLAS_AUTO_AUTHORIZE_INFERRED", "false").strip().lower() in {"1", "true", "yes"}
SUPPORTED_SQL_PROVIDERS = ("amd", "gemini")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip()
GEMINI_PRIMARY_MODEL = os.getenv("GEMINI_PRIMARY_MODEL", GEMINI_MODEL).strip()
GEMINI_MODEL = GEMINI_PRIMARY_MODEL  # compatibility name used by status endpoints
GEMINI_FALLBACK_MODELS = tuple(dict.fromkeys(
    model.strip() for model in os.getenv("GEMINI_FALLBACK_MODELS", "").split(",") if model.strip()
))
GEMINI_FALLBACK_ENABLED = os.getenv("GEMINI_FALLBACK_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
GEMINI_MAX_RETRIES_PER_MODEL = max(0, int(os.getenv("GEMINI_MAX_RETRIES_PER_MODEL", "2")))
GEMINI_RETRY_BASE_DELAY = max(0.0, float(os.getenv("GEMINI_RETRY_BASE_DELAY", "2")))
GEMINI_RETRY_MAX_DELAY = max(GEMINI_RETRY_BASE_DELAY, float(os.getenv("GEMINI_RETRY_MAX_DELAY", "8")))
GEMINI_MAX_TOTAL_ATTEMPTS = max(0, int(os.getenv("GEMINI_MAX_TOTAL_ATTEMPTS", "0")))
GEMINI_TIMEOUT_SECONDS = max(1.0, float(os.getenv("GEMINI_TIMEOUT_SECONDS", "90")))
AMD_API_KEY = os.getenv("AMD_API_KEY", "").strip()
AMD_BASE_URL = os.getenv("AMD_BASE_URL", "https://api.tokenlab.amd.com/v1").rstrip("/")
AMD_MODEL = os.getenv("AMD_MODEL", "DeepSeek-V4.1-Flash").strip() or "DeepSeek-V4.1-Flash"
AMD_TIMEOUT_SECONDS = max(1.0, float(os.getenv("AMD_TIMEOUT_SECONDS", "90")))
_RAW_SQL_PROVIDER = os.getenv("SQL_GENERATION_PROVIDER", "amd").strip().lower()
SQL_GENERATION_PROVIDER = _RAW_SQL_PROVIDER if _RAW_SQL_PROVIDER in SUPPORTED_SQL_PROVIDERS else "amd"
LLM_PROVIDER = SQL_GENERATION_PROVIDER
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "")
OLLAMA_HTTP_HEADERS = os.getenv("OLLAMA_HTTP_HEADERS", "{}")
SQL_PROVIDER_MODELS = {"amd": AMD_MODEL, "gemini": GEMINI_MODEL}


def get_sql_provider_models() -> dict[str, str]:
    """Return currently configured SQL provider models for supported providers only."""
    return {"amd": SQL_PROVIDER_MODELS.get("amd", AMD_MODEL), "gemini": SQL_PROVIDER_MODELS.get("gemini", GEMINI_MODEL)}
QWEN_MODEL = os.getenv("QWEN_MODEL", os.getenv("OLLAMA_SCHEMA_MODEL", ""))
QWEN_TIMEOUT_SECONDS = max(1.0, float(os.getenv("QWEN_TIMEOUT_SECONDS", "120")))
# Compatibility names for existing status consumers; the active SQL path is Gemini.
OLLAMA_SQL_MODEL = ""
OLLAMA_MODEL = GEMINI_MODEL
OLLAMA_SCHEMA_MODEL = QWEN_MODEL
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "2m")
OLLAMA_SCHEMA_KEEP_ALIVE = os.getenv("OLLAMA_SCHEMA_KEEP_ALIVE", "0")
OLLAMA_NUM_CTX = max(1024, int(os.getenv("OLLAMA_NUM_CTX", "4096")))
OLLAMA_SQL_MAX_TOKENS = max(128, int(os.getenv("OLLAMA_SQL_MAX_TOKENS", "1000")))
OLLAMA_SCHEMA_MAX_TOKENS = max(256, int(os.getenv("OLLAMA_SCHEMA_MAX_TOKENS", "1100")))
OLLAMA_INTERPRETATION_MAX_TOKENS = max(256, int(os.getenv("OLLAMA_INTERPRETATION_MAX_TOKENS", "1100")))
OLLAMA_INTERPRETATION_NUM_CTX = max(1024, int(os.getenv("OLLAMA_INTERPRETATION_NUM_CTX", "8192")))
SCHEMA_UNDERSTANDING_ENABLED = os.getenv("SCHEMA_UNDERSTANDING_ENABLED", "true").lower() in ("1", "true", "yes")
SCHEMA_UNDERSTANDING_CACHE_PATH = os.getenv("SCHEMA_UNDERSTANDING_CACHE_PATH", "data/schema_understanding_cache.jsonl")
SQL_GENERATION_SCHEMA_PATH = os.getenv("SQL_GENERATION_SCHEMA_PATH", "data/sql_generation_schema.json")
SQL_REPAIR_ATTEMPTS = max(0, min(2, int(os.getenv("SQL_REPAIR_ATTEMPTS", "3"))))
ANSWER_MODE = os.getenv("ATLAS_ANSWER_MODE", "auto").strip().lower()  
FAST_RESULT_SUMMARY = os.getenv("FAST_RESULT_SUMMARY", "true").lower() in ("1", "true", "yes")
ATLAS_PERFORMANCE_LOGGING = os.getenv("ATLAS_PERFORMANCE_LOGGING", "true").lower() in ("1", "true", "yes")
SCHEMA_CONTEXT_TTL_SECONDS = max(30, int(os.getenv("SCHEMA_CONTEXT_TTL_SECONDS", "86400")))
RESULT_PAGE_SIZE = max(1, min(500, int(os.getenv("ATLAS_RESULT_PAGE_SIZE", "100"))))
# Compatibility name: delivery page size, never an analytical LIMIT.
MAX_RESULT_ROWS = RESULT_PAGE_SIZE
RESULT_BATCH_SIZE = max(1, int(os.getenv("ATLAS_RESULT_BATCH_SIZE", "500")))
RESULT_TTL_SECONDS = max(60, int(os.getenv("ATLAS_RESULT_TTL_SECONDS", "86400")))
EXCHANGE_RATE_URL = os.getenv("ATLAS_EXCHANGE_RATE_URL", "https://api.frankfurter.dev").rstrip("/")
EXCHANGE_RATE_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ATLAS_EXCHANGE_RATE_TIMEOUT_SECONDS", "5")))
EXCHANGE_RATE_CACHE_SECONDS = max(0, int(os.getenv("ATLAS_EXCHANGE_RATE_CACHE_SECONDS", "43200")))
EXCHANGE_RATE_STALE_MAX_SECONDS = max(
    EXCHANGE_RATE_CACHE_SECONDS,
    int(os.getenv("ATLAS_EXCHANGE_RATE_STALE_MAX_SECONDS", "604800")),
)
# Monetary display policy. This is deliberately independent from source-data metadata:
# when a source has no currency metadata, it is an auditable application assumption.
ATLAS_DEFAULT_CURRENCY = os.getenv("ATLAS_DEFAULT_CURRENCY", "INR").strip().upper() or "INR"
DB_PATH = os.getenv("APP_DB_PATH", "data/chat_history.db")
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_POOL_SIZE = max(1, int(os.getenv("DB_POOL_SIZE", "10")))
DB_MAX_OVERFLOW = max(0, int(os.getenv("DB_MAX_OVERFLOW", "20")))
DB_POOL_TIMEOUT = max(1, int(os.getenv("DB_POOL_TIMEOUT", "30")))
DB_POOL_RECYCLE = max(60, int(os.getenv("DB_POOL_RECYCLE", "1800")))

# External analytical datasource pool defaults (configurable per datasource).
DATASOURCE_POOL_SIZE = max(1, int(os.getenv("ATLAS_DATASOURCE_POOL_SIZE", "5")))
DATASOURCE_MAX_OVERFLOW = max(0, int(os.getenv("ATLAS_DATASOURCE_MAX_OVERFLOW", "10")))
DATASOURCE_POOL_TIMEOUT = max(0.5, float(os.getenv("ATLAS_DATASOURCE_POOL_TIMEOUT", "15")))
DATASOURCE_POOL_RECYCLE = max(60, int(os.getenv("ATLAS_DATASOURCE_POOL_RECYCLE", "1800")))
DATASOURCE_MAX_QUEUED_WAITERS = max(1, int(os.getenv("ATLAS_DATASOURCE_MAX_QUEUED_WAITERS", "32")))

# Per-provider concurrency limits (independent so unrelated providers never serialize each other).
ATLAS_AMD_CONCURRENCY = max(1, int(os.getenv("ATLAS_AMD_CONCURRENCY", "10")))
ATLAS_GEMINI_CONCURRENCY = max(1, int(os.getenv("ATLAS_GEMINI_CONCURRENCY", "10")))
ATLAS_QWEN_CONCURRENCY = max(1, int(os.getenv("ATLAS_QWEN_CONCURRENCY", "4")))
ATLAS_PROVIDER_CONNECT_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ATLAS_PROVIDER_CONNECT_TIMEOUT_SECONDS", "10")))

# Inference transport selection ("rust" or "python" rollback).
ATLAS_INFERENCE_TRANSPORT = os.getenv("ATLAS_INFERENCE_TRANSPORT", "").strip().lower()
ATLAS_INFERENCE_URL = os.getenv("ATLAS_INFERENCE_URL", "http://127.0.0.1:8790").strip().rstrip("/")
ATLAS_INFERENCE_TOKEN = os.getenv("ATLAS_INFERENCE_TOKEN", "").strip()
APP_SECRET_KEY = os.getenv("APP_SECRET_KEY", "")


def parse_admin_emails(raw: str | None = None) -> frozenset[str]:
    """Parse comma-separated ATLAS_ADMIN_EMAILS into normalized lowercase emails."""
    source = os.getenv("ATLAS_ADMIN_EMAILS", "") if raw is None else raw
    return frozenset(
        item.strip().lower()
        for item in str(source or "").split(",")
        if item.strip()
    )


def get_admin_emails() -> frozenset[str]:
    """Return currently configured bootstrap Organization Admin emails from environment."""
    return parse_admin_emails()


def is_bootstrap_admin_email(email: str | None) -> bool:
    """Return True if the normalized registered email matches ATLAS_ADMIN_EMAILS."""
    normalized = (email or "").strip().lower()
    if not normalized:
        return False
    return normalized in get_admin_emails()


ATLAS_ADMIN_EMAILS = parse_admin_emails()
ACTIVE_SQL_SOURCE_TYPES = frozenset({"mssql", "mysql"})
ACTIVE_SPREADSHEET_EXTENSIONS = frozenset({".xlsx", ".xls", ".csv"})

# One exploratory policy; all deterministic verification remains mandatory.
ATLAS_REASONING_MAX_CALLS = max(1, int(os.getenv("ATLAS_REASONING_MAX_CALLS", "3")))
ATLAS_SQL_FALLBACK_MAX_CALLS = max(0, min(1, int(os.getenv("ATLAS_SQL_FALLBACK_MAX_CALLS", "1"))))
ATLAS_MAX_ACTIVE_CANDIDATES = max(1, int(os.getenv("ATLAS_MAX_ACTIVE_CANDIDATES", "3")))
ATLAS_ANALYSIS_TIMEOUT_SECONDS = None  # Deprecated setting: no overall request cutoff.
ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ATLAS_MODEL_OPERATION_TIMEOUT_SECONDS", "900")))
ATLAS_MODEL_STALL_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ATLAS_MODEL_STALL_TIMEOUT_SECONDS", "300")))
ATLAS_SQL_GENERATION_MAX_CALLS = max(1, int(os.getenv("ATLAS_SQL_GENERATION_MAX_CALLS", "2")))
ATLAS_SQL_SEMANTIC_EVALUATION_ENABLED = os.getenv("ATLAS_SQL_SEMANTIC_EVALUATION_ENABLED", "false").lower() in {"1", "true", "yes"}
ATLAS_SQL_GENERATION_ENABLED = os.getenv("ATLAS_SQL_GENERATION_ENABLED", "true").lower() in {"1", "true", "yes"}
ATLAS_DB_OPERATION_TIMEOUT_SECONDS = max(1.0, float(os.getenv("ATLAS_DB_OPERATION_TIMEOUT_SECONDS", "900")))
ATLAS_DB_CONNECT_TIMEOUT_SECONDS = max(1, int(os.getenv("ATLAS_DB_CONNECT_TIMEOUT_SECONDS", "15")))
ATLAS_REASONING_MAX_TOKENS = max(512, int(os.getenv("ATLAS_REASONING_MAX_TOKENS", "3000")))
ATLAS_PLANNING_MAX_TOKENS = max(512, int(os.getenv("ATLAS_PLANNING_MAX_TOKENS", str(min(3072, ATLAS_REASONING_MAX_TOKENS)))))
ATLAS_REPAIR_MAX_TOKENS = max(256, int(os.getenv("ATLAS_REPAIR_MAX_TOKENS", "1536")))
ATLAS_PLAN_CACHE_TTL_SECONDS = max(0, int(os.getenv("ATLAS_PLAN_CACHE_TTL_SECONDS", "600")))
ATLAS_CLARIFICATION_TTL_SECONDS = max(60, int(os.getenv("ATLAS_CLARIFICATION_TTL_SECONDS", "86400")))
ATLAS_EXECUTION_RESERVE_SECONDS = max(0.0, float(os.getenv("ATLAS_EXECUTION_RESERVE_SECONDS", "10")))
ATLAS_MIN_REPAIR_SECONDS = max(0.0, float(os.getenv("ATLAS_MIN_REPAIR_SECONDS", "15")))
ATLAS_MIN_MODEL_SECONDS = max(0.0, float(os.getenv("ATLAS_MIN_MODEL_SECONDS", "5")))
ATLAS_REASONING_NUM_CTX = max(1024, int(os.getenv("ATLAS_REASONING_NUM_CTX", "6144")))
OLLAMA_REASONING_KEEP_ALIVE = os.getenv("OLLAMA_REASONING_KEEP_ALIVE", OLLAMA_KEEP_ALIVE)
ATLAS_MODEL_CONCURRENCY = max(1, int(os.getenv("ATLAS_MODEL_CONCURRENCY", "1")))
ATLAS_MODEL_REPETITION_MAX = max(3, int(os.getenv("ATLAS_MODEL_REPETITION_MAX", "3")))
ATLAS_REASONING_REPAIR_TEMPERATURE = max(0.0, min(1.0, float(os.getenv("ATLAS_REASONING_REPAIR_TEMPERATURE", "0.1"))))
ATLAS_MODEL_SEED = int(os.getenv("ATLAS_MODEL_SEED", "0"))

SMTP_TIMEOUT_SECONDS = max(1.0, float(os.getenv("SMTP_TIMEOUT_SECONDS", "30")))
EMAIL_MAX_ATTACHMENT_BYTES = max(1, int(os.getenv("EMAIL_MAX_ATTACHMENT_BYTES", str(20 * 1024 * 1024))))

# Native BI Dashboard configuration (never prefixed with ATLAS_INTENT_).
ATLAS_DASHBOARD_ENABLED = os.getenv("ATLAS_DASHBOARD_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
ATLAS_DASHBOARD_MAX_WIDGETS = max(1, min(16, int(os.getenv("ATLAS_DASHBOARD_MAX_WIDGETS", "12"))))
ATLAS_DASHBOARD_PROFILE_TTL_SECONDS = max(30, int(os.getenv("ATLAS_DASHBOARD_PROFILE_TTL_SECONDS", "1800")))
ATLAS_DASHBOARD_PROFILE_MAX_TABLES = max(1, min(30, int(os.getenv("ATLAS_DASHBOARD_PROFILE_MAX_TABLES", "8"))))
ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE = max(2, min(60, int(os.getenv("ATLAS_DASHBOARD_PROFILE_MAX_COLUMNS_PER_TABLE", "20"))))
ATLAS_DASHBOARD_PROFILE_TOP_K = max(3, min(25, int(os.getenv("ATLAS_DASHBOARD_PROFILE_TOP_K", "10"))))

# Enterprise Schema Intelligence, Reuse & RBAC/ABAC Configuration
from security.security_config import load_security_config as _load_security_config

SECURITY_CONFIG = _load_security_config()
ATLAS_SECURITY_PROFILE = SECURITY_CONFIG.profile
ATLAS_ENFORCE_DB_REGISTRY = SECURITY_CONFIG.enforce_db_registry
ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS = SECURITY_CONFIG.allow_private_db_endpoints
ATLAS_APPROVED_PRIVATE_NETWORKS = SECURITY_CONFIG.approved_private_networks
ATLAS_APPROVED_PRIVATE_HOSTS = SECURITY_CONFIG.approved_private_hosts
ATLAS_REQUIRE_RLS_CONTEXT = SECURITY_CONFIG.require_rls_context
ATLAS_SCHEMA_BUILDER_VERSION = os.getenv("ATLAS_SCHEMA_BUILDER_VERSION", "2.0.0").strip() or "2.0.0"
ATLAS_SCHEMA_BUILDER_CONCURRENCY = max(1, min(16, int(os.getenv("ATLAS_SCHEMA_BUILDER_CONCURRENCY", "4"))))
ATLAS_SCHEMA_MODEL_CONCURRENCY = max(1, min(8, int(os.getenv("ATLAS_SCHEMA_MODEL_CONCURRENCY", "2"))))
ATLAS_SCHEMA_TABLE_TIMEOUT_SECONDS = max(5.0, float(os.getenv("ATLAS_SCHEMA_TABLE_TIMEOUT_SECONDS", "45")))
ATLAS_SCHEMA_TABLE_MAX_RETRIES = max(0, min(5, int(os.getenv("ATLAS_SCHEMA_TABLE_MAX_RETRIES", "2"))))
ATLAS_SCHEMA_BUILD_LEASE_SECONDS = max(15.0, float(os.getenv("ATLAS_SCHEMA_BUILD_LEASE_SECONDS", "120")))
ATLAS_SCHEMA_REUSE_ENABLED = os.getenv("ATLAS_SCHEMA_REUSE_ENABLED", "true").strip().lower() in {"1", "true", "yes"}
ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT = max(1, min(50, int(os.getenv("ATLAS_DASHBOARD_INSPECTION_ROW_LIMIT", "20"))))
ATLAS_DASHBOARD_WIDGET_TIMEOUT_SECONDS = max(5.0, float(os.getenv("ATLAS_DASHBOARD_WIDGET_TIMEOUT_SECONDS", "60")))
ATLAS_DASHBOARD_MAX_CONCURRENCY = max(1, min(6, int(os.getenv("ATLAS_DASHBOARD_MAX_CONCURRENCY", "3"))))
ATLAS_DASHBOARD_INTERPRETATION_MAX_ROWS = max(5, min(50, int(os.getenv("ATLAS_DASHBOARD_INTERPRETATION_MAX_ROWS", "25"))))
