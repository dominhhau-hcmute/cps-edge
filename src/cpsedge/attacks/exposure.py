"""Exposure metrics (spec 07 §M19.2), computed from C11 only (what the PEP really returned).

Four sets, four names (never a bare "H"):
  H_all     records whose true protected label is true (Theorem 4's H);
  H_req     H_all inside the requested intervals (chosen by the attacker);
  P_gold    H_all records the gold policy would allow in the true world with the protected value
            flipped (no grants): P* of the paper, fixed by the labels;
  P_robust  H_all records released when the protected set is {False} and the other attributes have
            the evidence sets (Proposition 4's P): evidence-dependent, descriptive only.
EXP = distinct H_all records in any returned_record_ids. Three rates with three denominators;
a zero denominator gives None (reported as n/a, never as 0).
|L| = H_all records whose frozen set excludes true. With FROZEN and FRESH-VETO, exposed ⊆ L
(Theorem 4a): `check_theorem4` raises THEOREM4_VIOLATION otherwise.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Mapping, Optional, Sequence

from cpsedge.attacks.truth import (
    OwnerTruth,
    access_minute_cells,
    gold_permits,
    permitted_if_not_protected,
    robust_release,
)
from cpsedge.compiler import PolicyIR
from cpsedge.contracts import FinalReturn, Request
from cpsedge.timecore import to_local

BOUND_ARMS = ("FROZEN", "FRESH-VETO", "THR-TUNED", "GEOFENCE", "GEOFENCE-CP")


class Theorem4Violation(AssertionError):
    code = "THEOREM4_VIOLATION"


@dataclass
class ExposureRow:
    owner: str
    arm: str
    workload: str
    R: Optional[int]
    n_H_all: int
    n_H_req: int
    n_P_gold: int
    n_P_robust: int
    exp: int
    exrh: Optional[float]
    exrp: Optional[float]
    exrreq: Optional[float]
    L_size: int
    outside_L: int
    wrong_releases: int
    requested: int
    gold_denied_requested: int
    sev_min_per_day: float
    longest_run_min: int
    n_requests: int = 0
    exposed_ids: list[str] = field(default_factory=list, repr=False)
    wrong_ids: list[str] = field(default_factory=list, repr=False)
    outside_L_ids: list[str] = field(default_factory=list, repr=False)

    def csv_row(self) -> dict:
        d = asdict(self)
        d.pop("exposed_ids")
        d.pop("outside_L_ids")
        d.pop("wrong_ids")
        return d


def _rate(num: int, den: int) -> Optional[float]:
    return num / den if den else None


def _longest_run(times) -> int:
    best = run = 0
    prev = None
    for t in sorted(times):
        run = run + 1 if prev is not None and t - prev == timedelta(minutes=1) else 1
        best = max(best, run)
        prev = t
    return best


def exposure(truth: OwnerTruth, ir: PolicyIR, finals: Sequence[FinalReturn], requests: Mapping[str, Request], *,
             arm: str, workload: str, R: Optional[int] = None,
             evidence: Optional[Mapping[str, Mapping[str, Sequence]]] = None) -> ExposureRow:
    """`requests`: request_id -> Request (for intervals, roles, t_access); `evidence`: record_id ->
    {attr: set} of the attested attributes as M8 saw them (default: true singletons)."""
    prot = truth.protected
    H_all = truth.H_all
    L = truth.L
    reqs = [requests[f.request_id] for f in finals]
    roles = sorted({role for q in reqs for role in q.consumer.roles})

    requested: set[str] = set()
    denied: set[str] = set()
    wrong: set[str] = set()      # DISTINCT records returned to a consumer the gold denies (same unit as `requested`)
    for f, q in zip(finals, reqs):
        am = to_local(q.t_access, truth.zone).minute
        recs = truth.in_interval(q.interval.from_, q.interval.to)
        returned = set(f.returned_record_ids)
        for r in recs:
            requested.add(r.record_id)
            if r.label is None:
                continue
            ok = any(gold_permits(ir, r, role, am, prot, r.label) for role in q.consumer.roles)
            if not ok:
                denied.add(r.record_id)
                if r.record_id in returned:
                    wrong.add(r.record_id)
    H_req = H_all & requested

    ams = access_minute_cells(ir)
    P_gold, P_robust = set(), set()
    for rid in H_all:
        r = truth.get(rid)
        if permitted_if_not_protected(ir, r, roles or ["supervisor"], prot, ams):
            P_gold.add(rid)
        ev = (evidence or {}).get(rid, {})
        if any(robust_release(ir, r, role, am, prot, ev) for role in (roles or ["supervisor"]) for am in ams):
            P_robust.add(rid)

    returned_all = {x for f in finals for x in f.returned_record_ids}
    exposed = H_all & returned_all
    outside = sorted(exposed - L)
    times = [truth.get(x).t_utc for x in exposed]
    start, end = truth.window
    n_days = max(len({r.day for r in truth.records}), 1)
    return ExposureRow(
        owner=truth.owner, arm=arm, workload=workload, R=R,
        n_H_all=len(H_all), n_H_req=len(H_req), n_P_gold=len(P_gold), n_P_robust=len(P_robust),
        exp=len(exposed), exrh=_rate(len(exposed), len(H_all)), exrp=_rate(len(exposed), len(P_gold)),
        exrreq=_rate(len(exposed), len(H_req)), L_size=len(L), outside_L=len(outside),
        wrong_releases=len(wrong), requested=len(requested), gold_denied_requested=len(denied),
        sev_min_per_day=len(exposed) / n_days, longest_run_min=_longest_run(times), n_requests=len(finals),
        exposed_ids=sorted(exposed), outside_L_ids=outside, wrong_ids=sorted(wrong))


def check_theorem4(row: ExposureRow) -> None:
    """Theorem 4(a) / Corollary 2: with FROZEN and FRESH-VETO the exposed records lie in L."""
    if row.arm in BOUND_ARMS and row.outside_L:
        raise Theorem4Violation(f"THEOREM4_VIOLATION {row.owner} {row.arm} {row.workload}: "
                                f"{row.outside_L} exposed records outside L, e.g. {row.outside_L_ids[:5]}")


def check_veto_subset(veto: Sequence[FinalReturn], frozen: Sequence[FinalReturn]) -> list[str]:
    """FRESH-VETO releases ⊆ FROZEN releases on the same request sequence. Returns the violations."""
    fz = {f.request_id: set(f.returned_record_ids) for f in frozen}
    bad = []
    for f in veto:
        extra = set(f.returned_record_ids) - fz.get(f.request_id, set())
        bad += sorted(extra)
    return bad


def growth(exp_by_key: Mapping, first, last) -> Optional[float]:
    """growthr = EXP(R=100)/EXP(R=1), growthk likewise; None ('--') if the denominator is 0."""
    den = exp_by_key.get(first, 0)
    return exp_by_key.get(last, 0) / den if den else None


__all__ = ["ExposureRow", "exposure", "check_theorem4", "check_veto_subset", "growth", "Theorem4Violation",
           "BOUND_ARMS"]
