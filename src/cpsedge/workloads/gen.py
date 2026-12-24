"""Non-adversarial request generators W1, W2, W4 (spec 03 §M5). W3 lives in M19.

Every draw is a pure function of (seed, workload, owner, index) (enterprise_sim.rng), so a
rerun gives the same file byte for byte. Requests always lie inside the owner's trace window
(the test part loaded in M7); `t_access` is 5 minutes after the end of the interval unless said.

W1  access time uniform over the trace; length uniform in {15 min, 1 h, 6 h}; consumer drawn
    among the owner's consumers whose role some permit rule of the gold policy admits;
    200 requests per owner per trace day.
W2  dashboard: on working days (M4 HR calendar), every 5 min within working hours the supervisor
    reads the last 5 min; twice a day the whole working day so far (at 12:30 and 17:05).
W4  boundary cases: intervals across 08:00, 17:00, midnight, policy version changes and the DST
    days of Europe/Rome (2026-03-29, 2026-10-25); 50 requests per owner.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional, Sequence

from cpsedge.contracts import Consumer, Request
from cpsedge.enterprise_sim.rng import randint, uniform
from cpsedge.enterprise_sim.schedule import local_instant
from cpsedge.timecore import format_utc, to_local

UTC = timezone.utc
MIN = timedelta(minutes=1)
W1_LENGTHS_MIN = (15, 60, 360)
DST_DAYS = {"Europe/Rome": (date(2026, 3, 29), date(2026, 10, 25))}


@dataclass(frozen=True)
class TraceWindow:
    """[start, end) of the records an owner has in the store, and its local days."""

    owner: str
    zone: str
    start: datetime
    end: datetime
    days: tuple[date, ...]

    @property
    def n_days(self) -> int:
        return len(self.days)


@dataclass(frozen=True)
class OwnerSetup:
    window: TraceWindow
    consumers: tuple[Consumer, ...]          # eligible for W1 (role admitted by some permit rule)
    supervisor: Consumer                     # W2 reader
    work_days: tuple[date, ...] = ()         # W2 (M4 HR calendar)
    policy_changes: tuple[datetime, ...] = ()


def _rid(wid: str, owner: str, i: int) -> str:
    return "q-" + "".join(c for c in f"{wid}{owner}" if c.isalnum()) + f"{i:06d}"


def _request(wid: str, owner: str, i: int, consumer: Consumer, a: datetime, b: datetime, t_access: datetime,
             stream: str = "location", repeat_index: int = 0, attacker: Optional[str] = None) -> Request:
    d = {"request_id": _rid(wid, owner, i), "consumer": {"id": consumer.id, "roles": list(consumer.roles)},
         "action": "read", "owner": owner, "stream": stream,
         "interval": {"from": format_utc(a), "to": format_utc(b)}, "t_access": format_utc(t_access),
         "workload": {"id": wid, "repeat_index": repeat_index, **({"attacker": attacker} if attacker else {})}}
    return Request.model_validate(d)


def _floor_min(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


# --------------------------------------------------------------------------
def w1(setup: OwnerSetup, seed: int, per_day: int = 200, lengths_min: Sequence[int] = W1_LENGTHS_MIN,
       delay_min: int = 5) -> list[Request]:
    win, owner = setup.window, setup.window.owner
    if not setup.consumers:
        return []
    out = []
    n = per_day * win.n_days
    span_min = int((win.end - win.start).total_seconds() // 60)
    for i in range(n):
        L = lengths_min[randint(len(lengths_min), seed, "W1", owner, i, "len")]
        L = min(L, span_min)
        off = randint(span_min - L + 1, seed, "W1", owner, i, "start")
        a = win.start + off * MIN
        b = a + L * MIN
        c = setup.consumers[randint(len(setup.consumers), seed, "W1", owner, i, "consumer")]
        out.append(_request("W1", owner, i, c, a, b, b + delay_min * MIN))
    return out


def w2(setup: OwnerSetup, seed: int, work_start: int = 480, work_end: int = 1020, step_min: int = 5,
       full_day_at: Sequence[int] = (750, 1025)) -> list[Request]:
    """`seed` unused (W2 is a fixed schedule); kept for a uniform signature."""
    win, owner, sup = setup.window, setup.window.owner, setup.supervisor
    out: list[Request] = []
    i = 0
    for d in setup.work_days:
        day0 = local_instant(d, work_start, win.zone)
        for m in range(work_start + step_min, work_end + 1, step_min):
            t = local_instant(d, m, win.zone)
            a = t - step_min * MIN
            if win.start <= a and t <= win.end:
                out.append(_request("W2", owner, i, sup, a, t, t))
                i += 1
        for m in full_day_at:
            end_m = min(m, work_end)
            b = local_instant(d, end_m, win.zone)
            a = max(day0, win.start)
            b = min(b, win.end)
            if a < b:
                out.append(_request("W2", owner, i, sup, a, b, local_instant(d, m, win.zone)))
                i += 1
    return out


def w4(setup: OwnerSetup, seed: int, n: int = 50, sides_min: Sequence[int] = (15, 30, 60),
       delay_min: int = 5) -> list[Request]:
    win, owner = setup.window, setup.window.owner
    consumers = setup.consumers or (setup.supervisor,)
    inside = lambda pts: [p for p in pts if win.start < p < win.end]  # noqa: E731
    cand: list[tuple[str, list[datetime]]] = [
        (name, inside([local_instant(d, minute, win.zone) for d in win.days]))
        for name, minute in (("cross_0800", 480), ("cross_1700", 1020), ("midnight", 0))]
    cand.append(("policy_change", inside(setup.policy_changes)))
    cand.append(("dst", inside([datetime(d.year, d.month, d.day, 1, tzinfo=UTC) for d in DST_DAYS.get(win.zone, ())])))
    kinds = [(k, pts) for k, pts in cand if pts]
    if not kinds:
        return []
    out: list[Request] = []
    for i in range(n):
        name, points = kinds[i % len(kinds)]
        for attempt in range(50):
            p = points[randint(len(points), seed, "W4", owner, i, attempt, "point")]
            left = sides_min[randint(len(sides_min), seed, "W4", owner, i, attempt, "left")]
            right = sides_min[randint(len(sides_min), seed, "W4", owner, i, attempt, "right")]
            a, b = _floor_min(p) - left * MIN, _floor_min(p) + right * MIN
            a, b = max(a, win.start), min(b, win.end)
            if a < _floor_min(p) < b:
                c = consumers[randint(len(consumers), seed, "W4", owner, i, "consumer")]
                out.append(_request("W4", owner, i, c, a, b, b + delay_min * MIN))
                break
    return out


GENERATORS = {"W1": w1, "W2": w2, "W4": w4}


__all__ = ["TraceWindow", "OwnerSetup", "w1", "w2", "w4", "GENERATORS", "W1_LENGTHS_MIN", "DST_DAYS"]
