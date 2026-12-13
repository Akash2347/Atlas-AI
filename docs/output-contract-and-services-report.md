# Output contracts, requirement coverage and configured services

Implementation and deterministic regression checks are complete. **Fresh live
Qwen/OmniSQL generation and production SQL execution remain blocked in this agent
environment.** The report distinguishes these from successful fixture execution.
No model, endpoint, credential, TLS option, timeout or context setting was changed.

## Exact incident replay

Both complete responses and their prompts were recovered for request
`4fad6ca9-4078-4edf-8feb-dfcaa33816e1`. The investigation written before application
edits is in `docs/output-contract-investigation.md`.

| Item | First response | Repair response |
| --- | --- | --- |
| Request fingerprint | `4ee928de950b778ffcc5ea452013af33c7feabc93d6a985128f630d1fce30599` | `6cd6344e77a399e603fd09cabe77a64b1c93523da4ed28d8f0f91c44e3377652` |
| Metric input | Lowercase `order_total`, subsequently corrected by existing unique-case repair | Physical `Order_Total` |
| Aggregate | `SUM(DISTINCT ...)`, no grouping | Same |
| Executable fields | `total_revenue` only | Same |
| Missing contract field | `restaurant_location` | Same |
| Missing requirement | Dimension `req_8a0cd7ae768d` | Same |
| Ordering/limit | Descending `total_revenue`, limit 5 | Same |
| Contract cap | Absent in response; server inferred 1 before verification | Model echoed `max_rows:1` |

The metric requirement is `req_6a1b5790cae3`. Both graphs have
`s0 -> n1 aggregate -> n2 sort -> n3 limit`. The source is the discovered SQL
Server table `Restaurant_Sales`; its inspected columns include
`Restaurant_Location` and `Order_Total`. It has no supplied entity key,
relationship or verified metric definition. These names are incident evidence,
not production mappings or special cases added to Atlas.

Verification correctly rejected a missing dimension destroyed by global
aggregation. Compact decoding did not drop a supplied grouping: neither response
supplied one. However, implementation defects contributed:

* The compact explicit aggregate grammar forced `distinct:true`, biasing the
  model toward a calculation that changes repeated numeric-value weighting.
* A one-row cap was inferred from an invalid global aggregate and fed into repair.
* Missing-field and coverage failures lacked a responsible node or exact missing
  field. The original repair-context operations map was empty.
* The contract projection builder only handled exact-name subsets. It did not
  consistently restore omitted bag projections or track uniquely proved case
  aliases through requirement outputs.
* Coverage primarily unioned annotation IDs. This both missed legitimate
  implementations without repeated annotations and permitted annotations to
  stand in for certain missing executable semantics.

The exact replay is saved in `artifacts/output-contract-recorded-replay.json`.
Both unchanged proposals **still fail**, as they should. Each now reports the
missing field and dimension requirement at **n1**, with its immediate source
columns and empty grouping. Unsupported DISTINCT weighting is a separate
`defined_metric` failure. The next request is a scoped `atlas.patch.v1` for
`n1,n2,n3`, with source `s0` frozen, explicit boundary schema, original requirements,
contract, lineage and exact failure evidence. No grouping or calculation is
silently invented to turn those responses into a successful answer.

## Contract and coverage corrections

Canonical IR remains `AnalyticalPlan` **2.1**. The compact transport now requires
an explicit `group_by` for aggregate proposals; a genuine global aggregate uses
`[]`. Explicit aggregate objects permit ordinary multiplicity as well as
explicit DISTINCT. The prompt explains grouping/renaming and DISTINCT semantics.
An unrequested SUM/AVG DISTINCT without question or applicable grounded metric
evidence is rejected. Existing formula/grain verification still applies.

Contract construction and canonical repair share one projection helper. It
projects available fields in contract order, accepts an exact field or one
uniquely case-matching identity, and preserves the requested alias. Requirement
output names follow that proved alias only when the same requirement explicitly
associates the contract field. Ambiguous bindings, duplicate aliases, absent
fields and explicitly required extra outputs remain errors. An omitted field can
be carried through an ordinary bag-projection tail; aggregation and DISTINCT
remain barriers. No raw field is resurrected across aggregation.

The server no longer infers contract row caps from an unverified compact plan.
Actual sort/limit operations remain executable and verified. Model-supplied row
caps still undergo the existing requested/proven-bound checks.

Coverage checks executable value paths and operation semantics, rather than
requiring repeated tags. Dimensions need a surviving source identity or an
established date grouping; metrics need a nonliteral measure; calculations need
an executable transformation; filters/comparisons need predicates over columns;
ranking needs ordering/ranking operations. Existing question-level checks still
verify grouping, metric formulas, reference populations, filter values, sorting,
selection counts, joins, NULLs and relationship evidence. Labels and constant
outputs cannot stand in for those operation kinds. Unknown requirement references
and unavailable declared outputs remain invalid.

Local contract/coverage failures identify their blocking operation and can use
the existing bounded patch architecture. Nonfailed source nodes stay frozen.
Physical-reference failures retain schema candidates/relationship bridges already
added by expansion. Every patch runs full typed IR and deterministic verification;
global failures can still require reconstruction. The plan-cache namespace was
updated so older cached structures are re-evaluated under this implementation.

## Ollama transport correction

`agent/ollama_transport.py` supplies shared client-level HTTP headers. Known ngrok
tunnel host suffixes receive `ngrok-skip-browser-warning: true`; no user's domain
is embedded. Local and unrelated remote endpoints have no extra default headers.
Custom domains/authentication can use a JSON object of string headers:

```dotenv
OLLAMA_HTTP_HEADERS={"ngrok-skip-browser-warning":"true"}
```

Explicit configuration overrides an automatic header, case-insensitively. Invalid
header JSON/types fail without echoing configured values. Header values are not
added to normal performance logs or request fingerprints.

Both synchronous Ollama SDK clients and owned asynchronous streaming clients use
the helper. Their discovery, model metadata and other API methods inherit those
client headers. Schema understanding delegates through the same provider. Direct
benchmark `/api/ps` probes also use the helper. SDK transport tests exercise
`/api/tags`, `/api/show`, Qwen and OmniSQL `/api/chat` streams and schema calls.
Qwen2.5-Coder 7B, `omnisql-fast`, streaming, cancellation cleanup, concurrency and
existing deadline settings are preserved.

## Actual SQL Server diagnostics

The saved source was inspected through `DatabaseStore`, without changing it.
Installed drivers include ODBC 17 and **ODBC 18**; the selected ODBC 18 DLL reports
product version **18.6.2.1**. The SQL Server process with PID 9720 is `sqlservr`.
The local SQLEXPRESS service is running. Fresh TCP connection to the saved
`127.0.0.1:1433` succeeds from this process too.

The actual SQLAlchemy-generated ODBC connection string is:

```text
DRIVER={ODBC Driver 18 for SQL Server};Server=127.0.0.1,1433;Database=Restraunts;Trusted_Connection=Yes;Encrypt=yes;TrustServerCertificate=yes;Trusted_Connection=yes
```

The connection uses Windows integrated authentication, with no SQL username or
password. It addresses an explicit TCP port rather than resolving a named
instance through SQL Browser. The repeated `Trusted_Connection` entry comes from
SQLAlchemy plus the existing explicit query option; both values agree. Neither
that setting nor the pre-existing `TrustServerCertificate=yes` was changed.

The complete ODBC error chain is preserved in
`artifacts/configured-services-live.json`. Its leading diagnostics are:

```text
08001 Encryption not supported on the client. (21)
SSL Provider: No credentials are available in the security package (-2146893042)
Client unable to establish connection (21)
```

A generic network/instance message follows these errors. TCP success does not
resolve the client's TLS/security-provider failure. The former diagnosis matched
`08001` before looking at its specific cause and misleadingly called it an
unreachable server. The shared diagnostic helper now reports TLS/security
credential, certificate/identity, encryption and SSPI errors before generic
network SQLSTATEs. It does not change authentication, downgrade drivers, disable
encryption or alter certificate validation. The evidence does not establish a
bad SQL password or a stopped instance.

## Passes and blocked checks

**896 Python tests passed in 134.78 seconds: 0 failures, 0 errors, 0 skips.** This
includes **21 new output/coverage cases and 21 new transport/ODBC cases**.
One pre-existing Starlette/httpx deprecation warning remains. All **6 frontend
streaming tests** passed. Existing SQL generation, SQLGlot, SQL Server dialect,
Excel, multistage/multitable comparisons, source discovery, memory, isolation,
API/SSE and runtime safeguards are covered by the complete existing suite.
The old model-routing test adapter now accepts SDK constructor options and
asserts their exact value; no existing assertion was weakened.

| Check | Result |
| --- | --- |
| Exact incident replay | Both original invalid graphs reproduced; precise failures and local patch context confirmed. |
| Compact-plan verification | Valid grouping, aliases, projections, ordering/limits and semantic coverage pass. |
| SQL Server compilation | Strict IR and SQLGlot artifact verification pass; database execution not demonstrated. |
| Disposable SQLite execution | Real connector/discovery, SQL generation adapter, SQLGlot and result verification pass against an independent oracle. Model responses are scripted. |
| Excel execution | Real dataframe execution/result verification pass against the same oracle; planning response is scripted. |
| Shared HTTP headers | Actual SDK request construction with mock HTTP transport passes all API/stream checks. This verifies header propagation, not ngrok network delivery. |
| SQL TCP connectivity | Pass: saved host and port accept a socket. |
| Saved ODBC session | Blocked: client encryption/security-provider diagnostics above. |
| Fresh Ollama discovery | Attempted with bypass header; blocked by this environment's socket permission restriction, WinError **10013**. |
| Fresh Qwen planning | One actual transport/model-call attempt, zero received tokens; blocked before inference. Recorded schema is labelled as such because live ODBC discovery failed. |
| Fresh OmniSQL generation | One actual transport/model-call attempt, zero received tokens; blocked before inference. Existing verified compiler fallback is not counted as model success. |
| Complete configured live SQL analysis | Blocked by ODBC session establishment; zero production SQL executions. |

The user's successful `/api/tags` call with the ngrok header is consistent with
this change. The agent's WinError 10013 is an access-permission failure in this
execution context, not evidence that Colab/ngrok is down or that the header is
ineffective. The cause chain is recorded. Remote calls are not retried by
increasing timeouts or changing endpoint/TLS settings.

Final fixture observations are in `artifacts/output-contract-execution-traces.json`:

| Fixture backend | Scripted plan + SQL calls | Planning s | Verification s | SQL generation s | Execution s | Total s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| SQLite | 1 + 1 | 0.0071 | 0.0489 | 0.0040 | 0.0436 | 0.1811 |
| Excel | 1 + 0 | 0.0066 | 0.0059 | N/A | 0.0295 | 0.0478 |

Both return the five groups with totals 20,19,17,15,13. Repeated measure values
make incorrect DISTINCT weighting observable. These are execution/correctness
observations, not Qwen or OmniSQL throughput measurements. The fresh blocked live
Qwen attempt took about 0.533 seconds and the separate SQL-model smoke attempt
about 0.366 seconds; neither duration represents successful inference.

## Files changed

| File | Purpose |
| --- | --- |
| `agent/reasoning/planning_wire.py` | Correct aggregate grammar/prompt; use shared contract/projection restoration. |
| `agent/reasoning/requirements.py` | Remove premature inferred caps; local patches freeze sources and include contract; retain physical schema expansion. |
| `agent/reasoning/schema_repairs.py` | Shared exact/unique-case projection, requirement-output alias mapping and mutable-tail guard. |
| `agent/reasoning/tot_controller.py` | Canonical deterministic repair uses shared projection construction and full re-verification. |
| `agent/reasoning/question_operations.py` | Missing ranking labels carry field/blocker evidence and a responsible node. |
| `agent/reasoning/engine.py` | Cache namespace invalidation for revised contracts/coverage. |
| `agent/verification/requirement_coverage.py` | Executable semantic witnesses and exact missing-field diagnostics. |
| `agent/verification/plan_verifier.py` | Integrate semantic coverage/contract diagnostics and DISTINCT-evidence checks. |
| `agent/ollama_transport.py` | Endpoint-aware and configurable shared headers. |
| `agent/llm_provider.py` | Apply shared options to sync and async SDK clients. |
| `config.py` | Optional `OLLAMA_HTTP_HEADERS` setting. |
| `.env.example` | Document automatic ngrok and custom headers. Saved `.env` unchanged. |
| `connectors/connection_diagnostics.py` | Preserve specific ODBC TLS/SSPI causes before generic `08001`. |
| `scripts/benchmark_planner_performance.py` | Apply shared headers to direct Ollama status probes. |
| `scripts/replay_output_contract.py` | Reproduce private saved candidates and next bounded repair context without inference/execution. |
| `scripts/validate_configured_services.py` | Read-only fresh discovery, ODBC diagnostics, Qwen/OmniSQL and complete-analysis validation using saved settings. |
| `tests/test_output_contract_coverage.py` | 21 new contract, aliases, semantics, multistage, isolation and execution/compiler cases. |
| `tests/test_ollama_transport.py` | 21 new header propagation/configuration and diagnostic-precedence cases. |
| `tests/test_local_model_routing.py` | SDK-compatible adapter with exact transport-options assertion. |
| `docs/output-contract-investigation.md` | Pre-edit evidence and root causes. |
| `docs/output-contract-and-services-report.md` | This report. |

## Reproduction

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts\pytest-configured-final --junitxml=artifacts\configured-services-tests.xml
.\.venv\Scripts\python.exe scripts\replay_output_contract.py --request-id 4fad6ca9-4078-4edf-8feb-dfcaa33816e1 --output artifacts\output-contract-recorded-replay.json
.\.venv\Scripts\python.exe scripts\validate_configured_services.py --request-id 4fad6ca9-4078-4edf-8feb-dfcaa33816e1 --output artifacts\configured-services-live.json
```

The last command can run from the user's normal Windows terminal. When saved
source discovery succeeds, it runs the original question through the actual
reasoning engine, configured models, compilation/SQLGlot verification, SQL
execution and result verification. If the ODBC connection fails, it records full
redacted diagnostics and separately labels the model-only smoke checks against
recorded metadata. It never treats compiler fallback as successful OmniSQL output.
Private validation files may contain source names or result rows and should remain
private. A backend restart is required to load the changed clients and planner.

Fresh end-to-end success on the user's running services remains unverified. No
permanent model-semantic correctness or successful production execution is
claimed from scripted tests, blocked requests or recorded invalid-plan replay.
