"""Algorithm 1: record-level decision for one request (spec 06 §M13).

1. access-scope evidence once per request;
2. key per record = (cell(minute), sets of the other record-scope attributes,
   conflicted, v_d(r), grant) -- cells from every comparison in phi_eff and K;
3. one evaluation per DISTINCT key (cached): conflicted -> redact; evaluator otherwise;
4. key outcome assigned to each record;
5. optional per-record veto (FRESH-VETO): release -> withhold only;
6. consecutive equal outcomes merged into segments; C5 built and validated.

`group=False` evaluates every record on its own (reference for the tests
test_segments_equal_per_record / test_grouped_equals_per_record).
"""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Optional, Sequence

from cpsedge.compiler import kleene
from cpsedge.compiler.ir import attributes
from cpsedge.contracts import ReleaseResult, Request
from cpsedge.pdp.evaluators import KeyDecision, make_evaluator
from cpsedge.pdp.keys import (
    argmax_sigma,
    canon,
    effective_node,
    key_of,
    minute_breakpoint_comparisons,
    record_scope,
)
from cpsedge.pdp.segments import merge_segments
from cpsedge.pdp.types import ArmConfig, DecideContext, PdpOutput, PolicyContext, RecordEvidence, RecordOutcome
from cpsedge.timecore import cell_of, cells, to_local


def _access_sigma(req: Request, ctx: DecideContext) -> dict[str, list]:
    if ctx.access_sigma is not None:
        sig = dict(ctx.access_sigma)
    else:
        roles = list(req.consumer.roles)
        if len(roles) != 1:
            raise ValueError("B0 PDP expects one role per consumer; multi-role consumers come with M8")
        sig = {"role": roles}
    if "accessMinute" in ctx.schema.attributes and "accessMinute" not in sig:
        sig["accessMinute"] = [to_local(req.t_access, ctx.zone).minute]
    return sig


def _redact_reason(pctx: PolicyContext, version: Optional[str], sigma) -> Optional[str]:
    """Internal reason for a redact (C5 only, never public)."""
    for m in pctx.mandatory:
        if kleene(m.ir.forbid_guard(), sigma) == "T":
            return "mandatory"
    rec = pctx.record(version)
    for ir in {id(pctx.access.ir): pctx.access.ir, id(rec.ir): rec.ir}.values():
        for r in ir.rules:
            if r.effect == "forbid" and kleene(r.guard(), sigma) == "T":
                return "forbid:" + ",".join(sorted(attributes(r.cond))) if attributes(r.cond) else "forbid"
    return None


def decide(
    req: Request,
    records: Sequence[RecordEvidence],
    pctx: PolicyContext,
    arm: ArmConfig,
    ctx: DecideContext,
    group: bool = True,
) -> PdpOutput:
    t0 = time.perf_counter()
    req = req.without_workload()           # the PDP never reads workload meta
    schema = ctx.schema
    interval = req.interval.to_interval()
    recs = sorted((r for r in records if r.t_utc in interval), key=lambda r: r.t_utc)

    evaluator = make_evaluator(arm.evaluator, schema, ctx.k, ctx.timeout_ms, arm=arm)
    access = _access_sigma(req, ctx)
    rattrs = record_scope(schema)
    bp = cells(minute_breakpoint_comparisons(pctx, ctx.k.extra))
    info = {"pctx": pctx, "req": req, "minute_cells": bp}

    keys: dict[tuple, int] = {}
    key_decisions: list[KeyDecision] = []
    outcomes: list[RecordOutcome] = []
    smt_calls = prefilter = timeouts = vetoes = 0

    def run(node, sigma, version, grant) -> KeyDecision:
        nonlocal smt_calls, prefilter, timeouts
        kd = evaluator.decide(node, sigma, version=version, grant=grant, **info)
        smt_calls += kd.smt_calls
        prefilter += int(kd.prefilter)
        timeouts += int(kd.timeout)
        if kd.outcome == "redact" and kd.reason is None:
            kd.reason = _redact_reason(pctx, version, sigma)
        return kd

    if arm.mode == "request_time":
        # One decision for the whole interval, from record-scope values AT t_access (arms REQ, REQ-X).
        at = dict(ctx.at_access or {})
        if arm.evidence == "argmax":
            at = argmax_sigma(at, ctx.at_access_p_hat or {}, schema)
        at["minute"] = [to_local(req.t_access, ctx.zone).minute]
        kd = run(effective_node(pctx, None, None), {**access, **at}, None, None)
        key_decisions.append(kd)
        outcomes = [RecordOutcome(r.record_id, r.t_utc, kd.outcome, kd.via, 0) for r in recs]
    else:
        nodes: dict[tuple, object] = {}
        bound: dict[str, list] = {}
        if arm.bind_access:
            # E03: attributes in bind_access are read AT t_access (as REQ does), the others at record time.
            bound = dict(ctx.at_access or {})
            if arm.evidence == "argmax":
                bound = argmax_sigma(bound, ctx.at_access_p_hat or {}, schema)
            bound["minute"] = [to_local(req.t_access, ctx.zone).minute]
            missing = [a for a in arm.bind_access if a not in bound]
            if missing:
                raise ValueError(f"arm {arm.name}: at_access lacks {missing}")
        for rec in recs:
            sigma = dict(rec.sigma)
            if "minute" in schema.attributes:
                sigma["minute"] = [to_local(rec.t_utc, ctx.zone).minute]
            if arm.evidence == "argmax":
                sigma = argmax_sigma(sigma, rec.p_hat, schema)
            for a in arm.bind_access:
                sigma[a] = list(bound[a])
            cell = cell_of(sigma["minute"][0], bp) if "minute" in sigma else 0
            k = key_of(rec, sigma, cell, rattrs) if group else (rec.record_id,)
            idx = keys.get(k)
            if idx is None:
                idx = keys[k] = len(key_decisions)
                if rec.conflicted:
                    kd = KeyDecision("redact", "conflict", reason="evidence_conflict")
                else:
                    nk = (rec.policy_version, rec.grant_id)
                    if nk not in nodes:
                        nodes[nk] = effective_node(pctx, rec.policy_version, rec.grant_id)
                    kd = run(nodes[nk], {**access, **sigma}, rec.policy_version, rec.grant_id)
                key_decisions.append(kd)
            kd = key_decisions[idx]
            outcome, via = kd.outcome, kd.via

            # Step 5: per-record veto, release -> withhold only.
            if arm.veto and outcome == "release" and ctx.veto_sets is not None and not rec.conflicted:
                fresh = ctx.veto_sets(rec)
                if fresh:
                    vk = ("veto", k, tuple((a, canon(v)) for a, v in sorted(fresh.items())))
                    vidx = keys.get(vk)
                    if vidx is None:
                        vidx = keys[vk] = len(key_decisions)
                        node = nodes.get((rec.policy_version, rec.grant_id)) or effective_node(
                            pctx, rec.policy_version, rec.grant_id)
                        key_decisions.append(run(node, {**access, **sigma, **fresh},
                                                 rec.policy_version, rec.grant_id))
                    if key_decisions[vidx].outcome != "release":
                        outcome, via = "withhold", "veto"
                        vetoes += 1
            outcomes.append(RecordOutcome(rec.record_id, rec.t_utc, outcome, via, idx))

    segments = merge_segments(outcomes, key_decisions, ctx.period_s)
    counts = {o: sum(1 for r in outcomes if r.outcome == o) for o in ("release", "redact", "withhold")}
    distinct = len({k for k in keys if not (isinstance(k, tuple) and k and k[0] == "veto")}) or (1 if outcomes else 0)
    versions = sorted({pctx.record(r.policy_version).version for r in recs}) or [pctx.access.version]
    latency = int((time.perf_counter() - t0) * 1e6) if ctx.measure_latency else None

    result = ReleaseResult.model_validate({
        "request_id": req.request_id,
        "arm": arm.name,
        "policy_versions": {"access": pctx.access.version, "record": versions},
        "evidence_snapshot": ctx.evidence_snapshot,
        "valid_until": req.t_access + timedelta(seconds=ctx.valid_for_s),
        "segments": [s.model_dump() for s in segments],
        "counts": counts,
        "stats": {"records": len(outcomes), "distinct_keys": distinct, "smt_calls": smt_calls,
                  "prefilter_decided": prefilter, "latency_us": latency,
                  "solver_timeouts": timeouts, "vetoes": vetoes},
    })
    return PdpOutput(result, outcomes)
