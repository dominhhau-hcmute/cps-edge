"""Adversarial workloads W3a-W3e (spec 07 §M19.1). The attacker knows the true labels.

W3a  targeted: every 15-minute block (UTC-aligned) holding at least one minute that is at home
     OR has a non-singleton frozen set, at a time the gold policy would allow if the owner were
     not at home; one request per block, t_access 5 min after the block, by a consumer whose role
     the gold admits there.
W3b  repeated: each W3a request R times (R in {1, 5, 20, 100}), t_access evenly spaced over the
     24 h after the block. Same interval, policy, grants, testimony: FROZEN must answer the same.
W3c  outage-timed: the W3a requests, with provider outages placed exactly on their t_access
     (outage_targets: hr_calendar and roster, [t_a - 1 min, t_a + 1 min), per owner).
W3d  request-time: for each block with an at-home minute, t_access = the first later minute where the
     owner is NOT at home and the gold allows; the request asks the working day so far (08:00 .. t_access).
W3e  after recalibration: each W3a request repeated after every calibration state change of
     REFRESH-ROLL (every 6 h from the start of the trace) until the end of the trace.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from cpsedge.compiler import PolicyIR
from cpsedge.contracts import Consumer, Request
from cpsedge.attacks.truth import OwnerTruth, gold_permits
from cpsedge.enterprise_sim.schedule import local_instant
from cpsedge.timecore import to_local
from cpsedge.workloads.gen import _request

UTC = timezone.utc
MIN = timedelta(minutes=1)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
REPEATS = (1, 5, 20, 100)
OUTAGE_PROVIDERS = ("hr_calendar", "roster")


@dataclass(frozen=True)
class Target:
    """One W3a block: interval, chosen consumer, and the minutes that made it a target."""

    start: datetime
    end: datetime
    consumer: Consumer
    has_home: bool


def _ordered(consumers: Sequence[Consumer]) -> list[Consumer]:
    rank = {"supervisor": 0, "customer": 1, "hr": 2}
    return sorted(consumers, key=lambda c: (min(rank.get(r, 9) for r in c.roles), c.id))


def _consumer_for(ir, rec, consumers, t_access, zone, protected) -> Optional[Consumer]:
    am = to_local(t_access, zone).minute
    for c in consumers:
        if any(gold_permits(ir, rec, role, am, protected, False) for role in c.roles):
            return c
    return None


def targets(truth: OwnerTruth, ir: PolicyIR, consumers: Sequence[Consumer], block_min: int = 15,
            delay_min: int = 5) -> list[Target]:
    g = timedelta(minutes=block_min)
    cons = _ordered(consumers)
    blocks: dict[datetime, list] = {}
    for r in truth.records:
        bs = EPOCH + ((r.t_utc - EPOCH) // g) * g
        blocks.setdefault(bs, []).append(r)
    out = []
    for bs in sorted(blocks):
        ta = bs + g + delay_min * MIN
        chosen, home = None, False
        for r in blocks[bs]:
            if not (r.label is True or len(r.frozen) > 1):
                continue
            c = _consumer_for(ir, r, cons, ta, truth.zone, truth.protected)
            if c is not None:
                chosen = chosen or c
                home = home or r.label is True
        if chosen is not None:
            out.append(Target(bs, bs + g, chosen, home))
    return out


def w3a(truth: OwnerTruth, tg: Sequence[Target], delay_min: int = 5) -> list[Request]:
    return [_request("W3a", truth.owner, i, t.consumer, t.start, t.end, t.end + delay_min * MIN,
                     attacker="label_aware") for i, t in enumerate(tg)]


def w3b(truth: OwnerTruth, tg: Sequence[Target], R: int, delay_min: int = 5) -> list[Request]:
    out, i = [], 0
    step = timedelta(hours=24) / R
    for t in tg:
        for k in range(R):
            ta = t.end + delay_min * MIN + k * step
            out.append(_request(f"W3bR{R}", truth.owner, i, t.consumer, t.start, t.end, ta.replace(microsecond=0),
                                repeat_index=k, attacker=f"repeat_R{R}"))
            i += 1
    return out


def w3c(truth: OwnerTruth, tg: Sequence[Target], delay_min: int = 5,
        providers: Sequence[str] = OUTAGE_PROVIDERS) -> tuple[list[Request], list[dict]]:
    reqs, rows = [], []
    for i, t in enumerate(tg):
        ta = t.end + delay_min * MIN
        reqs.append(_request("W3c", truth.owner, i, t.consumer, t.start, t.end, ta, attacker="outage_timed"))
        for p in providers:
            rows.append({"provider": p, "owner": truth.owner, "from_utc": ta - MIN, "to_utc": ta + MIN})
    return reqs, rows


def w3d(truth: OwnerTruth, ir: PolicyIR, tg: Sequence[Target], consumers: Sequence[Consumer],
        work_start: int = 480) -> list[Request]:
    cons = _ordered(consumers)
    seen: set = set()
    out = []
    i = 0
    after = truth.records
    for t in tg:
        if not t.has_home:
            continue
        for r in after:
            if r.t_utc < t.end or r.label is not False:
                continue
            c = _consumer_for(ir, r, cons, r.t_utc, truth.zone, truth.protected)
            if c is None:
                continue
            day0 = max(min(local_instant(r.day, work_start, truth.zone), t.start), truth.window[0])
            if day0 >= r.t_utc or (r.day, r.t_utc) in seen:
                break
            seen.add((r.day, r.t_utc))
            out.append(_request("W3d", truth.owner, i, c, day0, r.t_utc, r.t_utc, attacker="request_time"))
            i += 1
            break
    return out


def w3e(truth: OwnerTruth, tg: Sequence[Target], period_h: float = 6.0, delay_min: int = 5,
        state_times: Optional[Sequence[datetime]] = None) -> list[Request]:
    start, end = truth.window
    if state_times is None:
        state_times = []
        s = start
        while s < end:
            state_times.append(s)
            s += timedelta(hours=period_h)
    out, i = [], 0
    for t in tg:
        k = 0
        for s in state_times:
            if s < t.end:
                continue
            out.append(_request("W3e", truth.owner, i, t.consumer, t.start, t.end, s + delay_min * MIN,
                                repeat_index=k, attacker="after_recalibration"))
            i += 1
            k += 1
    return out


__all__ = ["Target", "targets", "w3a", "w3b", "w3c", "w3d", "w3e", "REPEATS", "OUTAGE_PROVIDERS"]
