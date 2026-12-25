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
    Column("sql_provider", Text, nullable=False, server_default="amd"),
    Column("sql_model", Text, nullable=True),
    Column("org_id", Text, nullable=True),
    Column("department_id", Text, nullable=True),
    Column("tier_id", Text, nullable=True),
    Column("is_platform_admin", Integer, nullable=False, server_default="0"),
    Column("is_org_admin", Integer, nullable=False, server_default="0"),
    Column("access_revoked_at", Text, nullable=True),
)
Index("idx_users_org", users.c.org_id)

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
    Column("org_id", Text, nullable=True),
    Column("registry_id", Text, nullable=True),
    Column("canonical_db_id", Text, nullable=True),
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
Index("idx_db_connections_org_canonical", database_connections.c.org_id, database_connections.c.canonical_db_id)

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

datasource_documents = Table(
    "datasource_documents",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("user_id", Integer, nullable=False),
    Column("org_id", Text, nullable=True),
    Column("datasource_id", Text, nullable=False),
    Column("canonical_db_id", Text, nullable=True),
    Column("knowledge_scope", Text, nullable=False, server_default="private"),
    Column("approved_by_user_id", Integer, nullable=True),
    Column("approved_at", Text, nullable=True),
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
Index("idx_ds_docs_org_scope", datasource_documents.c.org_id, datasource_documents.c.canonical_db_id, datasource_documents.c.knowledge_scope)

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
    Column("target_user_id", Integer, nullable=True),
    Column("event_type", Text, nullable=False),
    Column("datasource_id", Text, nullable=False, server_default=""),
    Column("document_id", Text, nullable=False, server_default=""),
    Column("outcome", Text, nullable=False),
    Column("details_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
)
Index("idx_audit_user_time", security_audit_log.c.user_id, security_audit_log.c.created_at.desc())
Index("idx_audit_target_user_time", security_audit_log.c.target_user_id, security_audit_log.c.created_at.desc())

query_history = Table(
    "query_history",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", Integer, nullable=True),
    Column("org_id", Text, nullable=True),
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
Index("idx_query_history_user_time", query_history.c.user_id, query_history.c.timestamp.desc())

# =============================================================================
# LAYER 1: ENTERPRISE IDENTITY, CONFIGURABLE TIERS & DATABASE REGISTRY
# =============================================================================

organizations = Table(
    "organizations",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("slug", Text, nullable=False, unique=True),
    Column("enforce_registry", Integer, nullable=False, server_default="0"),
    Column("settings_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)

org_departments = Table(
    "org_departments",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("name", Text, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("created_at", Text, nullable=False),
    UniqueConstraint("org_id", "name", name="uq_org_departments_org_name"),
)

org_tiers = Table(
    "org_tiers",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("name", Text, nullable=False),
    Column("rank", Integer, nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("created_at", Text, nullable=False),
    UniqueConstraint("org_id", "name", name="uq_org_tiers_org_name"),
)
Index("idx_org_tiers_org_rank", org_tiers.c.org_id, org_tiers.c.rank)

approved_databases = Table(
    "approved_databases",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("name", Text, nullable=False),
    Column("classification", Text, nullable=False, server_default="internal"),
    Column("min_tier_rank", Integer, nullable=True),
    Column("dialect", Text, nullable=False),
    Column("host", Text, nullable=False, server_default=""),
    Column("port", Integer, nullable=False, server_default="0"),
    Column("database_name", Text, nullable=False),
    Column("schema_name", Text, nullable=False, server_default=""),
    Column("canonical_db_id", Text, nullable=False),
    Column("access_policy_json", Text, nullable=False, server_default="{}"),
    Column("is_active", Integer, nullable=False, server_default="1"),
    Column("registered_by_user_id", Integer, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    UniqueConstraint("org_id", "name", name="uq_approved_databases_org_name"),
)
Index("idx_approved_db_org_canonical", approved_databases.c.org_id, approved_databases.c.canonical_db_id)

database_access_grants = Table(
    "database_access_grants",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("registry_id", Text, ForeignKey("approved_databases.id", ondelete="CASCADE"), nullable=False),
    Column("subject_type", Text, nullable=False),  # 'user' | 'role' | 'department' | 'tier'
    Column("subject_id", Text, nullable=False),
    Column("actions_json", Text, nullable=False, server_default="[]"),
    Column("effect", Text, nullable=False, server_default="allow"),  # 'allow' | 'deny'
    Column("restrictions_json", Text, nullable=False, server_default="{}"),
    Column("granted_by_user_id", Integer, nullable=True),
    Column("revoked_at", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index(
    "idx_db_grants_lookup",
    database_access_grants.c.org_id,
    database_access_grants.c.registry_id,
    database_access_grants.c.subject_type,
    database_access_grants.c.subject_id,
)

# =============================================================================
# LAYERS 3–5: IMMUTABLE SCHEMA SNAPSHOTS, TABLE BUILDS, LEASES & INSTANCES
# =============================================================================

schema_snapshots = Table(
    "schema_snapshots",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, nullable=False),
    Column("canonical_db_id", Text, nullable=False),
    Column("dialect", Text, nullable=False),
    Column("structural_fingerprint", Text, nullable=False),
    Column("visibility_fingerprint", Text, nullable=False),
    Column("builder_version", Text, nullable=False),
    Column("model_version", Text, nullable=False),
    Column("version_number", Integer, nullable=False, server_default="1"),
    Column("status", Text, nullable=False, server_default="building"),
    Column("schema_json", Text, nullable=False, server_default="{}"),
    Column("validation_json", Text, nullable=False, server_default="{}"),
    Column("provenance_json", Text, nullable=False, server_default="{}"),
    Column("created_at", Text, nullable=False),
    Column("published_at", Text, nullable=True),
    Column("superseded_at", Text, nullable=True),
)
Index(
    "idx_schema_snapshots_lookup",
    schema_snapshots.c.org_id,
    schema_snapshots.c.canonical_db_id,
    schema_snapshots.c.structural_fingerprint,
    schema_snapshots.c.visibility_fingerprint,
    schema_snapshots.c.status,
)

schema_table_builds = Table(
    "schema_table_builds",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("snapshot_id", Text, ForeignKey("schema_snapshots.id", ondelete="CASCADE"), nullable=False),
    Column("org_id", Text, nullable=False),
    Column("canonical_db_id", Text, nullable=False),
    Column("table_name", Text, nullable=False),
    Column("table_fingerprint", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("duration_ms", Float, nullable=False, server_default="0.0"),
    Column("metadata_json", Text, nullable=False, server_default="{}"),
    Column("error_message", Text, nullable=True),
    Column("updated_at", Text, nullable=False),
)
Index("idx_schema_table_builds_snap", schema_table_builds.c.snapshot_id, schema_table_builds.c.table_name)

schema_build_leases = Table(
    "schema_build_leases",
    METADATA,
    Column("lease_key", Text, primary_key=True),
    Column("owner_id", Text, nullable=False),
    Column("snapshot_id", Text, nullable=True),
    Column("status", Text, nullable=False, server_default="active"),
    Column("acquired_at", Float, nullable=False),
    Column("expires_at", Float, nullable=False),
    Column("heartbeat_at", Float, nullable=False),
)

employee_schema_instances = Table(
    "employee_schema_instances",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, nullable=False),
    Column("user_id", Integer, nullable=False),
    Column("datasource_id", Text, nullable=False),
    Column("canonical_db_id", Text, nullable=False),
    Column("base_snapshot_id", Text, ForeignKey("schema_snapshots.id", ondelete="RESTRICT"), nullable=False),
    Column("visibility_fingerprint", Text, nullable=False),
    Column("instance_version", Integer, nullable=False, server_default="1"),
    Column("overlay_json", Text, nullable=False, server_default="{}"),
    Column("sync_status", Text, nullable=False, server_default="synced"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    UniqueConstraint("org_id", "user_id", "datasource_id", name="uq_emp_schema_inst_org_user_ds"),
)
Index("idx_emp_schema_inst_user", employee_schema_instances.c.org_id, employee_schema_instances.c.user_id)

# =============================================================================
# LAYER 6: APPROVED ORGANIZATION-WIDE DOCUMENT KNOWLEDGE
# =============================================================================

org_shared_knowledge = Table(
    "org_shared_knowledge",
    METADATA,
    Column("org_id", Text, primary_key=True),
    Column("canonical_db_id", Text, primary_key=True),
    Column("knowledge_version", Integer, nullable=False, server_default="0"),
    Column("schema_fingerprint", Text, nullable=False, server_default=""),
    Column("merged_json", Text, nullable=False, server_default="{}"),
    Column("conflicts_json", Text, nullable=False, server_default="[]"),
    Column("source_doc_ids_json", Text, nullable=False, server_default="[]"),
    Column("updated_at", Text, nullable=False),
)

# =============================================================================
# LAYER 7: ORGANIZATIONAL FILE REGISTRY, FILE GRANTS & ANALYTICAL USAGE EVENTS
# =============================================================================

org_file_resources = Table(
    "org_file_resources",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("owner_user_id", Integer, nullable=False),
    Column("filename", Text, nullable=False),
    Column("original_filename", Text, nullable=False),
    Column("file_ext", Text, nullable=False),
    Column("resource_type", Text, nullable=False),  # 'excel' | 'csv'
    Column("file_size", Integer, nullable=False, server_default="0"),
    Column("file_hash", Text, nullable=False, server_default=""),
    Column("canonical_file_id", Text, nullable=False, server_default=""),
    Column("storage_relpath", Text, nullable=False, server_default=""),
    Column("sheets_json", Text, nullable=False, server_default="[]"),
    Column("columns_json", Text, nullable=False, server_default="{}"),
    Column("is_active", Integer, nullable=False, server_default="1"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index("idx_org_files_org_canonical", org_file_resources.c.org_id, org_file_resources.c.canonical_file_id)
Index("idx_org_files_org_owner_name", org_file_resources.c.org_id, org_file_resources.c.owner_user_id, org_file_resources.c.filename)

file_access_grants = Table(
    "file_access_grants",
    METADATA,
    Column("id", Text, primary_key=True),
    Column("org_id", Text, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
    Column("file_resource_id", Text, ForeignKey("org_file_resources.id", ondelete="CASCADE"), nullable=False),
    Column("subject_type", Text, nullable=False),  # 'user' | 'role' | 'department' | 'tier'
    Column("subject_id", Text, nullable=False),
    Column("actions_json", Text, nullable=False, server_default="[]"),
    Column("effect", Text, nullable=False, server_default="allow"),  # 'allow' | 'deny'
    Column("restrictions_json", Text, nullable=False, server_default="{}"),
    Column("granted_by_user_id", Integer, nullable=True),
    Column("revoked_at", Text, nullable=True),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
Index(
    "idx_file_grants_lookup",
    file_access_grants.c.org_id,
    file_access_grants.c.file_resource_id,
    file_access_grants.c.subject_type,
    file_access_grants.c.subject_id,
)

resource_usage_events = Table(
    "resource_usage_events",
    METADATA,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("org_id", Text, nullable=False),
    Column("user_id", Integer, nullable=False),
    Column("resource_id", Text, nullable=False),
    Column("resource_kind", Text, nullable=False),  # 'database' | 'file'
    Column("resource_name", Text, nullable=False),
    Column("resource_type", Text, nullable=False),
    Column("activity_type", Text, nullable=False),
    Column("detail", Text, nullable=False, server_default=""),
    Column("table_or_sheet", Text, nullable=False, server_default=""),
    Column("execution_status", Text, nullable=False, server_default="success"),
    Column("created_at", Text, nullable=False),
)
Index("idx_resource_usage_org_user_time", resource_usage_events.c.org_id, resource_usage_events.c.user_id, resource_usage_events.c.created_at.desc())
Index("idx_resource_usage_org_user_res", resource_usage_events.c.org_id, resource_usage_events.c.user_id, resource_usage_events.c.resource_id)
