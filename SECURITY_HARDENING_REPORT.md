# Atlas AI — 20 MB Upload Enforcement & Browser-Level Security Hardening Report

**Date:** 2026-12-16  
**Repository:** `Atlas_intent_models_experiment` (branch `feature/datasource-knowledge`)  
**Scope:** Strict 20 MB streaming upload enforcement for datasource knowledge documents (PDF/DOCX), Playwright Chromium browser-level security audit against the live built frontend & FastAPI backend, regression verification, and explicit risk documentation (including deferred Docker/parser isolation).

---

## 1. 20 MB Knowledge Document Upload-Limit Implementation

### Hard Limit: `20 × 1024 × 1024` bytes (`20,971,520` bytes)

| Layer | File | Implementation |
|-------|------|----------------|
| Knowledge Processor | `knowledge/processor.py` | Set `MAX_DOCUMENT_BYTES = 20 * 1024 * 1024`. Kept decompressed archive limits strictly separate (`MAX_UNCOMPRESSED_ZIP_BYTES = 50 * 1024 * 1024`, `MAX_XML_BYTES = 15 * 1024 * 1024`, `MAX_ZIP_MEMBERS = 250`, `MAX_PDF_PAGES = 200`). |
| Wire-Level Streaming Cap (ASGI) | `web_api/server.py` (`_KnowledgeUploadStreamLimitMiddleware`) | Counts **actual received wire bytes** on `POST /api/databases/{id}/knowledge/documents` and `/replace` without trusting `Content-Length`. Aborts immediately once wire bytes exceed `MAX_DOCUMENT_BYTES + 256 KB` (multipart framing headroom) and guarantees an HTTP `413 Payload Too Large` JSON response before Starlette spools oversized bodies. |
| Endpoint Streaming Reader | `web_api/server.py` (`_read_bounded_upload`, `database_knowledge_upload`, `database_knowledge_replace`) | Streams uploaded file bytes in 256 KB chunks up to the exact `20,971,520`-byte cap, rejects anything above with HTTP `413` (`"Document exceeds the 20 MB upload limit."`) before parsing, records a sanitized rejection audit log, and always closes `UploadFile` in `finally:` so temporary spooled files are cleaned up. |
| React Frontend | `frontend/src/components/DatabaseConfigModal.tsx` | Updated `MAX_DOC_BYTES = 20 * 1024 * 1024`, client-side validation error (`exceeds the 20 MB maximum file size`), and UI hint (`Supported formats: PDF and DOCX · Maximum file size: 20 MB`). |
| Unrelated Data Imports | `web_api/server.py` (`/api/files`) | **Untouched** — Excel/CSV spreadsheet imports retain their separate `MAX_UPLOAD_BYTES` (15 MB) flow and independent magic-byte/ZIP-bomb/XXE checks. |
| Reverse Proxy Config | *Not present in repository* | No Nginx/Caddy/Traefik configuration exists in this local repo. For future reverse-proxy deployment, enforce `client_max_body_size 21m;` on knowledge upload locations (leaving sufficient multipart framing margin for a 20 MB file while rejecting larger bodies at the edge). |

### Boundary Verification Results (Actual Execution)
- **Exact `20,971,520` bytes (`20 MB`) valid PDF** → **HTTP 200** (passed size guard, matched schema, extracted & stored knowledge).
- **`20,971,521` bytes (`20 MB + 1 byte`) upload** → **HTTP 413** (`"Document exceeds the 20 MB upload limit."`), rejected before parsing.
- **`20,971,521` bytes (`20 MB + 1 byte`) replacement** → **HTTP 413**, existing active knowledge document remained intact.
- **`21 MB` wire-stream upload** → **HTTP 413**, rejected early by `_KnowledgeUploadStreamLimitMiddleware`.
- **Frontend UI (`20 MB + 1 byte` file selected in Chromium)** → Client-side rejection rendered `"exceeds the 20 MB maximum file size"` immediately before upload.

---

## 2. Browser-Level Security Test Coverage (Playwright Chromium)

Executed real headless Chromium (`Playwright`, `tests/test_playwright_browser_security.py`) against a live isolated `uvicorn` server serving `web_api.server:app` and the freshly compiled `frontend/dist` bundle (backed by a disposable temp SQLite DB, temp upload directory, temp knowledge store, and temp Fernet key).

### Unauthenticated Session Results
| Check | Result |
|-------|--------|
| Visiting `/` unauthenticated renders Auth screen; protected workspace (`New Analysis`) absent | **PASS** |
| Direct `GET` to `/api/auth/me`, `/api/overview`, `/api/chats`, `/api/databases`, `/api/files`, `/api/dashboards`, `/api/email/accounts`, `/api/audit-logs`, `/api/results/{id}`, `/api/results/{id}/export` | **PASS** (all HTTP `401`) |
| Forged/tampered `analyst_session` cookie rejected | **PASS** (HTTP `401`) |
| Path traversal & Windows drive-letter reads (`/{abs}/.env`, `/C:/Windows/win.ini`, `/../../.env`) | **PASS** (SPA HTML only; zero secrets leaked) |
| Security headers on SPA (`/`) & API (`/api/health`) (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Content-Security-Policy`, `Cache-Control: no-store`, no `process_id`) | **PASS** |

### Authenticated Session & Multi-User Isolation Results (User A vs User B Contexts)
| Check | Result |
|-------|--------|
| Real UI signup (with XSS payload in name), session cookie flags (`HttpOnly=True`, `SameSite=Lax`), zero secrets in `localStorage` | **PASS** |
| Session persistence across full browser page reload (`page.reload()`) | **PASS** |
| Light ↔ Dark theme toggle in live Chromium DOM | **PASS** |
| XSS payload in user name (`<img src=x onerror=...>`) & chat title (`<script>...`) across Chat/History views | **PASS** (`window.__atlas_xss === undefined`) |
| Datasource credentials & SMTP passwords excluded from `/api/databases` & `/api/email/accounts` responses | **PASS** |
| Cross-user IDOR (User B → User A): Chats (`GET/PATCH/DELETE`), Files (`DELETE`), Datasources (`DELETE`), Knowledge (`GET/POST/replace/DELETE/learned`), Dashboards (`GET/PATCH/versions/export/DELETE`), Email accounts (`DELETE/default`) | **PASS** (all denied with `403` / `404`) |
| CSRF protections: cross-origin `Origin` header & `Sec-Fetch-Site: cross-site` mutations | **PASS** (all HTTP `403`) |
| Logout & post-logout revoked cookie replay in fresh browser context | **PASS** (HTTP `401`) |
| Knowledge UI displays `Supported formats: PDF and DOCX · Maximum file size: 20 MB` and blocks `20 MB + 1 byte` file client-side | **PASS** |

---

## 3. Vulnerabilities / Bugs Found & Fixed During This Hardening Pass

| ID | Severity | Finding | Root Cause | Fix & Verification |
|----|----------|---------|------------|--------------------|
| **HARD-01** | **Medium** | Oversized `21 MB` multipart upload returned `HTTP 400 Bad Request` instead of `HTTP 413 Payload Too Large` when aborted mid-stream | Starlette's `MultiPartParser` caught the `_UploadTooLargeError` raised inside `_limited_receive()` and converted it into an internal `HTTPException(400, "There was an error parsing the body")` before the ASGI middleware's `except` block could emit `413`. | Updated `_KnowledgeUploadStreamLimitMiddleware._tracking_send()` in `web_api/server.py` so whenever `exceeded` is set, downstream error responses are intercepted and replaced cleanly with HTTP `413` + security headers. Verified in `test_strict_20mb_upload_boundary_and_malicious_uploads`. |
| **HARD-02** | **Low** | Hardcoded `"10 MB"` text in oversized rejection audit logs & frontend modal | Previous 10 MB constant string was duplicated in `web_api/server.py` audit details and `DatabaseConfigModal.tsx`. | Derived audit messages dynamically from `MAX_DOCUMENT_BYTES` and updated `DatabaseConfigModal.tsx` to `20 MB`. |

*(All 8 previously identified vulnerabilities `VULN-01` through `VULN-08` documented in `SECURITY_AUDIT_REPORT.md` remain fixed and verified.)*

---

## 4. Regression & Functional Test Results

| Test Suite | Command | Result |
|------------|---------|--------|
| Playwright browser security + 20 MB boundary + security remediation + datasource knowledge + knowledge security + PostgreSQL integration/audit + email workflow | `pytest tests/test_playwright_browser_security.py tests/test_security_audit_remediation.py tests/test_datasource_knowledge.py tests/test_knowledge_security_audit.py tests/test_postgresql_integration.py tests/test_postgresql_functional_audit.py tests/test_email_workflow.py -v` | **34 passed, 0 failed** (39.61s) |
| Frontend ERD workspace & streaming unit tests | `node --experimental-strip-types --test tests/erd-workspace.test.mjs tests/streaming.test.mjs` | **13 passed, 0 failed** (1.07s) |
| Frontend TypeScript + Vite production build | `npm run build` (`tsc -b && vite build`) | **Passed** (`✓ built in 9.82s`) |
| Live PostgreSQL `atlas_ai` data preservation check | Row counts after all tests (`users=3, chats=7, messages=146, database_connections=1, dashboards=5, datasource_documents=1, query_history=437`) | **Verified intact** |

---

## 5. Failed and Skipped Tests

- **Failed tests:** `0` across all executed suites above.
- **Not executed / Skipped:**
  - `frontend/tests/plain-view.test.mjs` — contains a pre-existing legacy assertion (`plain view has no minimap dependency`) that conflicts with the intentional `MiniMap` component in `PlainView.tsx`; not modified to avoid weakening existing tests.
  - Live external LLM provider calls (NVIDIA/Gemini/OpenAI/AMD) and live external MySQL/MSSQL server queries were not executed against remote systems to respect local-only safe testing boundaries; SQL generation/verification/isolation logic was verified via local automated suites.

---

## 6. Remaining Security Risks (Including Deferred Work)

1. **In-Process Document Parsing — Deferred Docker/Sandbox Isolation (High/Medium Risk):**  
   Per explicit task scope, Docker, container orchestration, and process/sandbox parser isolation were **not** implemented in this phase. PDF (`pypdf`) and DOCX (`zipfile` + `ElementTree`) parsing still executes **inside the main FastAPI application process**. Although mitigated by strict 20 MB raw size streaming caps, 50 MB decompressed ZIP limits, 15 MB XML caps, `<!DOCTYPE>`/`<!ENTITY>` blocking, and signature checks, a zero-day memory-corruption or CPU-exhaustion bug in an underlying parser library would affect the application process. **Future remediation required:** isolate document parsing in a non-root, memory/CPU-bounded worker container or sandboxed subprocess with no network or database access.
2. **Cookie `Secure` Flag for HTTPS (`WEB_SECURE_COOKIES`):** Defaults to `false` for local `http://127.0.0.1` testing; must be set to `true` behind HTTPS in production.
3. **Reverse Proxy Edge Limits:** No reverse proxy config is deployed in this repository; configure edge body limits (`client_max_body_size 21m;`) and edge rate limiting when deploying behind Nginx/Caddy/ALB.
4. **PostgreSQL Runtime vs. Migration Role Separation:** `atlas_app` currently holds `CREATE` on `public` for local Alembic runs; separate into a migration role and DML-only runtime role in production.
5. **Process-Local Rate Limiter:** Rate-limit state is in-memory per process; multi-worker deployments should share rate-limit state in Redis or enforce limits at the reverse proxy.
