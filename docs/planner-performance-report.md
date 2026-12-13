# Planner performance investigation and implementation

The compact planner, stage budgets, schema cache, targeted repairs and diagnostics
are implemented. Token and generated-operation reductions are measured below.
**A successful live latency improvement has not been demonstrated.** The available
endpoint is a local Windows Ollama server, rather than the requested Colab T4;
it showed slow generation and subsequently failed model loading. No endpoint,
model selection, saved `.env`, concurrency limit or configured timeout was changed
for this performance work.

## Investigation and root causes

The traced path is discovery/schema understanding -> source resolution ->
`ReasoningEngine.run` -> deterministic planning/cache lookup ->
`RequirementExtractor.propose` -> schema selection/physical serialization ->
`LLMProvider.generate_analysis` -> owned asynchronous Ollama stream -> structured
parsing -> typed IR -> candidate repair/verification -> SQL compilation ->
OmniSQL proposal/SQLGlot verification -> execution/result verification.
The existing schema-understanding stage already has a persistent, fingerprinted,
verified-hint cache; it was retained.

Diagnostics were added before the baseline inference run. The original comparison
question reproduced the incident: **one Qwen reasoning call, 180.066 seconds,
no SQL call, no execution**. This was the first structured-planning call, not a
SQL-generation, repair or schema-understanding call. The benchmark explicitly
uses a 180-second operation limit in both variants; the saved application limit
is still 300 seconds. The benchmark limits reasoning to one call so a failed
candidate cannot obscure the initial-call measurement.

| Investigation item | Evidence |
| --- | --- |
| Exact request | `artifacts/planner-performance/baseline-comparison-request.json` contains messages, full response grammar, model, seed, streaming flag and Ollama options. Its SHA-256 request fingerprint is `908147a23f705286f9636a3f9db5e137db3695e05cec9c735d7f39aa24b3b498`. |
| Input/output/context | Baseline input estimate 1,550 tokens; output allowance 8,192; actual requested `num_ctx` 16,384; one source/two tables; schema estimate only 254 tokens. It fit admission control. |
| Stream | `stream:true`, `think:false`; first token at 27.812 seconds, followed by 152.203 seconds of observed generation. Received 697 chunks/2,577 characters before cancellation. |
| Actual generated tokens | Unavailable for the timed-out baseline: Ollama never sent final usage counters. The character-based estimate is 645 tokens and is explicitly distinguished from an actual count. |
| Loading versus generation | A separate completed, but invalid, experimental ranking response reported 7.129 seconds loading, 11.545 prompt evaluation, **96.082 generation**, 988 actual prompt tokens and 469 actual generated tokens: about 4.88 generated tokens/second. Slow generation dominated that completed call. |
| Endpoint delay | Baseline `/api/ps` round trip was 0.202 seconds. The effective host is loopback. This does not measure the user's remote ngrok/Colab path. |
| Later loading failures | Server logs show GPU-discovery watchdog timeouts, then failure to allocate a **2,679,209,984-byte CPU/CUDA host buffer** and `llama-server reported out-of-memory during startup`. See `server-loading-evidence.txt`. These later failures happened before any generated token. |
| Repeated malformed JSON | The baseline stream was incomplete at timeout, not repeated JSON regeneration: there was only one call. Experimental compact responses exposed malformed references/grouping and missing metric expressions; the final grammar now requires expressions for aggregate/project/derive nodes, scoped references and canonical operator arities. Invalid candidates were rejected, never executed. |
| Redundant generation | Canonical output asked the model to repeat source objects, typed column wrappers, requirement evidence/clause hashes, grouping projections, types and final projections. These are now reconstructed when their meaning is mechanically established. Semantic aggregation stages remain explicit. |
| Schema duplication | The small timeout fixture had little schema, so schema bulk did not explain its 180 seconds. Larger prompts could include entire relationship components and repeated metadata. Existing relevance/bridge selection is now used earlier when metric bindings establish required sources; cached compact physical metadata and source-address catalogs avoid repeated verbose descriptions. |
| Request isolation | No new cross-request contamination was established. Existing request-local extractors, history relevance checks, question/schema/authorization-scoped plan keys and cached-plan verification remain. New tests cover unrelated requests and fresh data through plan reuse. |

The measured local inference/loading problems are material independent causes.
The changes reduce the work requested of the model; they cannot repair an Ollama
GPU driver, supply missing memory, or establish performance on unavailable T4
hardware. A shorter failed loading attempt is **not** a speed improvement.

## Architectural changes

The transport has an explicit `atlas.compact.v1` version and expands into the
existing `AnalyticalPlan` **2.1**, preserving its operators, graph, compilers and
API. Providers without compact-planning capability retain canonical proposals;
canonical response decoding is retained for migration and existing adapters.
The internal proposal wire is not a frontend/API replacement.

The model still decides metrics, dimensions, predicates, grouping stages,
relationships, comparisons, ordering and output requirements. It emits concise
requirements and compact typed expressions, without reasoning narratives.
Column references are `[operation, exact_column]`; operators use the shared
signature registry. Typed date/window/DISTINCT forms remain supported.

Deterministic construction supplies discovered source nodes from their `s#`
addresses, server-owned clause IDs/evidence, requirement output associations,
same-name grouping projections, inferred output types and the final contract
projection. A join forwards a demanded column only when its immediate owner is
uniquely proved, including a narrowly proved equivalent equality key. It does
not infer joins, formulas, missing operands, populations or business meanings.
Ambiguous or missing fields remain verification failures. The full typed IR,
lineage, dependency, grouping, relationship, clause and result checks still run.

Physical metadata uses the existing bounded/deep-copying cache with an exact
schema fingerprint and schema TTL. Changes to authoritative metadata invalidate
its key. This is not a question-plan or row cache. Existing persistent semantic
schema caching is unchanged. The schema is the stable first prompt field to
allow, without requiring, Ollama prefix reuse. Unrelated history is excluded.

Schema reduction keeps complete selected tables and every shortest inspected
relationship bridge, including tied paths. When source relevance is uncertain,
selection remains conservative. Omitted discovered source addresses stay in a
compact catalog; explicit missing-dependency evidence expands subsequent schema
context. All verified definitions remain available. Capacity rejection includes
the actual estimates and reservation; essential columns are never silently cut.

Stage budgets are separate:

| Stage | Budget/control |
| --- | --- |
| Schema understanding | Existing `OLLAMA_SCHEMA_MAX_TOKENS` (1,100 default), context and verified cache retained. |
| Compact planning | New `ATLAS_PLANNING_MAX_TOKENS`, default min(3,072, legacy reasoning allowance). |
| Targeted repair | New `ATLAS_REPAIR_MAX_TOKENS`, default 1,536. |
| SQL generation | Existing `OLLAMA_SQL_MAX_TOKENS` and verified-plan SQL-size budgeting retained, including context admission. |

Compact context allocation reserves the requested stage output when it fits,
otherwise the admitted available allowance with a minimum useful reservation.
It adds input headroom of half the input estimate plus 128 safety tokens and
rounds the required `num_ctx` up to a 1,024-token boundary, bounded by the existing
context ceiling. For the comparison fixture, production admission is **1,267
input + 634 headroom + 3,072 output + 128 safety = 5,101**, requesting `num_ctx=5120`
instead of allocating the full 16,384. Estimates are not model-tokenizer counts;
usage counters remain authoritative when returned.

A genuinely truncated response may receive one larger **complete** retry within
the legacy reasoning ceiling, call budget and remaining deadline. Partial JSON
is never accepted or concatenated into an executable plan. Repeated truncation
stops. Local verification failures can use `atlas.patch.v1`: failing operations,
affected descendants, immediate inputs, boundary schemas/keys/provenance and
exact diagnostics. Unaffected operations and the original requirements/contract
are frozen. Global failures still require full reconstruction. Every patch is
expanded and completely verified; parsing alone never approves execution.

The existing owned stream, semaphore, cancellation cleanup, model-call limits,
operation safeguards and deadline/reserve handling remain. Failure codes now
distinguish connection timeout, first-token/stream stall, operation deadline and
model-loading resource exhaustion. No timeout was raised. The repository's
pre-existing default has no overall request deadline; an explicitly supplied
`ExecutionBudget` overall deadline is still enforced and tested.

Operational diagnostics include fingerprints, input estimates, output allowance,
requested context, grammar bytes, first-token latency, received chunks, partial
output size, actual usage/load/prompt/generation counters when returned, and
unattributed wall time. Context preparation, parsing, deterministic construction,
verification, repair, SQL generation and execution have separate timings.
Exact prompts and complete/partial responses are saved privately beside the app
database only with `ATLAS_DEBUG_ERRORS=1`; normal logs contain no prompt text.
Ollama does not expose separate load/prompt timing during an unfinished stream,
so those values remain unknown rather than inferred.

## Measurements

### Live inference: no successful speedup claim

Both canonical baseline and early compact comparison checks used the same local
endpoint, models, seed, 16,384 context, 8,192 output ceiling, 180-second safeguard,
question and dynamically inspected synthetic schema. These were sequential runs,
not controlled identical cold-cache states. Subsequent grammar fixes are not
represented as successful by those earlier experimental results.

| Run | Input estimate | Actual generated tokens | Calls | Planning s | Verification s | Execution s | Total s | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Baseline comparison | 1,550 | unavailable (~645 estimated) | 1 | 180.050 | 0 | 0 | 180.066 | Operation deadline |
| First compact comparison, experimental | 1,065 | unavailable (~638 estimated) | 1 | 180.065 | 0 | 0 | 180.083 | Operation deadline |
| Experimental ranking, completed JSON | 1,221 | 469 | 1 | 115.153 | 0.064 | 0 | 115.234 | Invalid plan rejected |
| Production-budget comparison, corrected grammar | 1,267 | unavailable; 0 received | 1 | 21.170 | 0 | 0 | 21.224 | Model startup failed |

The last run used the final adaptive 5,120 context/3,072 output allocation, so it
is separately labelled and is not an equal-settings A/B. Its generic recorded
startup error predates the added resource-specific classification; the preserved
server evidence establishes the failure. SQL generation was never reached in
these live runs. Warm-state effects and loading failures prevent attributing
elapsed-time differences to the optimization.

### Deterministic serialization and execution comparison

These measurements use the same questions/schema and scripted semantic/SQL
responses through the real verifier, compiler, disposable SQLite connector and
independent result oracle. **Zero real inference calls occur.** Counts below
are scripted provider invocations, not measured Ollama token usage or speed.

| Question | Input estimate before -> after | Output estimate before -> after | Generated characters before -> after | Model-authored operations before -> after |
| --- | --- | --- | --- | --- |
| Top-five aggregation | 1,504 -> 1,221 (18.82% less) | 517 -> 244 (52.80% less) | 2,068 -> 976 | 6 -> 4 |
| Entity/group comparison | 1,550 -> 1,267 (18.26% less) | 1,186 -> 397 (66.53% less) | 4,741 -> 1,585 | 11 -> 8 |

Necessary operations are materialized in the canonical graph; smaller generated
graphs do not mean omitted analytical dependencies. The compact constrained
grammar itself is larger (46,850 bytes in the corrected live request versus
33,334 baseline bytes). Grammar bytes are recorded separately: they are not
counted as prompt tokens, and total HTTP payload reduction is not claimed.

| Scripted run | Calls (plan + SQL) | Planning s | Verification s | SQL generation s | Execution s | Total s | Outcome |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Canonical ranking | 1 + 1 | 0.087 | 0.128 | 0.009 | 0.058 | 0.460 | Verified, oracle matched |
| Compact ranking | 1 + 1 | 0.094 | 0.050 | 0.008 | 0.053 | 0.373 | Verified, oracle matched |
| Canonical comparison | 1 + 1 | 0.071 | 0.267 | 0.017 | 0.079 | 0.689 | Verified, oracle matched |
| Compact comparison | 1 + 1 | 0.019 | 0.110 | 0.021 | 0.059 | 0.463 | Verified, oracle matched |

The scripted SQL response uses fixture aliases; compact materialization changes
internal aliases. In the compact benchmark the existing SQL integrity check
therefore selected its verified deterministic compilation fallback (one recorded
SQL repair, **no additional model call**). These timings include that path and
cache/order noise; they are observations, not a model-latency acceptance result.

Ranking returns entities 6,5,4,3,2 with revenues 60,50,40,30,20. Comparison returns
entities 1 and 4 after entity aggregation, separate reference populations,
inspected-key joins and both comparison predicates. Unequal fact counts test
population weighting. Equivalent device-domain cases, SQL and dataframe backends,
and explicit/implicit column forms also execute correctly in the regressions.
No production database or live OmniSQL execution is claimed.

## Files changed for this performance request

| File | Change |
| --- | --- |
| `config.py` | Independent planning/targeted-repair output budgets. |
| `.env.example` | Document budgets and adaptive context allocation. Saved `.env` unchanged. |
| `agent/llm_provider.py` | Shared token admission/adaptive context, stage allowances, partial-stream telemetry, private evidence integration and timeout/loading classification. |
| `agent/runtime/model_diagnostics.py` | Debug-only exact request/response evidence and stable request fingerprints. |
| `agent/reasoning/planning_wire.py` | Versioned compact/patch grammar and lossless canonical IR construction. |
| `agent/reasoning/requirements.py` | Cached physical schema, compact context/catalog, stable prefix, patch evidence, expansion, parsing/construction timings and bounded output-capacity retry. |
| `agent/reasoning/engine.py` | Compact-proposal errors use existing bounded repair; classified model failures and cache namespace update. |
| `agent/runtime/structured_output.py` | Repetition detection recognizes compact operations while retaining the existing stop policy. |
| `scripts/benchmark_planner_performance.py` | Separate live/equal-settings, production-budget and offline benchmark modes with independent correctness oracle. |
| `tests/test_planner_performance.py` | 44 parameterized regression cases. |
| `docs/planner-performance-report.md` | Investigation, evidence, changes, measurements and limits. |

Earlier analytical correctness changes are documented separately in
`docs/reasoning-repair-report.md`; they are not presented as new performance edits.
This workspace has no `.git` directory, so no Git diff/commit was available.

## Validation and reproduction

The new 44 cases cover expression round trips; aggregation/ranking;
multi-stage/weighted entity-group comparisons and multiple predicates; SQL and
Excel execution across unrelated domains; scoped graph construction; missing
schema expansion; irrelevant-table/relationship reduction; exact cache
invalidation/copy isolation; unrelated requests; targeted repairs with frozen
boundaries; bounded malformed/truncated output; larger complete retry; window
frames; stage allowances/headroom/context propagation; partial diagnostics;
private prompt capture; connection/stall/resource errors; cancellation cleanup;
and overall deadline enforcement. Existing verification assertions are unchanged.

Final Python and frontend results are recorded in
`artifacts/planner-final-tests.txt`, `artifacts/planner-final-tests.xml` and
`artifacts/planner-frontend-tests.txt`: **854 Python tests passed in 109.61 seconds,
0 failures, 0 errors, 0 skips; one existing Starlette/httpx deprecation warning.
All 6 frontend streaming tests passed, with 0 failures/skips.** The full suite covers SQL generation,
SQLGlot/SQL Server dialects, schema understanding, discovery/source selection,
Excel and retained CSV compatibility, analytical verification, API/SSE, memory
and safeguards. The intermediate full run had one new fixture failure after
legacy provider-module reload tests; the fixture now aligns the injected failure
class, with a stronger two-call exhaustion assertion. No application verification
or existing test assertion was weakened.

```powershell
.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts\pytest-planner-final --junitxml=artifacts\planner-final-tests.xml
cd frontend
npm.cmd run test:stream
```

Reproduce serialization and oracle checks without inference:

```powershell
.\.venv\Scripts\python.exe scripts\benchmark_planner_performance.py --variant baseline --case all --offline
.\.venv\Scripts\python.exe scripts\benchmark_planner_performance.py --variant optimized --case all --offline
```

Run separate live checks when the intended endpoint is available; use a
process-scoped `OLLAMA_HOST` if needed, leaving saved configuration unchanged:

```powershell
.\.venv\Scripts\python.exe scripts\benchmark_planner_performance.py --variant baseline --case all --seconds 180
.\.venv\Scripts\python.exe scripts\benchmark_planner_performance.py --variant optimized --case all --seconds 180
.\.venv\Scripts\python.exe scripts\benchmark_planner_performance.py --variant optimized --case all --seconds 180 --production-budgets
```

## Remaining limits

The Colab T4/ngrok endpoint was not available in the effective configuration.
Final successful live complex planning, remote inference latency, live OmniSQL
generation and production-data correctness remain unverified. The local Ollama
loading/GPU allocation failure remains unresolved; the application now identifies
it accurately but does not change server placement or drivers. Do not describe
this work as a proven permanent timeout fix or successful T4 speedup.

Structured compact output still depends on the configured 7B model following
the constrained grammar and semantic evidence; bad candidates fail safely.
The token estimator is conservative, not a tokenizer; extremely large schemas
can still legitimately exceed capacity. Cached metadata does not remove the
need to supply relevant schema to each model call. Exact debug traces can contain
schema/question values and should remain private. A backend restart is needed to
load the updated Python code. No frontend rebuild or live browser check was run
for this backend-only change.
