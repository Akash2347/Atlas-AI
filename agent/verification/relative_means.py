"""Prove metric, reference population and required comparison independently."""
from dataclasses import replace

from agent.reasoning.analytical_ir import col, Expression as E
from agent.reasoning.graph_builder import ancestors, column_identity
from agent.reasoning.relative_means import (
    _physical,
    mean_layout,
    relative_mean_requests,
    requested_entity_fields,
)
from agent.verification.constraint_registry import Diagnostic, Status


def verify_relative_means(ctx):
    from agent.verification.entity_grain import verify_entity_grain, verify_requested_domain
    from agent.verification.question_constraints import _predicate_facts
    from agent.verification.temporal_verifier import _atoms
    segments, requests = relative_mean_requests(ctx.schema, ctx.question)
    if not segments: return
    layout = mean_layout(ctx.schema, ctx.question)
    if not layout:
        yield Diagnostic(constraint="entity_grain", status=Status.UNRESOLVED,
            reason="Relative metric means lack a uniquely verified metric, entity or reference population",
            repair="Establish the metric formula and reference population before comparing means")
        return
    entity, metadata, requests, policy, keys, mappings = layout
    indexed = {n.id: n for n in ctx.plan.nodes}
    def atoms(expression, necessary=True):
        return _atoms(ctx.plan, expression, necessary=necessary)
    guaranteed, _ = _predicate_facts(ctx, atoms=atoms)
    reachable = ancestors(ctx.plan, ctx.plan.output)
    for request in requests:
        binding = request.metric
        metrics = set()
        for node in ctx.plan.nodes:
            if node.id not in reachable or node.kind != "aggregate" or not node.group_by: continue
            grain_ctx = replace(ctx, plan=ctx.plan.model_copy(update={"output": node.id}))
            if list(verify_entity_grain(grain_ctx, [(entity, metadata)])): continue
            # Plain metadata formulas must consume unfiltered fact rows. Do
            # not let a correct unused aggregate authorize a qualified metric.
            if any(indexed[n].kind not in {"source", "project", "output"} or indexed[n].limit is not None
                   or indexed[n].predicate or indexed[n].duplicates != "preserve"
                   for n in ancestors(ctx.plan, node.inputs[0])): continue
            for named in node.expressions:
                e = named.expression
                if (e.kind == "aggregate" and e.op == binding.operator and e.distinct == binding.distinct
                        and len(e.args) == 1 and _physical(ctx.plan, e.args[0]) == (binding.source, binding.column)):
                    metrics.add((node.id, named.name))
        valid = False
        for scalar in ctx.plan.nodes:
            if scalar.id not in reachable or scalar.kind != "aggregate" or scalar.group_by or len(scalar.inputs) != 1: continue
            reference_ctx = replace(ctx, plan=ctx.plan.model_copy(update={"output": scalar.inputs[0]}))
            if (list(verify_entity_grain(reference_ctx, [(entity, metadata)]))
                    or list(verify_requested_domain(reference_ctx, [(entity, metadata)]))): continue
            # Neither benchmark may depend on a prior comparison/row cap.
            if any(indexed[n].limit is not None or indexed[n].duplicates != "preserve"
                   or indexed[n].predicate is not None and indexed[n].kind != "join"
                   for n in ancestors(ctx.plan, scalar.inputs[0])): continue
            for named in scalar.expressions:
                e = named.expression
                if (e.kind != "aggregate" or e.op != "avg" or e.distinct or len(e.args) != 1 or e.args[0].kind != "column"): continue
                origin = column_identity(ctx.plan, e.args[0].ref, e.args[0].name)
                if origin not in metrics: continue
                expected = E(kind="binary", op=request.comparison, args=[col(*origin), col(scalar.id, named.name)])
                valid |= bool(_atoms(ctx.plan, expected) & guaranteed)
        if not valid:
            yield Diagnostic(constraint="entity_grain", status=Status.INVALID,
                reason="A relative metric comparison lacks its verified independent entity-mean reference",
                evidence=["Definition: " + binding.definition, "Reference policy: " + policy], aggregate_binding=binding,
                repair="Aggregate each metric independently by the complete entity key, average over the unfiltered entity roster, then apply every comparison")
    for name in requested_entity_fields(metadata, ctx.question):
        if not any(_physical(ctx.plan, col(ctx.plan.output, field.name)) == (entity, name)
                   for field in ctx.plan.contract.fields):
            yield Diagnostic(constraint="output_contract", status=Status.INVALID, node=ctx.plan.output,
                reason="A requested inspected entity attribute is absent from the output", evidence=["Attribute: " + name],
                repair="Preserve the requested entity attribute through the comparison")
