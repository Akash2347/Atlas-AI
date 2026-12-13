# Measured local inference performance

Final aggregation saved on **29 October 2026, 02:30 local time**. It covers
existing deduplicated runtime records from 27 October, 00:17 through 29 October,
02:13 across development revisions. No inference calls or model-setting changes
were made for profiling or this final report. Rejected/truncated attempts remain
included when recorded. Mock-model test timings are excluded.

| Metric | Qwen2.5-Coder:7B | Configured OmniSQL (`omnisql-fast`) |
|---|---:|---:|
| Recorded calls | 267 | 121 |
| Calls with generation timing/tokens | 249 | 120 |
| Mean prompt evaluation + generation, excluding load | 241.91 s | 39.99 s |
| Mean wall time for those timed calls | 247.09 s | 48.51 s |
| Weighted generation throughput | 4.05 tokens/s | 4.28 tokens/s |
| Mean SDK loading time, warm and cold combined | 4.85 s | 8.23 s |
| Loads lasting at least 1 s | 89 | 66 |
| Mean duration of those longer loads | 13.57 s | 14.96 s |

These are mixed development workloads, not a controlled speedup benchmark.
OmniSQL's mean wall time across all 121 attempts is 88.45 seconds because it
includes one stalled/timed-out attempt lasting 4881.297 seconds. That attempt has
no token timing; it is not counted as measured active inference.

The **37 applicable supported-source scenario records** contain **70 model calls**:
25 Qwen and 45 SQL calls, averaging **1.89 calls/scenario**, including five correct
clarification scenarios. The broader historical profile includes 84 saved
mixed-source questions averaging 1.79 calls (observed range 0-4); 18 used no model.
Historical skipped-source/scenario evidence is not current acceptance evidence.
Cache/deterministic paths and clarification responses differ from fresh
model-planned analyses. Calls per saved scenario exclude earlier failed attempts;
model timing aggregates include those earlier attempts.

## CPU, GPU and lifecycle

The machine has an i5-9300H, 16 GB RAM and a GTX 1650 with 4 GB VRAM. Natural
runtime observations show both models at **55% CPU / 45% GPU placement**.
Ollama's loader reported **12/29 layers offloaded to GPU**. Qwen used context
6144; OmniSQL used 4096. Placement percentages are not execution-time fractions.
This is hybrid execution, not full GPU execution.

A GPU sample showed 2245/4096 MiB allocated and approximately 20% utilization.
The loader reported only 2.8 GiB available for its GPU allocation despite 3.2 GiB
free at load time. A sample is not a utilization average. Partial CPU offload and
roughly 4 generated tokens/s are consistent with a CPU-side bottleneck; per-device
kernel profiling was not performed.

A passive 10.7-second sample during the fresh MSSQL planning test at 22:59 local
time measured approximately 3.9 CPU cores of runner activity, 21-35% GPU
utilization, 2245 MiB VRAM allocation and 65-66 degrees C. This short sample
supports the CPU-side bottleneck inference; it is not a whole-request average.
Evidence: `artifacts/live-restoration/runtime-resource-sample.json`.

Qwen has no explicit model-file parameter overrides. The existing OmniSQL tag
declares `num_ctx 4096` and `use_mmap false`. These settings were inspected and
left unchanged. Loads around 14.7 seconds matter, especially for SQL requests,
but generation dominates long Qwen plans. Separate unloading duration is not
reported by the SDK, and no separate unload timing was found in the current
runtime log; it cannot be recovered precisely from the loading metric.

## Time accounting

- Recorded SDK prompt evaluation + generation: **18 h 03 min 54 s**.
- Recorded model loading: **36 min 36 s**.
- All recorded model-call wall time: **20 h 54 min 40 s**.
- Wall time without complete token timing: **2 h 12 min 14 s**. This includes the
  81 min 21 s stalled OmniSQL attempt; waiting, cancellation and machine suspension
  cannot be separated and are not labelled measured active inference.
- **212 saved pytest run logs** sum to **1 h 19 min 15 s** of process wall time.
  These include focused checks, not 212 full suites, and exclude unlogged work,
  frontend runs and browser checks.

Loading, token timing and wall metrics come from different available subsets and
are not additive accounting categories. Testing and inference can overlap. Human
debugging was not clocked, and model unloading was not separately timed; an
exclusive debugging-versus-inference percentage cannot be recovered from gaps.

The final comprehensive backend regression passed **742 tests in 46.62 seconds**.
No further full-suite rerun or model invocation was needed to finish reporting.

## Verified behavior and prompt capacity

The primary fresh MSSQL top-ten-location request completed in 290.20 seconds
using one Qwen call, one OmniSQL call and one deterministic repair. Recorded model
wall time was 286.83 seconds; SQL execution took 1.38 seconds. An earlier attempt
failed after 716.04 seconds and three Qwen calls. This establishes a corrected
request, not a general inference speed improvement.

A captured repair prompt exceeded its 6144-token context budget (estimated 6781
tokens). Concise instructions and lossless duplicate-diagnostic/text compaction
reduced that estimate to approximately 6130 while retaining the 3000-token output
allowance, complete schema, relationships, definitions, graph, clauses and
canonical output schema. This measures prompt capacity; it does not demonstrate
an inference speed improvement. Evidence:
`artifacts/restore-repair-context-comparison.json`.

Final case 25 used the schema-bound calendar comparison planner without Qwen,
then two real SQL-model calls and verified compiler fallback: eight independently
correct MSSQL rows in 288.85 seconds through the API. The saved OmniSQL repair was
subsequently certified and executed correctly in 1.722 seconds without new model
calls. This confirms correctness of that repair; it is not fresh inference timing.

The original snapshot remains in
`artifacts/inference-performance-baseline-20261027.json`. Final measured totals
come from `artifacts/inference-performance-profile.json` and
`artifacts/restore-final-performance-profile-317.txt`. Reproduce the aggregation
without running models:

```powershell
.\.venv\Scripts\python.exe scripts/profile_inference_logs.py
```
