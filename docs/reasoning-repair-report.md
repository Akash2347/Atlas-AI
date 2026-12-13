# Atlas analytical reasoning repair

Structural fixes and regression coverage are implemented. This report does not
claim that an arbitrary model-generated plan is now permanently correct. Live
production-data execution could not be verified, and the live model checks below
have explicit limitations.

## Root causes

| Failure | Confirmed cause and correction |
| --- | --- |
| `binary.sum`, `binary.avg` | Saved model proposals contain these tags. The old expression schema exposed kind and operator independently; it checked neither their joint signature nor argument count during parsing. Canonical signatures now constrain proposal grammar, runtime IR and verification. Only unambiguous aggregate/unary wire forms are normalized. Invalid signatures have the machine-readable `operator_signature` error. |
| Immediate-input columns missing | Proposals referenced independently aggregated branches without joins, omitted grouping keys/projections, and read keys destroyed by aggregation. Immediate-input validation was correctly rejecting them. It remains mandatory, now with available-column evidence. Repair preserves exact identities through aliases and only forwards lossless ancestor columns. |
| Grouping failures | A live 7B proposal put a source operation ID in `group_by`. Repair previously handled only redundant immediate-input tokens. It can now lower a uniquely requested entity token to a complete inspected key already available upstream, then reverify. Unrelated entity tokens remain invalid. |
| Disconnected operations | The model generated unused branches and dependencies outside the final output ancestry. Graph traversal already detected this. Such branches now remain eligible for bounded model repair, with dependencies and consumers supplied. Only existing equivalence-proved common-expression merging removes duplicates. |
| False clarification | Malformed operators were marked UNRESOLVED backend capabilities; search suppressed repair and clarification exposed their reasons. Unsupported compilation also directly requested reformulation. Structured failure categories now separate these from explicitly established user ambiguity. Internal failures return errors, never clarification prompts. |
| Capacity rejection before inference | The actual `.env` reserved 8,192 output tokens inside a 6,144-token reasoning window, with SQL context 4,096. No prompt could fit. Full relationship components, history, repeated metadata and repair payloads increased input further. Context is now selected, deduplicated, optionally compacted to whole relevant tables plus all shortest relationship bridges, and admitted with the same provider budget calculation. The reasoning window is now 16,384. |
| Repeated invalid repairs | Parsing failures could repeat an identical cyclic graph across the full call budget. Cycles/missing dependencies now have structured error types and exact dependency paths; repeated concrete malformed graphs terminate with `PLAN_REPAIR_NO_PROGRESS`. Typed candidates retain the existing fingerprint/progress checks. |
| Literal top-N wording | Existing selection checks missed spelled counts and the general “five entities with the highest metric” form. Generic count/ranking facts now preserve that count, subject and direction. |
| Cross-request contamination | The verified extractor unconditionally included recent messages, unlike the older planner's follow-up check. It also shared mutable proposal state across requests. History now passes the existing relevance check, and each engine request owns an extractor. No cache collision was established: cache identity already includes question, schema, authorization and relevant history, and cached plans are reverified. The specific historical screenshot cannot conclusively be attributed to history rather than model invention. |

The actual environment also selected Qwen2.5-Coder **3B**, rather than the 7B model
specified in the request and `.env.example`. `.env` now selects 7B. OmniSQL,
`OLLAMA_HOST`, timeout/concurrency controls and provider routing were preserved.
The saved host currently resolves to a local endpoint; the requested remote
Colab/ngrok deployment was not available as an active configured endpoint.

## Files changed

| File | Purpose |
| --- | --- |
| `.env` | Restore requested schema/reasoning model to 7B and make the reasoning context fit its existing output allowance. No endpoint or credential changed. |
| `agent/compilation/operator_registry.py` | Joint operator kind/arity validation and scalar, aggregate, window, comparison and boolean categories. Existing operator vocabulary retained. |
| `agent/reasoning/analytical_ir.py` | Typed expression proposal branches, precise signature errors, stage-specific window clauses, structured graph dependency errors with cycle paths. |
| `agent/reasoning/requirements.py` | Lossless aggregate wire normalization; deduplicated physical metadata; shared admission check; relevance/expansion context; immediate schemas, provenance, consumers and prior failures for repair; explicit grain-stage instructions. |
| `agent/reasoning/planning_context.py` | Live identifier/column relevance and capacity fallback preserving whole tables, tied shortest relationship paths and required source candidates. Existing conservative history/all-source behavior retained. |
| `agent/llm_provider.py` | Shared input/output/safety budgeting, actual required/available capacity diagnostics and propagation of the admitted context to Ollama. |
| `agent/verification/constraint_registry.py` | Failure categories attached to the existing diagnostic type, without replacing status or constraint IDs. |
| `agent/verification/plan_verifier.py` | Shared signature validation, immediate-input evidence, explicit genuine-ambiguity tagging, nested-window/grouping-stage checks. |
| `agent/verification/question_constraints.py` | Mark a missing requested business-calendar definition as user ambiguity. |
| `agent/reasoning/ambiguity_resolver.py` | Generate clarification only from genuine-ambiguity diagnostics. |
| `agent/reasoning/tot_controller.py` | Internal capability/relationship/IR failures remain eligible for bounded repair; genuine ambiguity retains clarification handling. |
| `agent/reasoning/engine.py` | Request-local proposal state, relevant history, classified internal errors, repeated malformed-graph detection, debug-only capacity diagnostics, cache namespace update. |
| `agent/orchestrator.py` | Filter unrelated history before deterministic/source planning, preserving explicit follow-ups and clarification resumption. |
| `agent/reasoning/graph_builder.py` | Exact identity tracing follows actual exposed fields; derive nodes cannot implicitly inherit omitted columns. |
| `agent/reasoning/schema_repairs.py` | Refuse unproved alias identity matches; safely resolve requested entity-node grouping tokens through inspected immediate-input keys. |
| `agent/reasoning/question_operations.py` | Generic spelled-count and natural ranking facts; classify actual ranking-policy ambiguity. |
| `tests/test_reasoning_invariants.py` | Signature, aggregation, lineage, graph, context, repair, isolation, classification and window regression cases. |
| `tests/test_general_analytical_execution.py` | Original questions and unrelated-domain cases over dynamically inspected disposable SQL/dataframe sources, with independent result oracles. |
| `docs/reasoning-repair-investigation.md` | Pipeline, initial root causes, affected callers and compatibility risks documented before application edits. |
| `docs/reasoning-repair-report.md` | This report. |

Generated validation evidence is under `artifacts/reasoning-*`, including test
logs, JUnit XML, example traces and live/replay traces. Existing private proposal
and candidate diagnostics were also produced through the application's normal
debug path. The frontend build regenerated its normal `dist`/TypeScript cache
outputs; no frontend source was changed.

## Architectural behavior

* **Operators:** kind and arity are one invariant. Comparisons and boolean
  operations keep the compatible binary/unary wire format while exposing their
  semantic category. SQL/dataframe compilers still require full deterministic
  verification before they compile or execute.
* **Lineage:** existing shapes retain types, nullability, physical source-qualified
  provenance, uniqueness keys and join multiplication. Repair additionally sees
  immediate inputs, available/output fields, grouping keys and consumers. Raw
  physical provenance never makes a transformed value identical to its input.
* **Graph:** missing dependencies, cycles, immediate-input references, complete
  join relationships and final-answer ancestry remain mandatory. No unrelated
  branches are automatically connected or silently discarded.
* **Aggregation:** separate grains use separate dependency stages; entity totals
  precede group averages of those totals. Raw-observation averages retain their
  own weights. Group keys must be outputs. Aggregate/window nesting, including
  hidden nesting in window partition/order terms, is rejected until staged.
* **Context:** no selected table loses columns. Compact selection keeps every
  shortest bridge between candidates and lists omitted source addresses for
  resolution. Failed physical references can expand candidate scope; missing
  derived aliases do not pin unrelated relationship components into repairs.
  Explicit all-source scope is not silently narrowed.
* **Repair:** every accepted candidate still passes the complete verifier.
  Existing runtime, model-call and candidate bounds remain in force. Repairs see
  current IR, exact failed rules, schema/lineage evidence and prior failures.
* **Clarification:** business definitions, ambiguous requested ranking policies
  and missing requested calendar meanings can ask the user. Invalid operators,
  graphs, lineage, compilation and model output remain internal failures.

## Regression and compatibility checks

Final test counts and timings are recorded in
`artifacts/reasoning-verified-tests.txt` and
`artifacts/reasoning-repair-tests.xml`.

**810 Python tests passed in 108.26 seconds: 0 failures, 0 errors, 0 skips,
1 warning.** This includes 68 new parameterized regression cases (60 invariant
cases and 8 executed examples), alongside the 742 existing cases.

Reproduction command:

```powershell
.\.venv\Scripts\python.exe -m pytest -q --disable-warnings --basetemp=artifacts\pytest-reasoning-verified --junitxml=artifacts\reasoning-repair-tests.xml
```

The added cases cover numeric SUM/AVG/COUNT/MIN/MAX, distinct counts, multiple
outputs, invalid argument types and arities, legacy normalization, renamed and
derived columns, staged aggregation, preserved and disconnected branches,
missing/cyclic dependencies, safe duplicate merging, multi-branch comparisons,
entity-node grouping proof, top-N wording, follow-ups, unrelated successive
requests, compact/duplicate/expanded/insufficient context, output reservation,
Ollama context propagation and internal-versus-user error behavior.

The whole existing Python suite includes SQL generation/compilation, SQL Server
dialect checks, Excel/CSV-related compatibility, discovery, source routing,
schema understanding, analytical verification, API/SSE, memory and safeguards.
No existing assertions were weakened. The initial focused baseline had one
capacity-related failure caused by the invalid local context configuration.

Frontend: all six streaming tests passed. TypeScript compilation passed.
The ordinary Vite config bundler could not scan a parent directory under the
sandbox; `node node_modules/vite/bin/vite.js build --configLoader runner` produced
a successful production build. Vite retained its existing large-chunk advisory.

## Executed examples and performance

`artifacts/reasoning-repair-example-traces.json` contains eight successful
executions: both original questions, the equivalent questions over unrelated
device fields/tables, and both SQL and dataframe backends. SQL schemas were
discovered through the actual connector, not substituted production mappings.
Model responses in these eight tests are scripted and are explicitly labelled
`live_model:false`. Each SQL execution invokes one scripted reasoning response
and one scripted SQL response; spreadsheet executions invoke one scripted
reasoning response. These counts do not represent remote inference throughput.

Top-N trace: discovered entity/fact sources → entity-key revenue aggregation →
inspected-key join to labels → projection → descending order and limit 5.
Results are Entity 6 through Entity 2, with revenues 60, 50, 40, 30 and 20.
No rating or group-average operation enters this graph.

Comparison trace: independent entity totals/ratings → group average of entity
totals; separate raw-observation group rating → joins on group keys → both
comparisons → identifying output. Entity 1 and Entity 4 match the independent
oracle. Unequal observation counts exercise the distinct reference grains.
The fixture explicitly declares its rating weights; no universal business
definition is inferred from this example.

The actual 7B top-N proposal also failed before the additional entity-node
grouping repair. Replaying that recorded proposal through the updated repair
produced the correct five rows after **one deterministic repair, zero additional
model calls**, and successful SQL compilation/query/result verification.
`artifacts/reasoning-recorded-7b-replay.json` records that proof; verification took
about 0.055 seconds and repair about 0.072 seconds in that run.

Live model evidence is separate in `artifacts/reasoning-live-7b-traces.json`.
The top-N check before the additional grouping repair used two model calls and
about 515 seconds. Its 7B completions were only about 2.8 tokens/second on the
currently configured local endpoint. The comparison check reached the validation
harness's 300-second per-call limit during its first reasoning call; it executed
no query and did not ask for clarification. This harness limit is not a change to
the application's configured timeout. The endpoint reported only about 2.27 GB
of a 5.45 GB model in VRAM. No fresh, fully successful live 7B comparison run is
claimed.

Input estimates, output reservations, schema estimates, selected table/source
counts and stage timings are in each trace. The configured reasoning context is
16,384 tokens and reserved output is 8,192; no context rejection occurred in these
small-schema runs. Final scripted timings must be interpreted separately from
the slow live inference measurements.

Final scripted SQL runs, in seconds:

| Question | Provider calls (scripted) | Planning | Verification | SQL generation | Execution | Total | Estimated input tokens |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Original A | 2 | 0.060 | 0.116 | 0.007 | 0.056 | 0.382 | 1,504 |
| Original B | 2 | 0.054 | 0.239 | 0.018 | 0.067 | 0.575 | 1,550 |

Both select one source/two tables, estimate 254 schema tokens, reserve 8,192
output tokens plus 128 safety tokens, and fit the 16,384-token window. Their
estimated total requirements are 9,824 and 9,870 tokens. All eight scripted SQL
and dataframe runs passed. The SQL-generation timings above measure scripted
responses, not OmniSQL inference latency.

## Remaining limitations

* The user's saved SQL Server connection returned `OperationalError`; production
  data and an authenticated running website were not live-verified. The existing
  SQL Server/API regression suite was run instead.
* The configured host is local. The requested Colab/ngrok endpoint was not
  substituted or hardcoded. Remote 7B/OmniSQL behavior remains unverified.
* Bounded repair can still exhaust its model/time budget. Arbitrary natural
  language equivalence is not established by structural verification. Failed
  candidates continue to be rejected, rather than forced into execution.
* SQL connections are not newly federated. Existing cross-connection limitations
  now return internal capability errors, while spreadsheet relationship joins
  retain their existing support.
* English spelled selection counts cover 1–99; decimal digit counts retain their
  existing broader range. Token estimates are conservative heuristics, not a
  model-specific tokenizer.
* Reload/restart the backend to load the changed Python modules and `.env`.
