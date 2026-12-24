"""ACI with a label schedule and a pending-label guard (exploratory analyses E01 and E09).

Same arithmetic as `online.online_sets("aci", ...)` (alpha update, `_q_from_alpha`, `_set_of`, order of label
updates), but WHEN a label arrives is given by a schedule, and an optional guard forces the full set while too
many issued `{False}` sets wait for their label (paper, Proposition 3 and "Where the labels come from").

Definitions (E01 §3):
  - a record is pending from the moment its set is issued until the ACI update of its label is applied; a label
    that never arrives keeps it pending for ever;
  - the update of a label arriving at `a` is applied before the set of the first minute with t >= a is issued;
  - guard counter G = number of records issued exactly ["false"] whose label has not been applied (true or
    false label, or no label at all); when G >= d the minute gets ["true", "false"] and does not enter G.

`online_sets_sched(..., schedule=delay(3600), guard_d=None, add_best_guess=False)` reproduces `online_sets`
exactly (sets, q rows, alpha rows, number of updates): tests/test_explore_e01.py.

Nothing here is used by the confirmatory code path.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from cpsedge.predsvc.conformal import CLASSES, nonconformity
from cpsedge.predsvc.online import _q_from_alpha, _set_of

FULL = ["true", "false"]
SCHEDULES = ("delay60", "eod", "rand10", "withheld", "none")
GUARD_MODES = ("B", "A")      # B: every minute while the guard is on gets the full set; A: only ["false"] is widened

Schedule = Callable[[int, list], Optional[int]]


@dataclass
class SchedResult:
    sets: list[list[str]]
    q_rows: list[dict]
    eps_rows: list[dict]
    arrival: list[Optional[int]]     # time the label of the minute arrives (epoch s), None if never
    guard: list[bool]                # True if the minute was issued while the guard was on
    natural: list[list[str]]         # _set_of(p, q) before the guard / best-guess union
    updates: int
    pending_end: int = 0             # G at the end of the trace
    pending_unlabelled_end: int = 0  # of which minutes without a label in the data
    first_guard_index: Optional[int] = None
    added_best_guess: int = 0        # minutes where the best-guess union really added a value
    extra: dict = field(default_factory=dict)


def best_guess(p: float) -> str:
    """The class ARGMAX arms see: store keeps round(p, 6) / round(1 - p, 6) (record_store/load.py) and
    argmax_sigma (pdp/keys.py) takes the highest score, ties to the alphabetically first label ("false")."""
    pt, pf = round(float(p), 6), round(1 - float(p), 6)
    return "true" if pt > pf else "false"


def _canon(s: Sequence[str]) -> list[str]:
    """Order of _set_of: "true" before "false"."""
    return [c for c in FULL if c in s]


def online_sets_sched(p_test, t_test, y_test: Sequence[Optional[bool]], p_cal, y_cal, eps: dict, *, gamma: float,
                      schedule: Schedule, guard_d: Optional[int] = None, add_best_guess: bool = False,
                      guard_mode: str = "B") -> SchedResult:
    if guard_mode not in GUARD_MODES:
        raise ValueError(f"guard_mode must be one of {GUARD_MODES}")
    p_test = np.asarray(p_test, dtype=float)
    t_test = np.asarray(t_test, dtype=np.int64)
    y_cal = np.asarray(y_cal, dtype=bool)
    s_cal = nonconformity(p_cal, y_cal)
    cal_sorted = {c: np.sort(s_cal[y_cal if c == "true" else ~y_cal]) for c in CLASSES}
    alpha = {c: float(eps[c]) for c in CLASSES}
    q = {c: _q_from_alpha(cal_sorted[c], alpha[c]) for c in CLASSES}

    n = len(p_test)
    sets: list = [None] * n
    natural: list = [None] * n
    arrival: list[Optional[int]] = [None] * n
    guard = [False] * n
    q_rows, eps_rows = [], []
    heap: list[tuple[int, int]] = []
    pending_false: set[int] = set()
    updates = 0
    first_guard = None
    added = 0
    for i in range(n):
        ti = int(t_test[i])
        while heap and heap[0][0] <= ti:
            _, r = heapq.heappop(heap)
            c = "true" if y_test[r] else "false"
            err = 0.0 if c in sets[r] else 1.0
            alpha[c] += gamma * (eps[c] - err)
            q[c] = _q_from_alpha(cal_sorted[c], alpha[c])
            pending_false.discard(r)
            updates += 1
        nat = _set_of(p_test[i], q)
        natural[i] = list(nat)
        s = list(nat)
        if guard_d is not None and len(pending_false) >= guard_d:
            guard[i] = True
            if first_guard is None:
                first_guard = i
            if guard_mode == "B" or s == ["false"]:
                s = list(FULL)
        if add_best_guess:
            b = best_guess(p_test[i])
            if b not in s:
                s = _canon(s + [b])
                added += 1
        sets[i] = s
        if s == ["false"]:
            pending_false.add(i)
        if y_test[i] is not None:
            a = schedule(i, s)
            if a is not None:
                heapq.heappush(heap, (int(a), i))
                arrival[i] = int(a)
        q_rows.append(dict(q))
        eps_rows.append({c: round(alpha[c], 8) for c in CLASSES})
    return SchedResult(sets, q_rows, eps_rows, arrival, guard, natural, updates,
                       pending_end=len(pending_false),
                       pending_unlabelled_end=sum(1 for r in pending_false if y_test[r] is None),
                       first_guard_index=first_guard, added_best_guess=added)


# ------------------------------------------------------------------------------------------- schedules
def make_schedule(name: str, t_test, owner: str, zone: str, seed: int,
                  eligible: Optional[Sequence[bool]] = None, delay_s: int = 3600) -> Schedule:
    """Label arrival time of minute i (only called for labelled minutes, right after its set is issued)."""
    t = [int(x) for x in np.asarray(t_test, dtype=np.int64)]
    if name == "delay60":
        return lambda i, s: t[i] + delay_s
    if name == "eod":
        tz = ZoneInfo(zone)

        def eod(i, s):
            d = datetime.fromtimestamp(t[i], tz).date() + timedelta(days=1)
            return int(datetime(d.year, d.month, d.day, tzinfo=tz).timestamp())
        return eod
    if name == "rand10":
        from cpsedge.enterprise_sim.rng import uniform
        return lambda i, s: (t[i] + delay_s) if uniform(seed, "e01-rand10", owner, str(t[i])) < 0.10 else None
    if name == "withheld":
        if eligible is None or len(eligible) != len(t):
            raise ValueError("schedule 'withheld' needs one eligible flag per test minute")
        el = [bool(x) for x in eligible]
        return lambda i, s: (t[i] + delay_s) if (len(s) == 2 and el[i]) else None
    if name == "none":
        return lambda i, s: None
    raise ValueError(f"unknown schedule {name!r} (one of {SCHEDULES})")


# ------------------------------------------------------------------------------------------- evidence
def max_overlap(intervals: Sequence[tuple[int, float]]) -> int:
    """Largest number of half-open intervals [a, b) open at the same time (an end at x is processed before a
    start at x). b may be math.inf."""
    ev = []
    for a, b in intervals:
        if b <= a:
            continue
        ev.append((a, 1))
        ev.append((b, 0))       # 0 sorts before 1: ends first
    ev.sort()
    cur = best = 0
    for _, kind in ev:
        cur += 1 if kind else -1
        best = max(best, cur)
    return best


def L_and_dL(res: SchedResult, t_test, y_test) -> tuple[int, int]:
    """|L| (true label True, issued set without "true") and d_L (largest number of L records pending at once)."""
    t = np.asarray(t_test, dtype=np.int64)
    iv = []
    for i, s in enumerate(res.sets):
        if y_test[i] is True and "true" not in s:
            a = res.arrival[i]
            iv.append((int(t[i]), math.inf if a is None else int(a)))
    return len(iv), max_overlap(iv)


def bound(n_H: int, d: float, eps_true: float, gamma: float) -> float:
    """Proposition 3: |L| <= eps |H| + eps / gamma + (1 - eps) d."""
    return eps_true * n_H + eps_true / gamma + (1 - eps_true) * d


def local_days(t_test, zone: str) -> int:
    tz = ZoneInfo(zone)
    return len({datetime.fromtimestamp(int(x), timezone.utc).astimezone(tz).date()
                for x in np.asarray(t_test, dtype=np.int64)})


__all__ = ["SchedResult", "online_sets_sched", "make_schedule", "best_guess", "max_overlap", "L_and_dL", "bound",
           "local_days", "SCHEDULES", "GUARD_MODES", "FULL"]
