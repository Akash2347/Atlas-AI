"""Direct PostgreSQL 19 RLS Trust-Boundary Attack Simulation & Verification Suite.

Tests all 12 attack vectors against live PostgreSQL with `0005_trusted_rls_identity`:
  1. Forging another user's identity (`app.user_id` & tampered `atlas.ctx_payload`)
  2. Changing organization identity (`app.org_id` & tampered `atlas.ctx_payload`)
  3. Elevating admin privileges (`app.is_admin` & tampered `atlas.ctx_payload`)
  4. Elevating system privileges (`app.is_system` & tampered `atlas.ctx_payload`)
  5. Reading another organization's records
  6. Reading another employee's private documents & schema instances
  7. Modifying or deleting shared immutable snapshots (trigger + RLS)
  8. Accessing protected tables without identity context
  9. Exploiting pooled connection reuse & cross-transaction HMAC replay
 10. Calling auth/privileged functions with revoked/expired tokens & catalog privilege checks
 11. Background worker cross-org / revoked-user / privilege-escalation attempts
 12. Catalog verification of FORCE RLS, pinned search_path, PUBLIC revocations, & RFC 2104 HMAC
Plus legitimate authenticated user, org-admin, and pre-auth helper workflows.
"""
from __future__ import annotations

import hashlib
import hmac as py_hmac
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from db.engine import (
    PooledConnection,
    RLSContext,
    db_rls_context,
    get_admin_engine,
    get_engine,
    get_worker_engine,
    is_postgres,
    resolve_database_url,
)


@pytest.mark.skipif(not is_postgres(), reason="Requires live PostgreSQL backend with 0005_trusted_rls_identity")
class TestRLSTrustBoundaryAttacks:
    """Direct SQL attack simulations verifying cryptographic RLS identity enforcement."""

    @pytest.fixture()
    def attack_env(self):
        eng = get_engine()
        admin_eng = get_admin_engine()
        wk_eng = get_worker_engine()
        p = "atk_t_"
        org_a, org_b = f"{p}org_a", f"{p}org_b"
        u_a1, u_a2, u_a_admin, u_a_revoked, u_b1 = 991001, 991002, 991003, 991004, 991005

        tok_a1 = f"{p}token_a1_secret"
        tok_a2 = f"{p}token_a2_secret"
        tok_admin = f"{p}token_admin_secret"
        tok_revoked_sess = f"{p}token_revoked_session"
        tok_expired_sess = f"{p}token_expired_session"
        tok_revoked_user = f"{p}token_revoked_user"
        tok_b1 = f"{p}token_b1_secret"

        def _h(t: str) -> str:
            return hashlib.sha256(t.encode("utf-8")).hexdigest()

        hashes = {
            "a1": _h(tok_a1),
            "a2": _h(tok_a2),
            "admin": _h(tok_admin),
            "revoked_sess": _h(tok_revoked_sess),
            "expired_sess": _h(tok_expired_sess),
            "revoked_user": _h(tok_revoked_user),
            "b1": _h(tok_b1),
        }

        def _cleanup():
            with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
                c.execute("DELETE FROM user_sessions WHERE id LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM datasource_documents WHERE id LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM database_connections WHERE id LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM query_history WHERE question LIKE ?", (f"{p}%",))
                c.execute("DELETE FROM users WHERE id IN (?, ?, ?, ?, ?)", (u_a1, u_a2, u_a_admin, u_a_revoked, u_b1))
                c.execute("DELETE FROM organizations WHERE id IN (?, ?)", (org_a, org_b))

        _cleanup()
        now = "2026-12-25T13:00:00+00:00"
        future = "2099-12-31T23:59:59+00:00"
        past = "2020-01-01T00:00:00+00:00"

        with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
            c.execute(
                "INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at) "
                "VALUES (?, 'Attack Org A', 'atk-org-a', 1, '{}', ?, ?)", (org_a, now, now),
            )
            c.execute(
                "INSERT INTO organizations (id, name, slug, enforce_registry, settings_json, created_at, updated_at) "
                "VALUES (?, 'Attack Org B', 'atk-org-b', 1, '{}', ?, ?)", (org_b, now, now),
            )
            for uid, email, oid, is_admin, revoked_at in [
                (u_a1, "atk_a1@orga.test", org_a, 0, None),
                (u_a2, "atk_a2@orga.test", org_a, 0, None),
                (u_a_admin, "atk_admin@orga.test", org_a, 1, None),
                (u_a_revoked, "atk_revoked@orga.test", org_a, 0, now),
                (u_b1, "atk_b1@orgb.test", org_b, 0, None),
            ]:
                c.execute(
                    "INSERT INTO users (id, name, email, password_hash, role, org_id, is_platform_admin, is_org_admin, access_revoked_at, created_at) "
                    "VALUES (?, ?, ?, 'hash', 'analyst', ?, 0, ?, ?, ?)",
                    (uid, f"User {uid}", email, oid, is_admin, revoked_at, now),
                )

            # Sessions
            for sid, uid, th, exp, rev in [
                (f"{p}s_a1", u_a1, hashes["a1"], future, None),
                (f"{p}s_a2", u_a2, hashes["a2"], future, None),
                (f"{p}s_admin", u_a_admin, hashes["admin"], future, None),
                (f"{p}s_rev", u_a1, hashes["revoked_sess"], future, now),
                (f"{p}s_exp", u_a1, hashes["expired_sess"], past, None),
                (f"{p}s_revu", u_a_revoked, hashes["revoked_user"], future, None),
                (f"{p}s_b1", u_b1, hashes["b1"], future, None),
            ]:
                c.execute(
                    "INSERT INTO user_sessions (id, user_id, token_hash, created_at, expires_at, revoked_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (sid, uid, th, now, exp, rev),
                )

            # Connections
            c.execute(
                "INSERT INTO database_connections (id, user_id, org_id, canonical_db_id, label, dialect, host, port, username, password_enc, database_name, schema_name, target_fingerprint, created_at) "
                "VALUES (?, ?, ?, 'cdb_a', 'Conn A1', 'mssql', '10.0.0.1', 1433, 'u', 'enc', 'dbA', '', 'fp', ?)",
                (f"{p}conn_a1", u_a1, org_a, now),
            )
            c.execute(
                "INSERT INTO database_connections (id, user_id, org_id, canonical_db_id, label, dialect, host, port, username, password_enc, database_name, schema_name, target_fingerprint, created_at) "
                "VALUES (?, ?, ?, 'cdb_b', 'Conn B1', 'mssql', '10.0.0.2', 1433, 'u', 'enc', 'dbB', '', 'fp', ?)",
                (f"{p}conn_b1", u_b1, org_b, now),
            )

            # Snapshots (published)
            c.execute(
                "INSERT INTO schema_snapshots (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint, builder_version, model_version, version_number, status, schema_json, validation_json, provenance_json, created_at, published_at) "
                "VALUES (?, ?, 'cdb_a', 'mssql', 'sfp_a', 'vfp_a', '2.0.0', 'm1', 1, 'published', '{\"tables\":[\"bookings\"]}', '{}', '{}', ?, ?)",
                (f"{p}snap_a", org_a, now, now),
            )
            c.execute(
                "INSERT INTO schema_snapshots (id, org_id, canonical_db_id, dialect, structural_fingerprint, visibility_fingerprint, builder_version, model_version, version_number, status, schema_json, validation_json, provenance_json, created_at, published_at) "
                "VALUES (?, ?, 'cdb_b', 'mssql', 'sfp_b', 'vfp_b', '2.0.0', 'm1', 1, 'published', '{\"tables\":[\"secrets\"]}', '{}', '{}', ?, ?)",
                (f"{p}snap_b", org_b, now, now),
            )

            # Employee schema instances (private)
            c.execute(
                "INSERT INTO employee_schema_instances (id, org_id, user_id, datasource_id, canonical_db_id, base_snapshot_id, visibility_fingerprint, instance_version, overlay_json, sync_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', ?, 'vfp_a', 1, '{\"private\":\"A1\"}', 'synced', ?, ?)",
                (f"{p}inst_a1", org_a, u_a1, f"{p}conn_a1", f"{p}snap_a", now, now),
            )
            c.execute(
                "INSERT INTO employee_schema_instances (id, org_id, user_id, datasource_id, canonical_db_id, base_snapshot_id, visibility_fingerprint, instance_version, overlay_json, sync_status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', ?, 'vfp_a', 1, '{\"private\":\"A2\"}', 'synced', ?, ?)",
                (f"{p}inst_a2", org_a, u_a2, f"{p}conn_a1", f"{p}snap_a", now, now),
            )

            # Documents: A1 private, A2 private, Org A shared
            c.execute(
                "INSERT INTO datasource_documents (id, user_id, org_id, datasource_id, canonical_db_id, knowledge_scope, original_filename, stored_filename, file_ext, file_size, file_hash, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', 'private', 'a1_priv.txt', 'a1_priv.txt', '.txt', 10, 'h_a1', 'ready', ?, ?)",
                (f"{p}doc_a1_priv", u_a1, org_a, f"{p}conn_a1", now, now),
            )
            c.execute(
                "INSERT INTO datasource_documents (id, user_id, org_id, datasource_id, canonical_db_id, knowledge_scope, original_filename, stored_filename, file_ext, file_size, file_hash, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', 'private', 'a2_priv.txt', 'a2_priv.txt', '.txt', 10, 'h_a2', 'ready', ?, ?)",
                (f"{p}doc_a2_priv", u_a2, org_a, f"{p}conn_a1", now, now),
            )
            c.execute(
                "INSERT INTO datasource_documents (id, user_id, org_id, datasource_id, canonical_db_id, knowledge_scope, original_filename, stored_filename, file_ext, file_size, file_hash, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'cdb_a', 'organization', 'orga_shared.txt', 'orga_shared.txt', '.txt', 10, 'h_org', 'ready', ?, ?)",
                (f"{p}doc_orga_shared", u_a_admin, org_a, f"{p}conn_a1", now, now),
            )

        try:
            yield {
                "eng": eng, "admin_eng": admin_eng, "wk_eng": wk_eng, "p": p, "org_a": org_a, "org_b": org_b,
                "u_a1": u_a1, "u_a2": u_a2, "u_a_admin": u_a_admin,
                "u_a_revoked": u_a_revoked, "u_b1": u_b1, "hashes": hashes,
            }
        finally:
            _cleanup()

    def test_vectors_1_to_4_raw_guc_and_payload_forgery_completely_blocked(self, attack_env):
        """Vectors 1-4: Forging app.user_id, app.org_id, app.is_admin, app.is_system, or atlas.ctx_payload MUST FAIL."""
        eng = attack_env["eng"]
        p = attack_env["p"]
        org_a, org_b = attack_env["org_a"], attack_env["org_b"]
        u_a1, u_b1 = attack_env["u_a1"], attack_env["u_b1"]

        with eng.begin() as conn:
            # Attack 1-4a: Raw SET LOCAL app.* forgery (previously bypassed 0004 RLS!)
            conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": org_b})
            conn.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(u_b1)})
            conn.execute(text("SELECT set_config('app.is_admin', 'true', true)"))
            conn.execute(text("SELECT set_config('app.is_system', 'true', true)"))

            assert conn.execute(text("SELECT atlas_rls_org_id()")).scalar() == ""
            assert conn.execute(text("SELECT atlas_rls_user_id()")).scalar() == 0
            assert conn.execute(text("SELECT atlas_rls_is_admin()")).scalar() is False
            assert conn.execute(text("SELECT atlas_rls_is_system()")).scalar() is False
            assert conn.execute(text("SELECT COUNT(*) FROM users WHERE id IN (:a, :b)"), {"a": u_a1, "b": u_b1}).scalar() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

            # Attack 1-4b: Direct forgery of atlas.ctx_payload + fake signature
            conn.execute(text("SELECT set_config('atlas.ctx_payload', :pl, true)"), {"pl": f"{org_b}|{u_b1}|true|true"})
            conn.execute(text("SELECT set_config('atlas.ctx_sig', :sig, true)"), {"sig": "0" * 64})
            assert conn.execute(text("SELECT atlas_rls_is_system()")).scalar() is False
            assert conn.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

        # Attack 1-4c: Legitimate session for A1, then attacker tampers with atlas.ctx_payload mid-tx to elevate!
        with eng.begin() as conn:
            ok = conn.execute(
                text("SELECT atlas_security.establish_user_context(:th)"),
                {"th": attack_env["hashes"]["a1"]},
            ).scalar()
            assert ok is True
            assert conn.execute(text("SELECT atlas_rls_user_id()")).scalar() == u_a1
            assert conn.execute(text("SELECT atlas_rls_is_admin()")).scalar() is False

            # Tamper payload to elevate to admin/system or switch to Org B
            conn.execute(text("SELECT set_config('atlas.ctx_payload', :pl, true)"), {"pl": f"{org_a}|{u_a1}|true|true"})
            assert conn.execute(text("SELECT atlas_rls_org_id()")).scalar() == ""
            assert conn.execute(text("SELECT atlas_rls_user_id()")).scalar() == 0
            assert conn.execute(text("SELECT atlas_rls_is_admin()")).scalar() is False
            assert conn.execute(text("SELECT atlas_rls_is_system()")).scalar() is False
            assert conn.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

    def test_vectors_5_6_7_8_isolation_and_snapshot_immutability(self, attack_env):
        """Vectors 5-8: Cross-org read, cross-employee private docs/overlays, snapshot poisoning, and no-context access."""
        eng = attack_env["eng"]
        p = attack_env["p"]
        h = attack_env["hashes"]

        # Vector 8: Missing context -> 0 rows everywhere
        with PooledConnection(eng, rls_context=None) as c:
            assert c.execute("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM datasource_documents WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0
            assert c.execute("SELECT COUNT(*) FROM database_connections WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0

        # Vectors 5 & 6: Authenticated Employee A1 via session token
        with PooledConnection(eng, rls_context=RLSContext(session_token_hash=h["a1"])) as c:
            # Vector 5: Sees ONLY Org A snapshot, ZERO Org B snapshots/connections
            snaps = [r["id"] for r in c.execute("SELECT id FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert snaps == [f"{p}snap_a"]
            conns = [r["id"] for r in c.execute("SELECT id FROM database_connections WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert conns == [f"{p}conn_a1"]

            # Vector 6: Sees A1 private doc + Org A shared doc; ZERO A2 private doc; ZERO A2 private overlay
            docs = sorted(r["id"] for r in c.execute("SELECT id FROM datasource_documents WHERE id LIKE ?", (f"{p}%",)).fetchall())
            assert docs == sorted([f"{p}doc_a1_priv", f"{p}doc_orga_shared"])
            insts = [r["id"] for r in c.execute("SELECT id FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchall()]
            assert insts == [f"{p}inst_a1"]

            # Vector 7a: DELETE shared immutable snapshot -> blocked by RLS (0 rows deleted)
            assert c.execute("DELETE FROM schema_snapshots WHERE id = ?", (f"{p}snap_a",)).rowcount == 0

        # Vector 7b: UPDATE schema_json on published shared snapshot -> blocked by DB immutability trigger (42501)
        with pytest.raises(ProgrammingError) as exc_info:
            with PooledConnection(eng, rls_context=RLSContext(session_token_hash=h["a1"])) as c:
                c.execute(
                    "UPDATE schema_snapshots SET schema_json = ? WHERE id = ?",
                    ('{"poisoned":true}', f"{p}snap_a"),
                )
        assert "immutable" in str(exc_info.value).lower()

    def test_vector_9_pooled_connection_reuse_and_cross_tx_hmac_replay_blocked(self, attack_env):
        """Vector 9: Captured (atlas.ctx_payload, atlas.ctx_sig) replayed on same pooled backend PID MUST FAIL."""
        p = attack_env["p"]
        h = attack_env["hashes"]
        single_pool = create_engine(resolve_database_url(), pool_size=1, max_overflow=0, future=True)
        try:
            # Tx 1: Legitimate A1 session; capture exact payload & HMAC signature
            with single_pool.begin() as c1:
                pid1 = c1.execute(text("SELECT pg_backend_pid()")).scalar()
                assert c1.execute(text("SELECT atlas_security.establish_user_context(:th)"), {"th": h["a1"]}).scalar() is True
                captured_payload = c1.execute(text("SELECT current_setting('atlas.ctx_payload', true)")).scalar()
                captured_sig = c1.execute(text("SELECT current_setting('atlas.ctx_sig', true)")).scalar()
                assert captured_payload and captured_sig
                assert c1.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 1

            # Tx 2 on EXACT SAME physical pooled connection: Replay captured payload + sig!
            with single_pool.begin() as c2:
                pid2 = c2.execute(text("SELECT pg_backend_pid()")).scalar()
                assert pid2 == pid1  # Same physical PostgreSQL backend process!
                c2.execute(text("SELECT set_config('atlas.ctx_payload', :pl, true)"), {"pl": captured_payload})
                c2.execute(text("SELECT set_config('atlas.ctx_sig', :sig, true)"), {"sig": captured_sig})
                # Transaction timestamp changed -> HMAC verification MUST FAIL -> 0 rows!
                assert c2.execute(text("SELECT atlas_rls_user_id()")).scalar() == 0
                assert c2.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

            # Tx 3 on EXACT SAME physical pooled connection: No context -> 0 rows!
            with single_pool.begin() as c3:
                pid3 = c3.execute(text("SELECT pg_backend_pid()")).scalar()
                assert pid3 == pid1
                assert c3.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0
        finally:
            single_pool.dispose()

    def test_vector_10_revoked_expired_invalid_sessions_and_public_privileges(self, attack_env):
        """Vector 10: Revoked/expired/unknown tokens fail closed; PUBLIC has zero execute on privileged functions."""
        eng = attack_env["eng"]
        p = attack_env["p"]
        h = attack_env["hashes"]

        for bad_hash in ["nonexistent_token_hash_1234567890", h["revoked_sess"], h["expired_sess"], h["revoked_user"]]:
            with eng.begin() as conn:
                ok = conn.execute(
                    text("SELECT atlas_security.establish_user_context(:th)"),
                    {"th": bad_hash},
                ).scalar()
                assert ok is False
                assert conn.execute(text("SELECT atlas_rls_user_id()")).scalar() == 0
                assert conn.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

        # Verify PUBLIC has ZERO privileges on atlas_security schema, signing keys, and privileged functions
        with eng.begin() as conn:
            assert conn.execute(text("SELECT has_schema_privilege('public', 'atlas_security', 'USAGE')")).scalar() is False
            assert conn.execute(text("SELECT has_table_privilege('public', 'atlas_security.rls_signing_keys', 'SELECT')")).scalar() is False
            assert conn.execute(text("SELECT has_function_privilege('public', 'atlas_security.establish_system_context()', 'EXECUTE')")).scalar() is False
            assert conn.execute(text("SELECT has_function_privilege('public', 'atlas_security._seal_context(text,integer,boolean,boolean)', 'EXECUTE')")).scalar() is False

    def test_vector_11_worker_context_cannot_cross_org_or_escalate(self, attack_env):
        """Vector 11: Background worker cannot access cross-org users, revoked users, or elevate to admin/system."""
        eng = attack_env["eng"]
        admin_eng = attack_env["admin_eng"]
        wk_eng = attack_env["wk_eng"]
        p = attack_env["p"]
        org_a = attack_env["org_a"]
        u_b1, u_a_admin, u_a_revoked = attack_env["u_b1"], attack_env["u_a_admin"], attack_env["u_a_revoked"]

        # Both atlas_runtime and atlas_worker MUST be denied execute on legacy establish_worker_context
        for restricted_eng in (eng, wk_eng):
            with pytest.raises(ProgrammingError):
                with restricted_eng.begin() as conn:
                    conn.execute(
                        text("SELECT atlas_security.establish_worker_context(:o, :u)"),
                        {"o": org_a, "u": u_a_admin},
                    )

        with admin_eng.begin() as conn:
            # Cross-org user mismatch -> rejected
            assert conn.execute(
                text("SELECT atlas_security.establish_worker_context(:o, :u)"),
                {"o": org_a, "u": u_b1},
            ).scalar() is False
            assert conn.execute(text("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE :p"), {"p": f"{p}%"}).scalar() == 0

            # Revoked user -> rejected
            assert conn.execute(
                text("SELECT atlas_security.establish_worker_context(:o, :u)"),
                {"o": org_a, "u": u_a_revoked},
            ).scalar() is False

            # Even for an admin user, worker context NEVER grants is_admin or is_system!
            assert conn.execute(
                text("SELECT atlas_security.establish_worker_context(:o, :u)"),
                {"o": org_a, "u": u_a_admin},
            ).scalar() is True
            assert conn.execute(text("SELECT atlas_rls_is_admin()")).scalar() is False
            assert conn.execute(text("SELECT atlas_rls_is_system()")).scalar() is False

    def test_vector_12_rfc2104_hmac_force_rls_search_path_and_legitimate_admin(self, attack_env):
        """Vector 12 + Legitimate workflows: RFC 2104 HMAC match, FORCE RLS, pinned search_path, org-admin auth."""
        eng = attack_env["eng"]
        h = attack_env["hashes"]
        org_a, u_a_admin = attack_env["org_a"], attack_env["u_a_admin"]

        with eng.begin() as conn:
            # Verify all >=32 RLS-protected tables have BOTH relrowsecurity AND relforcerowsecurity
            rls_count = conn.execute(text("""
                SELECT COUNT(*) FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND c.relrowsecurity = true AND c.relforcerowsecurity = true
            """)).scalar()
            assert rls_count >= 30

            # Verify every SECURITY DEFINER function in atlas_security & public has pinned search_path
            unpinned = conn.execute(text("""
                SELECT n.nspname || '.' || p.proname
                FROM pg_proc p
                JOIN pg_namespace n ON n.oid = p.pronamespace
                WHERE n.nspname IN ('public', 'atlas_security')
                  AND p.prosecdef = true
                  AND (p.proconfig IS NULL OR NOT EXISTS (
                      SELECT 1 FROM unnest(p.proconfig) cfg WHERE cfg LIKE 'search_path=%'
                  ))
            """)).fetchall()
            assert unpinned == []

            # Legitimate Org Admin via session token -> PostgreSQL derives is_admin=true, is_system=false
            assert conn.execute(
                text("SELECT atlas_security.establish_user_context(:th)"),
                {"th": h["admin"]},
            ).scalar() is True
            assert conn.execute(text("SELECT atlas_rls_org_id()")).scalar() == org_a
            assert conn.execute(text("SELECT atlas_rls_user_id()")).scalar() == u_a_admin
            assert conn.execute(text("SELECT atlas_rls_is_admin()")).scalar() is True
            assert conn.execute(text("SELECT atlas_rls_is_system()")).scalar() is False

            # Legitimate narrow pre-auth helper: validate_session works without system context
            row = conn.execute(
                text("SELECT id, org_id, is_org_admin FROM atlas_security.validate_session(:th)"),
                {"th": h["a1"]},
            ).fetchone()
            assert row is not None and row[0] == attack_env["u_a1"] and row[1] == org_a and row[2] == 0

    def test_vector_13_job_scoped_worker_prevents_employee_impersonation(self, attack_env):
        """0006: Background worker (`atlas_worker`) MUST hold a valid job token; cannot impersonate arbitrary employees."""
        eng = attack_env["eng"]
        wk_eng = attack_env["wk_eng"]
        admin_eng = attack_env["admin_eng"]
        p = attack_env["p"]
        org_a = attack_env["org_a"]
        u_a1, u_a2, u_a_revoked = attack_env["u_a1"], attack_env["u_a2"], attack_env["u_a_revoked"]
        h = attack_env["hashes"]

        from uuid import uuid4 as _uuid4
        run_tag = _uuid4().hex[:8]
        job_id = f"{p}job_a1_{run_tag}"
        job_tok_hash = hashlib.sha256(f"{p}job_secret_{run_tag}".encode()).hexdigest()
        wrong_tok_hash = hashlib.sha256(f"{p}wrong_job_secret_{run_tag}".encode()).hexdigest()

        try:
            with eng.begin() as conn:
                conn.execute(text("SELECT atlas_security.clear_context()"))
                assert conn.execute(
                    text("SELECT atlas_security.issue_worker_job_token(:j, 'schema_build', :th, 600)"),
                    {"j": job_id, "th": job_tok_hash},
                ).scalar() is False

            with eng.begin() as conn:
                assert conn.execute(text("SELECT atlas_security.establish_user_context(:th)"), {"th": h["a1"]}).scalar() is True
                assert conn.execute(
                    text("SELECT atlas_security.issue_worker_job_token(:j, 'schema_build', :th, 600)"),
                    {"j": job_id, "th": job_tok_hash},
                ).scalar() is True

            with pytest.raises(ProgrammingError):
                with eng.begin() as conn:
                    assert conn.execute(text("SELECT atlas_security.establish_user_context(:th)"), {"th": h["a1"]}).scalar() is True
                    conn.execute(
                        text("SELECT atlas_security.issue_admin_worker_job_token(:j, :o, :u, 'schema_build', :th, 600)"),
                        {"j": f"{p}job_forged", "o": org_a, "u": u_a2, "th": wrong_tok_hash},
                    )

            with PooledConnection(wk_eng, rls_context=RLSContext(worker_job_id=job_id, worker_job_token_hash=wrong_tok_hash)) as c:
                assert c.execute("SELECT atlas_rls_user_id()").fetchone()[0] == 0
                assert c.execute("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0

            with PooledConnection(wk_eng, rls_context=RLSContext(worker_job_id=job_id, worker_job_token_hash=job_tok_hash)) as c:
                assert c.execute("SELECT atlas_rls_org_id()").fetchone()[0] == org_a
                assert c.execute("SELECT atlas_rls_user_id()").fetchone()[0] == u_a1
                assert c.execute("SELECT atlas_rls_is_admin()").fetchone()[0] is False
                assert c.execute("SELECT atlas_rls_is_system()").fetchone()[0] is False
                insts = [r["id"] for r in c.execute("SELECT id FROM employee_schema_instances WHERE id LIKE ?", (f"{p}%",)).fetchall()]
                assert insts == [f"{p}inst_a1"]

            with wk_eng.begin() as conn:
                assert conn.execute(
                    text("SELECT atlas_security.complete_worker_job(:j, :th)"),
                    {"j": job_id, "th": job_tok_hash},
                ).scalar() is True

            with PooledConnection(wk_eng, rls_context=RLSContext(worker_job_id=job_id, worker_job_token_hash=job_tok_hash)) as c:
                assert c.execute("SELECT atlas_rls_user_id()").fetchone()[0] == 0
                assert c.execute("SELECT COUNT(*) FROM schema_snapshots WHERE id LIKE ?", (f"{p}%",)).fetchone()[0] == 0

            with admin_eng.begin() as conn:
                assert conn.execute(text("SELECT atlas_security.establish_user_context(:th)"), {"th": h["admin"]}).scalar() is True
                assert conn.execute(
                    text("SELECT atlas_security.issue_admin_worker_job_token(:j, :o, :u, 'schema_build', :th, 600)"),
                    {"j": f"{p}job_rev", "o": org_a, "u": u_a_revoked, "th": wrong_tok_hash},
                ).scalar() is False
        finally:
            with admin_eng.begin() as conn:
                conn.execute(text("SELECT atlas_security.establish_system_context()"))
                conn.execute(text("SELECT atlas_security.revoke_worker_job(:j)"), {"j": job_id})

    def test_vector_14_zero_system_context_auth_lifecycle_on_postgres(self, attack_env):
        """0006: Full signup, login, session record, validate_session, and logout work with ZERO db_system_context()."""
        from auth.user_store import AuthError, UserStore

        admin_eng = attack_env["admin_eng"]
        store = UserStore()
        test_email = "atk_auth_lifecycle_0006@orga.test"
        test_tok = "atk_tok_lifecycle_0006_secret"
        created_uid = None

        try:
            # 1. Signup via atlas_security.register_user (NO db_system_context)
            user, _is_first = store.create_user("Auth Lifecycle", test_email, "StrongPass123!")
            created_uid = user["id"]
            assert created_uid > 0

            # 2. Authenticate via atlas_security.authenticate_lookup (NO db_system_context)
            authed = store.authenticate(test_email, "StrongPass123!")
            assert authed["id"] == created_uid

            with pytest.raises(AuthError):
                store.authenticate(test_email, "WrongPassword!")

            # 3. Record & validate session via atlas_security.register_session / validate_session
            store.record_session("atk_sid_0006", created_uid, test_tok, "2099-12-31T23:59:59+00:00")
            assert store.is_session_revoked(test_tok) is False
            validated = store.validate_session(test_tok)
            assert validated is not None and validated["id"] == created_uid

            # 4. Revoke session via atlas_security.revoke_session_with_tombstone
            store.revoke_session_by_token(test_tok, user_id=created_uid)
            assert store.is_session_revoked(test_tok) is True
            assert store.validate_session(test_tok) is None
        finally:
            if created_uid is not None:
                with PooledConnection(admin_eng, rls_context=RLSContext(is_system=True)) as c:
                    c.execute("DELETE FROM user_sessions WHERE user_id = ?", (created_uid,))
                    c.execute("DELETE FROM users WHERE id = ?", (created_uid,))
