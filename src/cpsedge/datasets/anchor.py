"""Re-anchoring source days onto the experiment year (spec 03 §M3 step 2).

Spec requirement: each source day maps to a day of the year with the SAME
weekday, day order is kept, and the local minute is kept. The wall time is then
placed in the owner's zone.

Real ExtraSensory traces can stretch over months with long breaks (one
participant: ~4 months for ~8 days of data), which would overflow the year.
So the day sequence is first COMPACTED:
- a gap of <= 7 days between consecutive data days is kept as is;
- a longer gap g is shortened to (g mod 7), or 7 when that is 0 -- the
  shortest gap with the same weekday change.
Weekday, order and minute are therefore preserved; only empty weeks disappear.
`compacted_gaps` counts how many gaps were shortened (reported in owners.csv).

Anchor (not fixed by the spec):
- default: the first day goes to the first date on/after `start` (Nov 1) with
  its weekday; if the trace would leave the year, the start moves back by whole weeks;
- DST test owners: a data day with the weekday of `cover` (2026-03-29 or
  2026-10-25 for Europe/Rome) is placed exactly on `cover`, so W4 has records on a
  DST day; `covered` = that day has data.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

from cpsedge.timecore import to_local

UTC = timezone.utc


@dataclass(frozen=True)
class AnchorPlan:
    mapping: dict[date, date]      # source local day -> anchored local day
    covered: Optional[bool]        # None when no cover date was asked
    compacted_gaps: int
    first_anchor: date

    def shift_of(self, d: date) -> int:
        return (self.mapping[d] - d).days


def compact_offsets(days: list[date]) -> tuple[list[int], int]:
    """Day offsets from the first day after compacting long gaps (weekdays kept)."""
    offs, n_compacted = [0], 0
    for prev, cur in zip(days, days[1:]):
        g = (cur - prev).days
        if g > 7:
            g = g % 7 or 7
            n_compacted += 1
        offs.append(offs[-1] + g)
    return offs, n_compacted


def anchor_days(days: Iterable[date], year: int, start: Optional[date] = None,
                cover: Optional[date] = None) -> AnchorPlan:
    ds = sorted(set(days))
    if not ds:
        raise ValueError("no days to anchor")
    offs, n_comp = compact_offsets(ds)
    span = offs[-1]
    year_first, year_last = date(year, 1, 1), date(year, 12, 31)
    if span > (year_last - year_first).days:
        raise ValueError(f"compacted trace of {span} days does not fit in one year")

    def fits(base: date) -> bool:
        return base >= year_first and base + timedelta(span) <= year_last

    base: Optional[date] = None
    covered: Optional[bool] = None
    if cover is not None:
        covered = False
        mid = span / 2
        cands = sorted((i for i, d in enumerate(ds) if d.weekday() == cover.weekday()),
                       key=lambda i: (abs(offs[i] - mid), i))
        for i in cands:
            b = cover - timedelta(offs[i])
            if fits(b):
                base, covered = b, True
                break
        if base is None:  # no data day with that weekday: centre the trace on `cover`
            b = cover - timedelta(span // 2)
            b -= timedelta((b.weekday() - ds[0].weekday()) % 7)
            while not fits(b):
                b += timedelta(7) if b < year_first else -timedelta(7)
            base = b
    else:
        start = start or date(year, 11, 1)
        base = start + timedelta((ds[0].weekday() - start.weekday()) % 7)
        while not fits(base):
            base -= timedelta(7)
    assert base.weekday() == ds[0].weekday()
    mapping = {d: base + timedelta(o) for d, o in zip(ds, offs)}
    return AnchorPlan(mapping, covered, n_comp, base)


def local_to_utc(d: date, minute: int, zone: str, fold: int = 0) -> Optional[datetime]:
    """UTC instant of local wall time (d, minute) in `zone`; None if that time does not exist (DST gap)."""
    naive = datetime(d.year, d.month, d.day, minute // 60, minute % 60, fold=fold, tzinfo=ZoneInfo(zone))
    u = naive.astimezone(UTC)
    back = to_local(u, zone)
    if back.date != d or back.minute != minute:
        return None
    return u
