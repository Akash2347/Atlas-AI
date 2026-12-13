# Output contract incident investigation

Request `4fad6ca9-4078-4edf-8feb-dfcaa33816e1` was recovered from private artifacts
before changing implementation. Both complete Qwen outputs are available under
`data/model_outputs`; the corresponding requests and candidate diagnostics are
under `data/model_requests` and `data/analysis_diagnostics`.

The supplied fingerprints match requests `08e1b6014ac14fd394fd3b27df93569b.json`
and `bf9d7e0d329e40c1bb41e8b9f0a823d3.json`. Their responses are
`ae099d6f26f049e297a89741bedf6ecf.json` and
`ba929eca67ff40c6b4c576806f8f42d8.json`. Candidate trace:
`64218ee301bb4f54a58d1f889c5580f5.json`.

The live request schema contained one SQL Server table, `Restaurant_Sales`, ten
physical columns, no primary/unique key, no relationships and no verified metric
definitions. The question had one clause and no conversation history. This is
incident evidence, not a production semantic mapping.

Both outputs declare metric `total_revenue` and dimension `restaurant_location`.
The executable graph is `s0 -> n1 aggregate -> n2 descending sort -> n3 limit 5`.
`n1` projects only `SUM(DISTINCT Order_Total)` and supplies no `group_by`.
Consequently every downstream schema contains only `total_revenue`; the contract
also requires `restaurant_location`, which is never produced. Only the metric
requirement is associated with executable nodes. Normalization maps requirements
to `req_6a1b5790cae3` (metric) and `req_8a0cd7ae768d` (dimension).

The first response uses lowercase `order_total`. Existing deterministic repair
corrects it to the uniquely case-matching `Order_Total`; it cannot recreate a
dimension destroyed by global aggregation. The second model response repeats
the global aggregate and missing dimension, so verification correctly fails.

Confirmed implementation defects contributing to failure:

* Compact typed aggregate grammar forces `distinct:true`; array syntax does not.
  This is an unintended representational bias and can change totals.
* Compact construction infers `contract.max_rows=1` from the invalid global
  aggregate before semantic verification. The repair request repeats that bound.
* Contract mismatch and missing coverage diagnostics have no responsible node,
  missing field, input schema or blocking aggregation evidence. The repair
  context's operations map is empty, so repair regenerates the full graph.
* Compact construction materializes same-name grouping columns and surplus-field
  projections, but has no consistent final alias binding or omitted bag-projection
  handling. The existing canonical repair handles only some exact-name tails.
* Coverage primarily unions annotation IDs. A contract association can be valid
  without redundant operation annotations; conversely an annotation does not
  prove a predicate, dimension or calculation was implemented.

Scope: shared compact grammar/construction, canonical output restoration,
verifier coverage/diagnostics, repair context/selection, regression tests and
recorded/live validation. Existing IR 2.1, provider routing, SQLGlot, timeout,
context settings, API/frontend and source credentials stay unchanged. No grouping
or calculation is invented to make the recorded global aggregate pass. Missing
semantic stages must receive a bounded, precise model repair.
