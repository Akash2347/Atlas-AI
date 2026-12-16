"""Authoritative SQLAlchemy schema definition for Atlas AI application tables."""
from __future__ import annotations

from sqlalchemy import (
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    UniqueConstraint,
    text,
)

METADATA = MetaData()

users = Table(
    "users",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", Text, nullable=False),
    Column("email", Text, nullable=False, unique=True),
    Column("password_hash", Text, nullable=False),
    Column("role", Text, nullable=False, server_default="analyst"),
    Column("created_at", Text, nullable=False),
    Column("sql_provider", Text, nullable=False, server_default="nvidia"),
    Column("sql_model", Text, nullable=True),
)

user_sessions = Table(
    "user_sessions",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("token_hash", Text, nullable=False, unique=True),
    Column("created_at", Text, nullable=False),
    Column("expires_at", Text, nullable=False),
    Column("revoked_at", Text, nullable=True),
)
Index("idx_user_sessions_user", user_sessions.c.user_id)

chats = Table(
    "chats",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", Text, nullable=False, server_default="New Chat"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Column("user_id", Integer, nullable=True),
)

messages = Table(
    "messages",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("chat_id", Integer, ForeignKey("chats.id", ondelete="CASCADE"), nullable=False),
    Column("role", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("result_json", Text, nullable=True),
    Column("plan_json", Text, nullable=True),
    Column("created_at", Text, nullable=False),
)

database_connections = Table(
    "database_connections",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("label", Text, nullable=False),
    Column("host", Text, nullable=False),
    Column("port", Integer, nullable=False),
    Column("username", Text, nullable=False),
    Column("database_name", Text, nullable=False),
    Column("schema_name", Text, nullable=False, server_default=""),
    Column("password_enc", Text, nullable=False),
    Column("dialect", Text, nullable=False, server_default="mssql"),
    Column("target_fingerprint", Text, nullable=False, server_default=""),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False, server_default=""),
    UniqueConstraint("user_id", "label", name="uq_database_connections_user_label"),
)

email_accounts = Table(
    "email_accounts",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", Integer, nullable=False),
    Column("email", Text, nullable=False),
    Column("smtp_host", Text, nullable=False),
    Column("smtp_port", Integer, nullable=False),
    Column("password_enc", Text, nullable=False),
    Column("is_default", Integer, nullable=False, server_default="0"),
    Column("created_at", Text, nullable=False),
    UniqueConstraint("user_id", "email", name="uq_email_accounts_user_email"),
)

dashboards = Table(
    "dashboards",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("owner_user_id", Integer, nullable=False),
    Column("chat_id", Integer, nullable=True),
    Column("message_id", Integer, nullable=True),
    Column("request_id", Text, nullable=True),
    Column("title", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("source_ids_json", Text, nullable=False, server_default="[]"),
    Column("active_version", Integer, nullable=False, server_default="1"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Column("deleted_at", Text, nullable=True),
)
Index("idx_dashboards_owner_chat", dashboards.c.owner_user_id, dashboards.c.chat_id, dashboards.c.updated_at.desc())
Index(
    "idx_dashboards_owner_request",
    dashboards.c.owner_user_id,
    dashboards.c.request_id,
    unique=True,
    sqlite_where=text("request_id IS NOT NULL AND deleted_at IS NULL"),
    postgresql_where=text("request_id IS NOT NULL AND deleted_at IS NULL"),
)

dashboard_versions = Table(
    "dashboard_versions",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("dashboard_id", Text, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False),
    Column("version_number", Integer, nullable=False),
    Column("definition_json", Text, nullable=False),
    Column("filters_json", Text, nullable=False, server_default="[]"),
    Column("layout_json", Text, nullable=False, server_default="[]"),
    Column("change_summary", Text, nullable=False, server_default=""),
    Column("created_by_user_id", Integer, nullable=False),
    Column("created_at", Text, nullable=False),
    UniqueConstraint("dashboard_id", "version_number", name="uq_dashboard_versions_dash_ver"),
)

dashboard_widgets = Table(
    "dashboard_widgets",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("dashboard_id", Text, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False),
    Column("version_number", Integer, nullable=False),
    Column("widget_key", Text, nullable=False),
    Column("widget_type", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("question", Text, nullable=False, server_default=""),
    Column("source_id", Text, nullable=True),
    Column("sql_text", Text, nullable=True),
    Column("sql_parameters_json", Text, nullable=False, server_default="[]"),
    Column("dialect", Text, nullable=True),
    Column("visualization_json", Text, nullable=False, server_default="{}"),
    Column("config_json", Text, nullable=False, server_default="{}"),
    Column("layout_json", Text, nullable=False, server_default="{}"),
    Column("drilldown_json", Text, nullable=False, server_default="{}"),
    Column("last_result_id", Text, nullable=True),
    Column("last_status", Text, nullable=False, server_default="pending"),
    Column("last_error", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)
Index("idx_dashboard_widgets_dash_ver", dashboard_widgets.c.dashboard_id, dashboard_widgets.c.version_number)

dashboard_permissions = Table(
    "dashboard_permissions",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("dashboard_id", Text, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False),
    Column("user_id", Integer, nullable=False),
    Column("role", Text, nullable=False, server_default="viewer"),
    Column("granted_by", Integer, nullable=False),
    Column("created_at", Text, nullable=False),
    UniqueConstraint("dashboard_id", "user_id", name="uq_dashboard_permissions_dash_user"),
)

dashboard_refresh_history = Table(
    "dashboard_refresh_history",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("dashboard_id", Text, ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False),
    Column("widget_id", Text, nullable=True),
    Column("triggered_by_user_id", Integer, nullable=False),
    Column("status", Text, nullable=False),
    Column("widgets_succeeded", Integer, nullable=False, server_default="0"),
    Column("widgets_failed", Integer, nullable=False, server_default="0"),
    Column("duration_ms", Integer, nullable=False, server_default="0"),
    Column("created_at", Text, nullable=False),
)

dashboard_user_preferences = Table(
    "dashboard_user_preferences",
    METADATA,
    Column("dashboard_id", Text, ForeignKey("dashboards.id", ondelete="CASCADE"), primary_key=True),
    Column("user_id", Integer, primary_key=True),
    Column("display_currency", Text, nullable=True),
    Column("rate_date", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)

dashboard_filter_cache = Table(
    "dashboard_filter_cache",
    METADATA,
    Column("cache_key", Text, primary_key=True),
    Column("tenant_id", Text, nullable=False),
    Column("user_id", Integer, nullable=False),
    Column("dashboard_id", Text, nullable=False),
    Column("widget_key", Text, nullable=False),
    Column("source_id", Text, nullable=False),
    Column("version_number", Integer, nullable=False),
    Column("result_id", Text, nullable=False),
    Column("meta_json", Text, nullable=False),
    Column("created_at", Float, nullable=False),
    Column("expires_at", Float, nullable=False),
)
Index("idx_filter_cache_dash", dashboard_filter_cache.c.dashboard_id, dashboard_filter_cache.c.user_id, dashboard_filter_cache.c.widget_key)

dashboard_profile_cache = Table(
    "dashboard_profile_cache",
    METADATA,
    Column("cache_key", Text, primary_key=True),
    Column("owner_scope", Text, nullable=False),
    Column("source_key", Text, nullable=False),
    Column("table_name", Text, nullable=False),
    Column("structural_fingerprint", Text, nullable=False),
    Column("profile_json", Text, nullable=False),
    Column("computed_at", Float, nullable=False),
    Column("expires_at", Float, nullable=False),
)
Index("idx_profile_cache_owner_source", dashboard_profile_cache.c.owner_scope, dashboard_profile_cache.c.source_key)

schema_workspace_layouts = Table(
    "schema_workspace_layouts",
    METADATA,
    Column("tenant_id", Text, primary_key=True),
    Column("user_id", Integer, primary_key=True),
    Column("scope_key", Text, primary_key=True),
    Column("layout_json", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

analytical_metadata = Table(
    "analytical_metadata",
    METADATA,
    Column("user_id", Integer, primary_key=True),
    Column("version", Integer, nullable=False),
    Column("payload", Text, nullable=False),
)

datasource_documents = Table(
    "datasource_documents",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("datasource_id", Text, nullable=False),
    Column("original_filename", Text, nullable=False),
    Column("stored_filename", Text, nullable=False),
    Column("file_ext", Text, nullable=False),
    Column("file_size", Integer, nullable=False),
    Column("file_hash", Text, nullable=False),
    Column("version_number", Integer, nullable=False, server_default="1"),
    Column("status", Text, nullable=False, server_default="uploading"),
    Column("match_status", Text, nullable=False, server_default=""),
    Column("match_score", Float, nullable=False, server_default="0.0"),
    Column("match_report_json", Text, nullable=False, server_default="{}"),
    Column("last_valid_version", Integer, nullable=False, server_default="0"),
    Column("source_removed", Integer, nullable=False, server_default="0"),
    Column("source_removed_at", Text, nullable=False, server_default=""),
    Column("knowledge_deleted", Integer, nullable=False, server_default="0"),
    Column("knowledge_deleted_at", Text, nullable=False, server_default=""),
    Column("error_message", Text, nullable=False, server_default=""),
    Column("last_processed_at", Text, nullable=False, server_default=""),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("idx_ds_docs_scope", datasource_documents.c.user_id, datasource_documents.c.datasource_id)

datasource_knowledge_versions = Table(
    "datasource_knowledge_versions",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("datasource_id", Text, nullable=False),
    Column("document_id", Text, nullable=False),
    Column("version_number", Integer, nullable=False),
    Column("file_hash", Text, nullable=False),
    Column("target_fingerprint", Text, nullable=False, server_default=""),
    Column("schema_fingerprint", Text, nullable=False, server_default=""),
    Column("match_status", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("is_active", Integer, nullable=False, server_default="0"),
    Column("extracted_json", Text, nullable=False, server_default="{}"),
    Column("relationships_json", Text, nullable=False, server_default="[]"),
    Column("summary_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
)
Index(
    "idx_ds_kver_scope",
    datasource_knowledge_versions.c.user_id,
    datasource_knowledge_versions.c.datasource_id,
    datasource_knowledge_versions.c.document_id,
    datasource_knowledge_versions.c.version_number,
)

datasource_active_knowledge = Table(
    "datasource_active_knowledge",
    METADATA,
    Column("user_id", Integer, primary_key=True),
    Column("datasource_id", Text, primary_key=True),
    Column("knowledge_version", Integer, nullable=False, server_default="0"),
    Column("target_fingerprint", Text, nullable=False, server_default=""),
    Column("schema_fingerprint", Text, nullable=False, server_default=""),
    Column("stale", Integer, nullable=False, server_default="0"),
    Column("stale_reason", Text, nullable=False, server_default=""),
    Column("merged_json", Text, nullable=False, server_default="{}"),
    Column("conflicts_json", Text, nullable=False, server_default="[]"),
    Column("source_count", Integer, nullable=False, server_default="0"),
    Column("updated_at", Text, nullable=False),
)

security_audit_log = Table(
    "security_audit_log",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", Integer, nullable=True),
    Column("event_type", Text, nullable=False),
    Column("datasource_id", Text, nullable=False, server_default=""),
    Column("document_id", Text, nullable=False, server_default=""),
    Column("outcome", Text, nullable=False),
    Column("details_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
)
Index("idx_audit_user_time", security_audit_log.c.user_id, security_audit_log.c.created_at.desc())

query_history = Table(
    "query_history",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("timestamp", Text, nullable=False),
    Column("question", Text, nullable=False),
    Column("conversation_id", Text, nullable=True),
    Column("source_id", Text, nullable=True),
    Column("stage", Text, nullable=False),
    Column("attempt", Integer, nullable=False, server_default="0"),
    Column("dialect", Text, nullable=True),
    Column("sql_text", Text, nullable=False, server_default=""),
    Column("execution_status", Text, nullable=False, server_default=""),
    Column("error", Text, nullable=True),
)
Index("idx_query_history_time", query_history.c.timestamp.desc())
