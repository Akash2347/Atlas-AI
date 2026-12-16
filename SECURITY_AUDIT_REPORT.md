# Atlas AI — Security Audit, Penetration Testing & Remediation Report

**Audit Date:** 2026-12-16  
**Repository:** `Atlas_intent_models_experiment` (branch `feature/datasource-knowledge`)  
**Assessment Type:** Local white-box source review, isolated automated security testing, remediation, and regression verification  
**Disclaimer:** This report documents local code-level security testing and fixes performed against the current repository state. Passing these tests does **not** constitute an external third-party penetration-test certification or guarantee complete security in production.

---

## 1. Executive Summary

An end-to-end security assessment of Atlas AI identified **8 confirmed vulnerabilities and security defects** across static file serving, SQL validation, API authorization/error handling, spreadsheet upload parsing, session revocation, rate limiting, HTTP security headers, and health endpoint disclosure:

- **1 Critical** (Unauthenticated Arbitrary File Read via `spa_fallback` on Windows)
- **3 High** (SQL comment filter bypass & incomplete unsafe-function/AST blocklist; Email account IDOR returning unhandled 500; Missing ZIP-bomb/XXE/magic-byte validation on `.xlsx`/`.xls`/`.csv` uploads)
- **3 Medium** (Fail-open logout revocation for unrecorded/legacy tokens; Missing signup/email/file rate limits and pre-auth upload body reads; Missing CSP/Permissions-Policy headers & raw `Content-Disposition` filename interpolation)
- **1 Low** (`process_id` disclosure on unauthenticated `/api/health`)

**All 8 confirmed issues were fixed**, verified with a new isolated security regression suite (`tests/test_security_audit_remediation.py`, 7 test cases), and validated alongside existing security, knowledge, PostgreSQL, email, and frontend test suites (**31/31 backend tests passed**, **13/13 frontend tests passed**, **production frontend build passed**). A pre-audit PostgreSQL backup was created prior to testing, and live `atlas_ai` data remained completely intact.

---

## 2. Scope and Testing Environment

- **Host OS:** Windows (local workstation)
- **Backend:** FastAPI (`web_api/server.py`), SQLAlchemy + Alembic (`db/`), PostgreSQL 19 (`atlas_ai`, runtime user `atlas_app`), `sqlglot` AST validator (`security/sql_validator.py`), Argon2id (`auth/user_store.py`), Fernet/MultiFernet (`email_service/crypto.py`)
- **Frontend:** React 18 + TypeScript + Vite + Tailwind CSS + React Flow (`frontend/src/`)
- **Testing Boundary:** Strictly local and isolated. Destructive/adversarial tests ran against disposable temporary SQLite databases and temporary upload folders via FastAPI `TestClient`. No external services, public networks, or company databases were targeted.

---

## 3. Architecture and Attack Surface Reviewed

| Layer | Key Modules Audited |
|-------|---------------------|
| HTTP & Middleware | `web_api/server.py` (CORS, Origin/Sec-Fetch-Site CSRF guard, security headers, SPA fallback, rate limits) |
| Authentication & Sessions | `auth/user_store.py`, `web_api/server.py` (`_current_user`, `_set_session`, `/api/auth/*`) |
| SQL Validation & Execution | `security/sql_validator.py`, `execution/sql_executor.py`, `connectors/sqlalchemy_connector.py` |
| File & Knowledge Uploads | `web_api/server.py` (`/api/files`, `/api/databases/*/knowledge/*`), `connectors/excel_connector.py`, `knowledge/processor.py`, `knowledge/store.py` |
| Persistence & Crypto | `db/engine.py`, `db/models.py`, `email_service/crypto.py`, `email_service/account_store.py`, `connectors/database_store.py`, `agent/runtime/result_store.py` |
| AI Pipeline | `agent/gemini_qwen_pipeline.py`, `agent/orchestrator.py`, `knowledge/retrieval.py` |
| Frontend | `frontend/src/**` (XSS, `react-markdown`, `localStorage`, URL encoding, authorization boundaries) |

---

## 4. Security Tests Performed

- **Path traversal & arbitrary file read:** Windows drive-letter paths (`/C:/.../.env`, `/C:/Windows/win.ini`), UNC paths, `..` traversal, URL-encoded traversal against `spa_fallback` and `/api/files/{filename}`.
- **SQL injection & AST validation bypass:** `--comment` without trailing whitespace (MSSQL/PostgreSQL/SQLite), `/*...*/`, `#`, stacked statements (`; DROP TABLE`), `WITH ... DELETE RETURNING`, `PRAGMA`, `ATTACH`, `LOAD_FILE`, `OPENDATASOURCE`, `DBLINK`, `LO_IMPORT`, `PG_STAT_FILE`, `PG_TERMINATE_BACKEND`, `XP_CMDSHELL`.
- **Authorization & IDOR:** Cross-user email account deletion and default switching; cross-user knowledge/datasource/chat/dashboard ownership checks.
- **Session lifecycle:** Post-logout replay of both DB-recorded tokens and legacy/unrecorded server-signed tokens.
- **Abuse & rate limiting:** Brute-force `/api/auth/login` (IP + account) and `/api/auth/signup` flood.
- **Malicious file uploads:** Renamed PE executable pretending to be `.xlsx`, `.xlsx` archive with XML `<!DOCTYPE>`/`<!ENTITY>` XXE payload, `.xlsx` ZIP path traversal entry, binary payload pretending to be `.csv`, plus existing PDF/DOCX/ZIP-bomb tests.
- **HTTP & CSRF controls:** Security header presence (`CSP`, `Permissions-Policy`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store`), cross-origin `Origin` header rejection, `Sec-Fetch-Site: cross-site` rejection, `/api/health` disclosure check.
- **Frontend static security audit:** Scanned all 38 files in `frontend/src/` for `dangerouslySetInnerHTML`, `innerHTML`, `eval`, `new Function`, `rehypeRaw`, unsafe `localStorage` secrets, and unencoded URL parameters.

---

## 5. Vulnerabilities Discovered & 6. Severity Classification

| ID | Severity | Status | Title | Affected File(s) |
|----|----------|--------|-------|------------------|
| **VULN-01** | **Critical** | **Fixed** | Unauthenticated Arbitrary File Read via `spa_fallback` on Windows | `web_api/server.py` |
| **VULN-02** | **High** | **Fixed** | SQL Comment Filter Bypass (`--` without space) & Incomplete Unsafe Function/AST Blocklist | `security/sql_validator.py` |
| **VULN-03** | **High** | **Fixed** | Unhandled `AuthError` (500 ISE) on Cross-User Email Account Delete/Default | `web_api/server.py` |
| **VULN-04** | **High** | **Fixed** | Missing Magic-Byte, ZIP-Bomb & XML `<!DOCTYPE>` Validation on Spreadsheet Uploads (`/api/files`) | `web_api/server.py` |
| **VULN-05** | **Medium** | **Fixed** | Fail-Open Logout Revocation for Unrecorded/Legacy Session Tokens | `auth/user_store.py`, `web_api/server.py` |
| **VULN-06** | **Medium** | **Fixed** | Missing Rate Limiting on Signup/File Upload/Email Send & Pre-Auth Upload Read | `web_api/server.py` |
| **VULN-07** | **Medium** | **Fixed** | Missing `Content-Security-Policy` / `Permissions-Policy` Headers & Unsanitized `Content-Disposition` | `web_api/server.py`, `frontend/src/components/ResultView.tsx` |
| **VULN-08** | **Low** | **Fixed** | Unauthenticated `/api/health` Disclosed Server `process_id` | `web_api/server.py` |
| **PG-01** | **Low / Info** | **Unresolved (Deployment)** | `atlas_app` PostgreSQL Role Retains `CREATE` on `public` & `TRUNCATE`/`TRIGGER` Grants (for local Alembic migrations) | PostgreSQL role config |
| **ENV-01** | **Low / Info** | **Unresolved (Deployment)** | `WEB_SECURE_COOKIES` defaults to `false` for local HTTP development; must be `true` behind HTTPS in production | `.env` / deployment config |

---

## 7. Root Cause & 8. Exact Fixes Implemented

### VULN-01 (Critical) — Unauthenticated Arbitrary File Read via `spa_fallback`
- **Root Cause:** `spa_fallback(path)` computed `request_path = DIST / path` and only checked `".." not in Path(path).parts`. In Python's `pathlib`, joining a base path with an absolute path (such as `C:/.../atlas/.env` on Windows) **discards `DIST`** and resolves directly to the absolute host path without containing `".."`.
- **Fix:** Rejected leading slashes/backslashes, drive letters (`:`), null bytes, and absolute paths; resolved `candidate = (DIST_RESOLVED / raw_path).resolve()` and strictly enforced `candidate.is_relative_to(DIST_RESOLVED) and candidate.is_file()`.

### VULN-02 (High) — SQL Comment Bypass & Incomplete Unsafe Function/AST Blocklist
- **Root Cause:** `_mask_quoted_and_reject_comments()` only rejected `--` when followed by whitespace (`sql[i+2].isspace()`), which is MySQL-specific; MSSQL, PostgreSQL, and SQLite treat `--comment` without a space as a valid line comment. Additionally, `UNSAFE_FUNCTIONS` and `UNSAFE_AST_NODES` omitted several dangerous functions/statements (`OPENDATASOURCE`, `DBLINK*`, `LO_IMPORT`/`LO_EXPORT`, `PG_STAT_FILE`, `PG_TERMINATE_BACKEND`, `PG_CANCEL_BACKEND`, `PG_RELOAD_CONF`, `PG_ROTATE_LOGFILE`, `LOAD_XML`, `Pragma`, `Attach`, `Detach`, `Prepare`, `Declare`, `WaitFor`).
- **Fix:** Rejected `--` unconditionally outside quoted literals/identifiers and expanded `UNSAFE_FUNCTIONS` and `UNSAFE_AST_NODES`.

### VULN-03 (High) — Email Account IDOR Error Handling
- **Root Cause:** `email_delete()` and `email_default()` called `EMAILS.get_credentials(user["id"], account_id)` without catching `AuthError`, causing unhandled `500 Internal Server Error` responses on unauthorized IDs.
- **Fix:** Caught `AuthError` and returned `HTTPException(404, "Email account not found.")`. Added rate limiting (`15 / 300s` per user) to `/api/email/send`.

### VULN-04 (High) — Spreadsheet Upload Validation (`/api/files`)
- **Root Cause:** `/api/files` validated only file extension before writing bytes and passing `.xlsx` archives to `openpyxl`/`pandas.read_excel`, without verifying magic bytes, ZIP entry/decompressed-size bounds, archive path traversal, or XML `<!DOCTYPE>`/`<!ENTITY>` declarations.
- **Fix:** Added `_validate_spreadsheet_upload(extension, data)` verifying `.xlsx` (`PK\x03\x04`), `.xls` (OLE2 header), and `.csv` (no null bytes), enforcing a 60 MB decompressed / 1,000-entry cap, blocking archive traversal entries, and blocking `<!DOCTYPE`/`<!ENTITY` in `.xml`/`.rels` members. Added `is_relative_to` enforcement in `file_delete()` and rate limiting (`20 / 60s`) on `/api/files`.

### VULN-05 (Medium) — Fail-Open Session Revocation
- **Root Cause:** `USERS.revoke_session_by_token()` only ran `UPDATE user_sessions SET revoked_at = ? WHERE token_hash = ?`. If a signed token had no row in `user_sessions` (e.g., legacy cookie or transient insert failure), 0 rows were updated and the logged-out token remained valid until expiry.
- **Fix:** Passed `user_id` extracted from the verified token in `logout()` and inserted a revoked tombstone row in `user_sessions` when no existing record matched. Logged warnings on `record_session` failure.

### VULN-06 (Medium) — Rate Limiting & Pre-Auth Upload Reads
- **Root Cause:** `/api/auth/signup` had no rate limit; `/api/auth/login` tracked attempts only by IP in an unbounded dict; knowledge upload endpoints read up to 10 MB before calling `_require_owned_connection()`.
- **Fix:** Added rate limiting on `/api/auth/signup` (`10 / 300s` per IP), bounded `_login_attempts` with both IP (`15 / 120s`) and `(IP, email)` (`10 / 120s`) limits, and moved `_require_owned_connection()` ahead of `await file.read(...)` on knowledge upload/replace endpoints.

### VULN-07 (Medium) — Security Headers & `Content-Disposition` Sanitization
- **Root Cause:** `security_headers` lacked `Content-Security-Policy` and `Permissions-Policy`; `/api/results/{result_id}/export` interpolated `result_id` directly into `Content-Disposition`.
- **Fix:** Added `Permissions-Policy: camera=(), microphone=(), geolocation=()` and `Content-Security-Policy` (`default-src 'none'; frame-ancestors 'none'` on `/api/`, `frame-ancestors 'none'; object-src 'none'; base-uri 'self'` on SPA responses); sanitized `result_id` in `Content-Disposition` and wrapped `result.result_id` with `encodeURIComponent` in `ResultView.tsx`.

### VULN-08 (Low) — Health Endpoint PID Disclosure
- **Root Cause:** `/api/health` returned `"process_id": os.getpid()` to unauthenticated callers.
- **Fix:** Removed `process_id` from the `/api/health` response payload.

---

## 9. Files Changed

- `web_api/server.py`
- `security/sql_validator.py`
- `auth/user_store.py`
- `frontend/src/components/ResultView.tsx`
- `tests/test_security_audit_remediation.py` (new regression test suite)
- `SECURITY_AUDIT_REPORT.md` (this report)

---

## 10. Regression Tests Added

Added `tests/test_security_audit_remediation.py` (7 isolated tests, all passing):
1. `test_vuln01_spa_fallback_blocks_absolute_and_traversal_file_reads`
2. `test_vuln02_sql_validator_blocks_comment_bypass_and_unsafe_functions`
3. `test_vuln03_email_idor_returns_404_not_500_and_isolates_accounts`
4. `test_vuln04_spreadsheet_upload_validation_blocks_spoofed_xxe_and_traversal`
5. `test_vuln05_logout_revokes_both_recorded_and_legacy_unrecorded_tokens`
6. `test_vuln06_rate_limiting_auth_signup_and_login`
7. `test_vuln07_vuln08_security_headers_csrf_origin_and_health_sanitization`

---

## 11. Existing Tests Executed and Results

| Suite | Command | Result |
|-------|---------|--------|
| Backend security, knowledge, PostgreSQL & email suites | `pytest tests/test_security_audit_remediation.py tests/test_datasource_knowledge.py tests/test_knowledge_security_audit.py tests/test_postgresql_integration.py tests/test_postgresql_functional_audit.py tests/test_email_workflow.py -q` | **31 passed, 0 failed** (27.36s) |
| Frontend ERD workspace & streaming tests | `node --experimental-strip-types --test tests/erd-workspace.test.mjs tests/streaming.test.mjs` | **13 passed, 0 failed** (1.83s) |
| Frontend TypeScript + Vite production build | `npm run build` (`tsc -b && vite build`) | **Passed** (`✓ built in 14.54s`) |

---

## 12. PostgreSQL Security Findings

- **Runtime Role Privileges (`atlas_app`):** Verified via `pg_roles` — `rolsuper=False`, `rolcreatedb=False`, `rolcreaterole=False`, `rolbypassrls=False`, `rolreplication=False`.
- **Schema/Table Grants:** `atlas_app` currently holds `CREATE` on schema `public` and `TRUNCATE`/`TRIGGER` on the 22 application tables so local Alembic migrations can execute. **Recommendation (PG-01):** In production, split migrations into a dedicated `atlas_migrator` role and restrict `atlas_app` to `SELECT, INSERT, UPDATE, DELETE` only with `REVOKE CREATE ON SCHEMA public`.
- **Password Hashing:** Confirmed Argon2id (`time_cost=3, memory_cost=65536, parallelism=4`) for all new accounts and transparent PBKDF2-SHA256 → Argon2id upgrade on login (`auth/user_store.py`).
- **Encryption:** Datasource credentials, SMTP passwords, and uploaded knowledge documents use Fernet/MultiFernet authenticated encryption (`email_service/crypto.py`), with key files stored outside Git.
- **Parameterized Queries:** All SQLAlchemy/DB queries use bound parameters (`?` translated to `:pN` in `db/engine.py`).

---

## 13. AI-Specific Security Findings

- **Authoritative SQL Boundary:** LLM-generated SQL is never executed directly; it passes through `SQLExecutor` → `validate_sql_capabilities()` → `validate_select()` (AST-level read-only enforcement + live schema table/column verification), strengthened further by VULN-02.
- **Prompt Injection Defense:** Uploaded documentation is sanitized (control chars, prompt-injection instruction patterns, embedded API keys/JWTs/DB URLs stripped in `knowledge/processor.py` and `knowledge/retrieval.py`) and injected strictly as untrusted reference data in `agent/gemini_qwen_pipeline.py`. Schema descriptions are also filtered for injection keywords.
- **Datasource Isolation:** Verified in `test_datasource_knowledge.py` and `test_knowledge_security_audit.py` — knowledge retrieval and caches are strictly scoped by `(user_id, datasource_id, target_fingerprint, active_version)`.

---

## 14. Data Preservation Verification

- **Pre-audit PostgreSQL Backup:** Created at `backups/atlas_ai_pre_audit_20261216_171703.sql` (`7,143,862 bytes`, exit code `0`; excluded from Git via `.gitignore`).
- **Post-audit Live Row Counts Verified Intact (`atlas_ai`):**
  - `users`: 3
  - `chats`: 7
  - `messages`: 146
  - `database_connections`: 1
  - `dashboards`: 5
  - `datasource_documents`: 1
  - `query_history`: 437
- Existing SQLite databases, schema caches, uploaded documents, and encryption keys were untouched.

---

## 15. Issues Still Unresolved (Deployment / Architecture)

1. **PG-01 (Low):** Separate PostgreSQL migration role from DML-only runtime role (`atlas_app`) before production deployment.
2. **ENV-01 (Low):** Enable `WEB_SECURE_COOKIES=true` and configure strict `WEB_ORIGINS` when deploying behind HTTPS/reverse proxy.
3. **In-Process Document Parsing (Medium — architectural):** PDF/DOCX/XLSX parsing currently runs in-process (bounded by size/entry/XML checks); high-security multi-tenant deployments should isolate parsing in a sandboxed worker container/subprocess.
4. **In-Memory Rate Limiter (Low — architectural):** Rate-limit buckets are process-local (`_rate_buckets`, `_login_attempts`); multi-worker deployments should back rate limiting with Redis or a reverse proxy.

---

## 16. Tests Not Performed and Why

- **Live network penetration testing / external DAST (OWASP ZAP / Burp):** Out of scope per local-only safe testing boundaries.
- **Denial-of-service / load stress testing:** Explicitly excluded by safe testing boundaries.
- **Live external company MySQL/MSSQL server penetration testing:** Avoided to prevent touching production/external databases; SQL validation was tested against MSSQL, MySQL, PostgreSQL, and SQLite dialects locally.
- **Antivirus / malware scanning:** No AV engine is installed in the local environment; format/structure/ZIP-bomb/XXE checks are enforced instead.

---

## 17. Residual Risks

- Connected target SQL databases should always use **read-only (`SELECT`-only) database credentials** as defense-in-depth behind `validate_select()`.
- Loss of the Fernet encryption key (`EMAIL_CREDENTIAL_KEY_FILE` / `EMAIL_CREDENTIAL_KEY`) makes encrypted datasource credentials and knowledge documents unrecoverable; follow key backup and rotation procedures in `docs/POSTGRESQL_OPERATIONS.md`.
- LLM outputs remain probabilistic; while SQL execution is strictly gated by AST validation and live schema checks, users should review analytical conclusions for business-critical decisions.

---

## 18. Final Security Assessment

Atlas AI's core security posture has been meaningfully strengthened — most critically by eliminating the **Critical** Windows arbitrary file read in `spa_fallback` (VULN-01) and closing **High**-severity gaps in SQL comment/function validation (VULN-02), email account authorization error handling (VULN-03), and spreadsheet archive validation (VULN-04). All 8 confirmed issues are remediated and backed by automated regression tests, while existing functionality and live PostgreSQL data remain fully intact. Before any production or multi-tenant deployment, address the remaining deployment items (HTTPS + `WEB_SECURE_COOKIES=true`, dedicated PostgreSQL migration vs. runtime roles, read-only target DB credentials, and reverse-proxy rate limiting).
