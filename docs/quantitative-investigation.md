# Quantitative and repair investigation (before edits)

Pipeline: dynamic discovery/verified hints -> source resolution -> engine cache and
deterministic planner -> compact requirement proposal -> typed IR/materialization
-> bounded candidate search -> deterministic verification -> SQLGlot/dataframe
compilation -> SQL proposal verification -> execution and result verification.

Recovered ranking request `a75a2b9b-e49f-4902-9730-bb42e7d3d96a`: first fingerprint
`076a8c75d07278bad42653431690bad10c17d084d27344e1e6d48bbf13a4ffa3`, patch fingerprint
`a9ac6e352f25934f3753c3b4a165fa422183563607028d847f03a2b262f1f665`.
Both explicitly group by lowercase `restaurant_location`; the inspected immediate
input has `Restaurant_Location`. Construction only materializes exact names.
Existing repair corrects the metric's case, but never projects that grouping
alias. The second response retains the same defect. This is not a number-3 issue.

Recovered comparison request `141910de-4ae6-40b9-9e1b-d22b84ef8dc1`: fingerprints
`3da5e291fe6b406025548fd8a81e084559f7b65add910a8ed190bd6ec1d1af2e` and
`48501bd095327578d13fd36e2477932a14140b61b3315e9d04bbb736b32ced05`.
The actual saved question is the shorter rating-only comparison. The join and
filter predicates are plain columns, not comparisons; the patch repeats them.
Both averages use the same grouping. The supplied source has no separate city
column, key, relationship or verified city mapping. An unrelated workbook remains
listed in source candidates. The captured patch retains source columns and
contract; no source/relationship loss was established in this incident. A city
relationship cannot be invented from this evidence.

`ToTController.search` increments `repairs` only when deterministic repair changes
a candidate. Model-assisted proposals increment `branches`; failed parsing can
exit before engine metrics copy either count. Thus two reasoning calls can report
zero repair attempts. Rejected alternatives can also be absent from the persisted
trace. The search accepts changed deterministic candidates before measuring their
verification progress, and model candidates may introduce additional violations.

Numerical/temporal contracts are split across selection regexes, numeric predicate
regexes, generic string literals, calendar helpers and model text. Numeric parsing
does not support grouped/scientific numbers; relative-time coverage largely checks
for any date condition rather than the requested boundaries. Planning, verification
and calendar lowering independently read the wall clock. No single request-owned
instant or shared typed quantity/time interpretation exists. Operator signatures
check kind/arity, while compact predicate grammar still permits scalar expressions.

Scope: shared typed quantitative evidence and calendar normalization, one request
clock, predicate grammar/construction, proved grouping aliases, structured failure
evidence, transactional/convergent repair and accurate counters; compilers/operators
only where general capabilities can be tested. Preserve IR 2.1, model routing,
deadlines/context, source authorization, existing execution safeguards and memory.
Unsupported statistical operations and missing calendar/source evidence must stay
explicit limitations, never fabricated calculations or weakened verification.
