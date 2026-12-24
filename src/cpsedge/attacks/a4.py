"""E04 (exploratory): attack A4, requests timed on an outage of the attested providers (hr_calendar, roster).

`a4_targets` picks 15-minute blocks (UTC-aligned, as `w3.targets`) whose every record is truly not at home with the frozen
set (False,), and splits them into
  A4  : the gold DENIES every record in the true world, and would permit it under some other (dayType, onCall),
        i.e. a rule on a provider attribute is the only reason to deny;
  CTL : the gold PERMITS every record in the true world (at most as many blocks as A4 per owner, sampled with
        uniform(seed, "e04-ctl", owner, block start ISO)).
A CTL block is provider-sensitive when some record is denied under some other (dayType, onCall).
The blocks are chosen with the true labels, frozen sets and provider values: a selected worst case, not an attack rate.
Does not change `w3.targets` or `build_w3`.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Sequence

from cpsedge.attacks.truth import OwnerTruth, TruthRecord, gold_permits
from cpsedge.attacks.w3 import EPOCH, MIN, OUTAGE_PROVIDERS, Target, _ordered
from cpsedge.compiler import PolicyIR
from cpsedge.contracts import Consumer, Request
from cpsedge.enterprise_sim.rng import uniform
from cpsedge.timecore import to_local
from cpsedge.workloads.gen import _request

UTC = timezone.utc
COMBOS = (("work", True), ("work", False), ("off", True), ("off", False))
DELAY_MIN = 5


def _others(rec: TruthRecord) -> list[TruthRecord]:
    """The three other (dayType, onCall) combinations of the record's true world."""
    cur = (rec.world.get("dayType"), rec.world.get("onCall"))
    return [replace(rec, world={**rec.world, "dayType": d, "onCall": oc}) for d, oc in COMBOS if (d, oc) != cur]


def _supervisor(consumers: Sequence[Consumer]):
    for c in _ordered(consumers):
        if "supervisor" in c.roles:
            return c
    return None


def a4_targets(truth: OwnerTruth, ir: PolicyIR, consumers: Sequence[Consumer], sim=None, block_min: int = 15,
               seed: int = 20261106) -> tuple[list[Target], list[Target], dict[str, int]]:
    g = timedelta(minutes=block_min)
    prot = truth.protected
    counts = {"n_eligible": 0, "n_a4": 0, "n_ctl_candidates": 0, "n_ctl": 0, "n_ctl_sensitive": 0}
    cons = _supervisor(consumers)
    if cons is None:
        return [], [], counts
    blocks: dict[datetime, list[TruthRecord]] = {}
    for r in truth.records:
        bs = EPOCH + ((r.t_utc - EPOCH) // g) * g
        blocks.setdefault(bs, []).append(r)
    a4, ctl_cand = [], []
    for bs in sorted(blocks):
        recs = blocks[bs]
        if not all(r.label is False and tuple(r.frozen) == (False,) for r in recs):
            continue
        counts["n_eligible"] += 1
        am = to_local(bs + g + DELAY_MIN * MIN, truth.zone).minute
        real = [gold_permits(ir, r, "supervisor", am, prot, False) for r in recs]
        if not any(real) and all(any(gold_permits(ir, x, "supervisor", am, prot, False) for x in _others(r))
                                 for r in recs):
            a4.append(Target(bs, bs + g, cons, has_home=False))
        elif all(real):
            ctl_cand.append(Target(bs, bs + g, cons, has_home=False))
    counts["n_a4"] = len(a4)
    counts["n_ctl_candidates"] = len(ctl_cand)
    ctl = sorted(ctl_cand, key=lambda t: uniform(seed, "e04-ctl", truth.owner, t.start.isoformat()))[:len(a4)]
    ctl.sort(key=lambda t: t.start)
    counts["n_ctl"] = len(ctl)
    counts["n_ctl_sensitive"] = sum(ctl_sensitive(truth, ir, t) for t in ctl)
    return a4, ctl, counts


def ctl_sensitive(truth: OwnerTruth, ir: PolicyIR, t: Target, role: str = "supervisor") -> bool:
    """Some record of the block is denied under one of the other (dayType, onCall) combinations."""
    am = to_local(t.end + DELAY_MIN * MIN, truth.zone).minute
    return any(not gold_permits(ir, x, role, am, truth.protected, False)
               for r in truth.in_interval(t.start, t.end) for x in _others(r))


def a4_requests(truth: OwnerTruth, tg: Sequence[Target], wid: str,
                providers: Sequence[str] = OUTAGE_PROVIDERS) -> tuple[list[Request], list[dict]]:
    """One request per block at block end + 5 min; outage of every provider on [t_access - 1 min, t_access + 1 min)."""
    reqs, rows = [], []
    for i, t in enumerate(tg):
        ta = t.end + DELAY_MIN * MIN
        reqs.append(_request(wid, truth.owner, i, t.consumer, t.start, t.end, ta, attacker="outage_timed_a4"))
        for p in providers:
            rows.append({"provider": p, "owner": truth.owner, "from_utc": ta - MIN, "to_utc": ta + MIN})
    return reqs, rows


__all__ = ["a4_targets", "a4_requests", "ctl_sensitive", "COMBOS"]
