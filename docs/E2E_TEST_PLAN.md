# Active end-to-end acceptance plan

The original 40-scenario plan now has **37 applicable tests**.
Final status: **37/37 applicable scenarios passed** using MSSQL/Excel:
**1–30, 33–38 and 40**. This includes 32 independently checked result scenarios
and five correct clarifications (2, 21, 30, 36 and 37).

| Test | Scenario | Status |
|---|---|---|
| 31 | Repeat representative questions using different table and column names | SKIPPED — User requested |
| 32 | Repeat representative questions against a different relational schema | SKIPPED — User requested |
| 39 | Test questions involving missing values | SKIPPED — User requested |

These cases will not be executed or debugged further. Their previous results
remain in the historical JSON evidence and are excluded from applicable pass
counts. Harness selection filters enforce the skips, including explicit CLI
requests. No schema discovery, NULL handling, source functionality or analytical
validation is disabled.

The development cycle and final regression verification are complete: **742
backend tests passed**. Existing passing evidence is preserved across development
revisions; the acceptance matrix was not rerun wholesale on the final revision.
For subsequent code changes, use focused regressions for affected behavior and do
not repeat expensive model calls or full suites without a material reason.
Plans, SQL, execution and answer correctness must pass independently.

See [current results](RESTORATION_LIVE_RESULTS.md) for the generated per-source
evidence and applicable pass count. A correct clarification is distinguished
from an executed analytical result. Only MSSQL/Excel runs count toward the
current supported-source rollout.
