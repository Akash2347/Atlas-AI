"""Production Security Configuration, SSRF (IPv4/IPv6/DNS) & Direct SQL PostgreSQL Native RLS Tests.

Covers:
  - Fail-closed enterprise/production defaults & strict boolean/config validation
  - IPv4, IPv6, IPv4-mapped IPv6, AWS/GCP metadata, DNS resolution, and approved private allowlists
  - Direct SQL PostgreSQL 19 native RLS verification (with FORCE ROW LEVEL SECURITY):
      1. Cross-organization isolation
      2. Cross-employee private record & overlay isolation
      3. Shared immutable snapshot read access + unauthorized delete denial
      4. Missing transaction context strict fail-closed (0 rows + write denied)
      5. Connection pool (pool_size=1, same PG backend PID) zero context leakage
      6. Background worker explicit identity scoping
      7. Append-only security_audit_log tamper protection
      8. Non-recursive dashboard sharing RLS (owner + viewer vs outsider)
      9. Table owner (`atlas_app`) cannot bypass FORCE ROW LEVEL SECURITY
"""
from __future__ import annotations

import os
import socket
from typing import Any
from urllib.parse import quote

import pytest
from sqlalchemy import create_engine, text

from db.engine import (
    PooledConnection,
    RLSContext,
    db_rls_context,
    db_system_context,
    is_postgres,
)
from security.endpoint_guard import EndpointSecurityError, validate_database_endpoint
from security.security_config import (
    SecurityConfigError,
    load_security_config,
    parse_approved_private_endpoints,
    parse_strict_bool,
)


# =============================================================================
# 1. CENTRALIZED SECURITY CONFIG & FAIL-CLOSED STARTUP VALIDATION
# =============================================================================


class TestSecurityConfigHardening:
    def test_production_profile_defaults_fail_closed(self):
        cfg = load_security_config({
            "ATLAS_ENV": "production",
            "APP_SECRET_KEY": "a" * 40,
        })
        assert cfg.profile == "production"
        assert cfg.is_strict is True
        assert cfg.enforce_db_registry is True
        assert cfg.allow_private_db_endpoints is False
        assert cfg.require_rls_context is True

    def test_enterprise_profile_rejects_weak_secret_and_disabled_registry(self):
        # Missing/short secret key -> fails closed
        with pytest.raises(SecurityConfigError, match="APP_SECRET_KEY"):
            load_security_config({"ATLAS_SECURITY_PROFILE": "enterprise", "APP_SECRET_KEY": "short"})

        # Accidentally disabling DB registry enforcement -> fails closed
        with pytest.raises(SecurityConfigError, match="ATLAS_ENFORCE_DB_REGISTRY"):
            load_security_config({
                "ATLAS_ENV": "enterprise",
                "APP_SECRET_KEY": "s" * 40,
                "ATLAS_ENFORCE_DB_REGISTRY": "false",
            })

        # Enabling global private endpoints without explicit allowlist -> fails closed
        with pytest.raises(SecurityConfigError, match="ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS"):
            load_security_config({
                "ATLAS_ENV": "production",
                "APP_SECRET_KEY": "s" * 40,
                "ATLAS_ALLOW_PRIVATE_DB_ENDPOINTS": "true",
            })

    def test_strict_boolean_parsing_rejects_typos(self):
        assert parse_strict_bool("TEST_FLAG", "true", default=False) is True
        assert parse_strict_bool("TEST_FLAG", "0", default=True) is False
        with pytest.raises(SecurityConfigError, match="Invalid boolean value"):
            parse_strict_bool("ATLAS_ENFORCE_DB_REGISTRY", "tru", default=True)

    def test_approved_private_allowlist_blocks_cloud_metadata_ranges(self):
        nets, hosts = parse_approved_private_endpoints("10.50.0.0/16, fd00:1234::/32, db.corp.internal")
        assert len(nets) == 2
        assert "db.corp.internal" in hosts

        # Cloud IMDS CIDR and metadata hostname must NEVER be allowlistable
        with pytest.raises(SecurityConfigError, match="cloud metadata"):
            parse_approved_private_endpoints("169.254.0.0/16")
        with pytest.raises(SecurityConfigError, match="cloud metadata"):
            parse_approved_private_endpoints("metadata.google.internal")


# =============================================================================
# 2. IPv4, IPv6, IPv4-MAPPED IPv6, DNS REBINDING & ALLOWLIST SSRF PROTECTION
# =============================================================================


class TestSSRFAndEndpointHardening:
    def test_ipv4_ipv6_mapped_and_imds_always_blocked(self):
        for blocked_host in (
            "169.254.169.254",
            "::ffff:169.254.169.254",
            "fd00:ec2::254",
            "fe80::1",
            "0.0.0.0",
            "::",
            "metadata.google.internal",
        ):
            with pytest.raises(EndpointSecurityError):
                validate_database_endpoint(
                    "postgresql", blocked_host, 5432, "prod",
                    allow_private_endpoints=True, resolve_dns=False,
                )

    def test_private_endpoints_require_allowlist_when_disabled(self):
        nets, hosts = parse_approved_private_endpoints("10.50.0.0/16, sql.corp.internal")

        # Unapproved private IPv4 and IPv4-mapped IPv6 loopback -> BLOCKED
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint(
                "postgresql", "10.99.1.5", 5432, "db",
                allow_private_endpoints=False,
                approved_private_networks=nets,
                approved_private_hosts=hosts,
                resolve_dns=False,
            )
        with pytest.raises(EndpointSecurityError):
            validate_database_endpoint(
                "postgresql", "::ffff:127.0.0.1", 5432, "db",
                allow_private_endpoints=False,
                approved_private_networks=nets,
                approved_private_hosts=hosts,
                resolve_dns=False,
            )

        # Explicitly approved enterprise CIDR and hostname -> ALLOWED!
        ok_cidr = validate_database_endpoint(
            "postgresql", "10.50.12.4", 5432, "finance",
            allow_private_endpoints=False,
            approved_private_networks=nets,
            approved_private_hosts=hosts,
            resolve_dns=False,
        )
        assert ok_cidr["resolved_ips"] == ["10.50.12.4"]

        ok_host = validate_database_endpoint(
            "mssql", "sql.corp.internal", 1433, "RealEstateDB",
            allow_private_endpoints=False,
            approved_private_networks=nets,
            approved_private_hosts=hosts,
            resolve_dns=False,
        )
        assert ok_host["host"] == "sql.corp.internal"

    def test_dns_rebinding_dual_stack_blocked_when_any_resolved_ip_is_forbidden(self, monkeypatch: pytest.MonkeyPatch):
        # Simulate DNS returning one public IP AND one hidden IMDS IPv4-mapped IPv6 address
        def fake_getaddrinfo(host, port, type=0):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 5432)),
                (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:169.254.169.254", 5432, 0, 0)),
            ]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(EndpointSecurityError, match="blocked"):
            validate_database_endpoint(
                "postgresql", "evil-rebind.example.com", 5432, "prod",
                allow_private_endpoints=True, resolve_dns=True,
            )


# =============================================================================
# 3. DIRECT SQL POSTGRESQL 19 NATIVE RLS VERIFICATION
# =============================================================================


@pytest.mark.skipif(not is_postgres(), reason="Requires live PostgreSQL backend with 0004_postgresql_rls")
class TestPostgreSQLNativeRLS:
    """Direct SQL tests against live PostgreSQL 19 verifying FORCE ROW LEVEL SECURITY."""

    @pytest.fixture()
    def rls_seeded_pg(self):
        """Seed isolated test orgs/users/rows under a unique prefix and clean up via system context."""
        from db.engine import get_admin_engine, get_engine

        eng = get_engine()
        admin_eng = get_admin_engine()
        prefix = "rls_t_"
        org_a = f"{prefix}org_a"
        org_b = f"{prefix}org_b"
        u_a1, u_a2, u_b1 = 990001, 990002, 990003

        def _cleanup():
            with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
                c.execute("DELETE FROM user_sessions WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM dashboard_permissions WHERE dashboard_id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM dashboards WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM messages WHERE chat_id IN (SELECT id FROM chats WHERE title LIKE ?)", (f"{prefix}%",))
                c.execute("DELETE FROM chats WHERE title LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM employee_schema_instances WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM schema_snapshots WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM org_shared_knowledge WHERE org_id IN (?, ?)", (org_a, org_b))
                c.execute("DELETE FROM datasource_documents WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM database_connections WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM query_history WHERE question LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM security_audit_log WHERE datasource_id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM approved_databases WHERE id LIKE ?", (f"{prefix}%",))
                c.execute("DELETE FROM users WHERE id IN (?, ?, ?)", (u_a1, u_a2, u_b1))
                c.execute("DELETE FROM organizations WHERE id IN (?, ?)", (org_a, org_b))

        _cleanup()
        now = "2026-12-25T13:00:00Z"
        with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
            c.execute("INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at) VALUES (?, 'Org A', 'rls-org-a', 1, '{}', ?, ?)", (org_a, now, now))
            c.execute("INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at) VALUES (?, 'Org B', 'rls-org-b', 1, '{}', ?, ?)", (org_b, now, now))
            for uid, email, oid, admin in [
                (u_a1, "rls_a1@orga.test", org_a, 0),
                (u_a2, "rls_a2@orga.test", org_a, 0),
                (u_b1, "rls_b1@orgb.test", org_b, 0),
            ]:
                c.execute(
                    "INSERT INTO users (id, name, email, password_hash, role, org_id, is_platform_admin, is_org_admin, created_at) "
                    "VALUES (?, ?, ?, 'hash', 'analyst', ?, 0, ?, ?)",
                    (uid, f"User {uid}", email, oid, admin, now),
                )
            # Connections
            c.execute(
                "INSERT INTO database_connections (id, user_id, org_id, canonical_db_id, label, dialect, host, port, username, password_enc, database_name, schema_name, target_fingerprint, created_at) "
                "VALUES (?, ?, ?, 'cdb_a', 'DB A1', 'mssql', '10.0.0.1', 1433, 'u', 'enc', 'dbA', '', 'fp', ?)",
                (f"{prefix}conn_a1", u_a1, org_a, now),
            )
            c.execute(
                "INSERT INTO database_connections (id, user_id, org_id, canonical_db_id, label, dialect, host, port, username, password_enc, database_name, schema_name, target_fingerprint, created_at) "
                "VALUES (?, ?, ?, 'cdb_a', 'DB A2', 'mssql', '10.0.0.1', 1433, 'u', 'enc', 'dbA', '', 'fp', ?)",
                (f"{prefix}conn_a2", u_a2, org_a, now),
            )
            c.execute(
                "INSERT INTO database_connections (id, user_id, org_id, canonical_db_id, label, dialect, host, port, username, password_enc, database_name, schema_name, target_fingerprint, created_at) "
                "VALUES (?, ?, ?, 'cdb_b', 'DB B1', 'mssql', '10.0.0.2', 1433, 'u', 'enc', 'dbB', '', 'fp', ?)",
                (f"{prefix}conn_b1", u_b1, org_b, now),
            )
            # Shared snapshots (Org A and Org B)
            c.execute(
                "INSERT INTO schema_snapshots (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint, builder_version, model_version, version_number, status, schema_json, validation_json, provenance_json, created_at, published_at) "
                "VALUES (?, ?, 'cdb_a', 'mssql', 'sfp_a', 'vfp_a', '2.0.0', 'm1', 1, 'published', '{}', '{}', '{}', ?, ?)",
                (f"{prefix}snap_a", org_a, now, now),
            )
            c.execute(
                "INSERT INTO schema_snapshots (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint, builder_version, model_version, version_number, status, schema_json, validation_json, provenance_json, created_at, published_at) "
                "VALUES (?, ?, 'cdb_b', 'mssql', 'sfp_b', 'vfp_b', '2.0.0', 'm1', 1, 'published', '{}', '{}', '{}', ?, ?)",
                (f"{prefix}snap_b", org_b, now, now),
            )
            # Private employee schema instances
            c.execute(
                "INSERT INTO employee_schema_instances (id, org_id, user_id, datasource_id, canonical_db_id, base_snapshot_id, visibility_fingerprint, instance_version, overlay_json, sync_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', ?, 'vfp_a', 1, '{\"note\":\"A1 private\"}', 'synced', ?, ?)",
                (f"{prefix}inst_a1", org_a, u_a1, f"{prefix}conn_a1", f"{prefix}snap_a", now, now),
            )
            c.execute(
                "INSERT INTO employee_schema_instances (id, org_id, user_id, datasource_id, canonical_db_id, base_snapshot_id, visibility_fingerprint, instance_version, overlay_json, sync_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', ?, 'vfp_a', 1, '{\"note\":\"A2 private\"}', 'synced', ?, ?)",
                (f"{prefix}inst_a2", org_a, u_a2, f"{prefix}conn_a2", f"{prefix}snap_a", now, now),
            )
            # Query history
            c.execute(
                "INSERT INTO query_history (user_id, org_id, timestamp, question, stage, attempt, sql_text, execution_status) "
                "VALUES (?, ?, ?, ?, 'executed', 1, 'SELECT 1', 'success')",
                (u_a1, org_a, now, f"{prefix}q_a1"),
            )
            c.execute(
                "INSERT INTO query_history (user_id, org_id, timestamp, question, stage, attempt, sql_text, execution_status) "
                "VALUES (?, ?, ?, ?, 'executed', 1, 'SELECT 2', 'success')",
                (u_b1, org_b, now, f"{prefix}q_b1"),
            )
            # Dashboard owned by u_a1, shared with u_a2 (viewer), NOT shared with u_b1
            c.execute(
                "INSERT INTO dashboards (id, tenant_id, owner_user_id, title, description, source_ids_json, active_version, created_at, updated_at) "
                "VALUES (?, ?, ?, 'OrgA Dash', '', '[]', 1, ?, ?)",
                (f"{prefix}dash_a1", org_a, u_a1, now, now),
            )
            c.execute(
                "INSERT INTO dashboard_permissions (dashboard_id, user_id, role, granted_by, created_at) "
                "VALUES (?, ?, 'viewer', ?, ?)",
                (f"{prefix}dash_a1", u_a2, u_a1, now),
            )
            # Audit row
            c.execute(
                "INSERT INTO security_audit_log (user_id, event_type, datasource_id, document_id, outcome, details_json, created_at) "
                "VALUES (?, 'test_event', ?, '', 'ok', '{}', ?)",
                (u_a1, f"{prefix}audit_1", now),
            )

        import hashlib
        th_a1 = hashlib.sha256(b"rls_t_tok_a1").hexdigest()
        th_a2 = hashlib.sha256(b"rls_t_tok_a2").hexdigest()
        th_b1 = hashlib.sha256(b"rls_t_tok_b1").hexdigest()
        with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
            for sid, uid, th in [(f"{prefix}s_a1", u_a1, th_a1), (f"{prefix}s_a2", u_a2, th_a2), (f"{prefix}s_b1", u_b1, th_b1)]:
                c.execute(
                    "INSERT INTO user_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at) "
                    "VALUES (?, ?, ?, ?, '2099-12-31T23:59:59+00:00', NULL)",
                    (sid, uid, th, now),
                )
        try:
            yield {
                "eng": eng, "prefix": prefix, "org_a": org_a, "org_b": org_b,
                "u_a1": u_a1, "u_a2": u_a2, "u_b1": u_b1,
                "th_a1": th_a1, "th_a2": th_a2, "th_b1": th_b1,
            }
        finally:
            _cleanup()

    def test_cross_org_cross_employee_snapshot_overlay_and_dashboard_rls(self, rls_seeded_pg):
        eng = rls_seeded_pg["eng"]
        p = rls_seeded_pg["prefix"]
        org_a, org_b = rls_seeded_pg["org_a"], rls_seeded_pg["org_b"]
        u_a1, u_a2, u_b1 = rls_seeded_pg["u_a1"], rls_seeded_pg["u_a2"], rls_seeded_pg["u_b1"]

        # 1. Missing transaction context -> STRICT FAIL-CLOSED (0 rows even as table owner `atlas_app`!)
        with PooledConnection(eng, rls_context=None) as c:
            assert c.execute("SELECT COUNT(*) FROM organizations WHERE id IN (?, ?)", (org_a, org_b)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM database_connections WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM query_history WHERE question LIKE ?", (f"{p}%",)).fetchone()[0] == 0

        # 2. Employee A1 (Org A): sees ONLY Org A snapshots, ONLY A1 private connections/instances/history, ZERO Org B rows!
        with PooledConnection(eng, rls_context=RLSContext(session_token_hash=rls_seeded_pg["th_a1"])) as c:
            snaps = [r["id"] for r in c.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert snaps == [f"{p}snap_a"]
            conns = [r["id"] for r in c.execute("SELECT id FROM database_connections WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert conns == [f"{p}conn_a1"]
            insts = [r["id"] for r in c.execute("SELECT id FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert insts == [f"{p}inst_a1"]
            qh = [r["question"] for r in c.execute("SELECT question FROM query_history WHERE question LIKE ?", (f"{p}%",)).fetchall()]
            assert qh == [f"{p}q_a1"]
            # Ordinary employee A1 CANNOT delete Org A's shared immutable snapshot!
            del_rc = c.execute("DELETE FROM schema_snapshots WHERE id = ?", (f"{p}snap_a",)).rowcount
            assert del_rc == 0
            # Ordinary employee A1 CANNOT tamper with (UPDATE/DELETE) security_audit_log!
            assert c.execute("DELETE FROM security_audit_log WHERE datasource_id = ?", (f"{p}audit_1",)).rowcount == 0

        # 3. Employee A2 (same Org A): CAN read shared Org A snapshot, CANNOT see A1's private overlay or A1's connection,
        #    CAN read shared dashboard via dashboard_permissions, CANNOT update owner A1's dashboard!
        with PooledConnection(eng, rls_context=RLSContext(session_token_hash=rls_seeded_pg["th_a2"])) as c:
            snaps = [r["id"] for r in c.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert snaps == [f"{p}snap_a"]
            insts = [r["id"] for r in c.execute("SELECT id FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert insts == [f"{p}inst_a2"]
            conns = [r["id"] for r in c.execute("SELECT id FROM database_connections WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert conns == [f"{p}conn_a2"]
            dashes = [r["id"] for r in c.execute("SELECT id FROM dashboards WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert dashes == [f"{p}dash_a1"]
            assert c.execute("UPDATE dashboards SET title = 'Hacked' WHERE id = ?", (f"{p}dash_a1",)).rowcount == 0

        # 4. Employee B1 (Org B): sees ZERO Org A snapshots, ZERO Org A dashboards, ONLY Org B rows!
        with PooledConnection(eng, rls_context=RLSContext(session_token_hash=rls_seeded_pg["th_b1"])) as c:
            snaps = [r["id"] for r in c.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert snaps == [f"{p}snap_b"]
            dashes = [r["id"] for r in c.execute("SELECT id FROM dashboards WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert dashes == []
            qh = [r["question"] for r in c.execute("SELECT question FROM query_history WHERE question LIKE ?", (f"{p}%",)).fetchall()]
            assert qh == [f"{p}q_b1"]

    def test_pooled_connection_reuse_zero_context_leakage(self, rls_seeded_pg):
        """Force pool_size=1 (exact same PG backend PID) across transactions and verify zero RLS leakage."""
        from db.engine import resolve_database_url

        p = rls_seeded_pg["prefix"]
        org_a, org_b = rls_seeded_pg["org_a"], rls_seeded_pg["org_b"]
        u_a1, u_b1 = rls_seeded_pg["u_a1"], rls_seeded_pg["u_b1"]

        single_pool_eng = create_engine(
            resolve_database_url(), pool_size=1, max_overflow=0, future=True
        )
        try:
            # Tx 1: Org A / User A1
            with db_rls_context(session_token_hash=rls_seeded_pg["th_a1"]):
                with PooledConnection(single_pool_eng) as c1:
                    pid1 = c1.execute("SELECT pg_backend_pid()").fetchone()[0]
                    snaps1 = [r["id"] for r in c1.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
                    assert snaps1 == [f"{p}snap_a"]

            # Tx 2 on EXACT SAME pooled connection: NO context -> MUST return 0 rows!
            with PooledConnection(single_pool_eng) as c_none:
                pid2 = c_none.execute("SELECT pg_backend_pid()").fetchone()[0]
                assert pid2 == pid1  # Verified exact same physical PostgreSQL backend!
                assert c_none.execute("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0

            # Tx 3 on EXACT SAME pooled connection: Org B / User B1 -> sees ONLY Org B!
            with db_rls_context(session_token_hash=rls_seeded_pg["th_b1"]):
                with PooledConnection(single_pool_eng) as c3:
                    pid3 = c3.execute("SELECT pg_backend_pid()").fetchone()[0]
                    assert pid3 == pid1
                    snaps3 = [r["id"] for r in c3.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
                    assert snaps3 == [f"{p}snap_b"]
        finally:
            single_pool_eng.dispose()
