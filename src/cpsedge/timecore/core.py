"""M1 timecore: the single definition of local minute, interval and policy cell.

Spec: 03 §M1. Every other module takes local time from here, never from its own
datetime arithmetic.

Conventions (README "Quy ước chung"):
- Instants are timezone-aware UTC datetimes. Naive datetimes are rejected.
- Intervals are half-open [start, end).
- Local time comes only from the owner's IANA zone, via zoneinfo.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Iterable, Iterator, Union
from zoneinfo import ZoneInfo

MINUTES_PER_DAY = 1440
UTC = timezone.utc

Instant = Union[datetime, str]

# Comparison operators a policy may use on `minute` (05 §M10 IR: cmp rel).
_SUPPORTED_RELS = frozenset({"<", "<=", ">", ">=", "==", "!="})


class TimecoreError(ValueError):
    """Raised for inputs that violate the time conventions."""


# --------------------------------------------------------------------------
# Instants
# --------------------------------------------------------------------------
def parse_utc(t: Instant) -> datetime:
    """Return an aware UTC datetime from a datetime or an ISO-8601 string.

    Accepts '2026-11-03T03:30:00Z' and '+00:00' offsets. Naive datetimes and
    strings without an offset are rejected: the spec stores every instant in UTC.
    """
    if isinstance(t, str):
        s = t.strip()
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError as e:
            raise TimecoreError(f"not an ISO-8601 instant: {t!r}") from e
    elif isinstance(t, datetime):
        dt = t
    else:
        raise TimecoreError(f"expected datetime or ISO string, got {type(t).__name__}")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise TimecoreError(f"naive datetime is not allowed (store UTC): {t!r}")
    return dt.astimezone(UTC)


def format_utc(t: datetime) -> str:
    """ISO-8601 with a trailing Z, seconds precision (the JSON convention)."""
    return parse_utc(t).strftime("%Y-%m-%dT%H:%M:%SZ")


@lru_cache(maxsize=64)
def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception as e:  # ZoneInfoNotFoundError, ValueError
        raise TimecoreError(
            f"unknown IANA time zone {name!r} (on Windows install the 'tzdata' package)"
        ) from e


# --------------------------------------------------------------------------
# Local view
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class LocalView:
    """Local wall-clock view of one UTC instant.

    weekday: ISO, Monday=1 .. Sunday=7.
    minute:  minutes since local midnight, 0..1439 (wall clock, not elapsed time).
    fold:    1 for the second occurrence of a repeated wall-clock time on a
             DST fall-back day, else 0. Policies see `minute` only, so both
             occurrences share the same minute (03 §M1 step 1).
    """

    date: date
    weekday: int
    minute: int
    fold: int

    def as_dict(self) -> dict:
        return {"date": self.date.isoformat(), "weekday": self.weekday,
                "minute": self.minute, "fold": self.fold}


def to_local(t_utc: Instant, zone: str) -> LocalView:
    """Map a UTC instant to the owner's local date, weekday, minute and fold.

    >>> to_local("2026-11-03T03:30:00Z", "Asia/Ho_Chi_Minh").as_dict()
    {'date': '2026-11-03', 'weekday': 2, 'minute': 630, 'fold': 0}
    """
    loc = parse_utc(t_utc).astimezone(_zone(zone))
    return LocalView(
        date=loc.date(),
        weekday=loc.isoweekday(),
        minute=loc.hour * 60 + loc.minute,
        fold=loc.fold,
    )


# --------------------------------------------------------------------------
# Intervals and record instants
# --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Interval:
    """Half-open UTC interval [start, end). JSON field names are `from`/`to`."""

    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        s, e = parse_utc(self.start), parse_utc(self.end)
        if s >= e:
            raise TimecoreError(f"interval needs from < to, got [{format_utc(s)}, {format_utc(e)})")
        object.__setattr__(self, "start", s)
        object.__setattr__(self, "end", e)

    @classmethod
    def of(cls, start: Instant, end: Instant) -> "Interval":
        return cls(parse_utc(start), parse_utc(end))

    @classmethod
    def from_json(cls, obj: dict) -> "Interval":
        return cls.of(obj["from"], obj["to"])

    def to_json(self) -> dict:
        return {"from": format_utc(self.start), "to": format_utc(self.end)}

    def __contains__(self, t: Instant) -> bool:
        x = parse_utc(t)
        return self.start <= x < self.end

    @property
    def duration_s(self) -> float:
        return (self.end - self.start).total_seconds()


def iter_records(i: Interval, period_s: int = 60) -> Iterator[datetime]:
    """Record instants start, start+period, ... strictly before end.

    The grid is anchored at `i.start`. Record ids use these instants
    (`{owner}/{stream}/{t_utc}`).
    """
    if period_s <= 0:
        raise TimecoreError("period_s must be positive")
    step = timedelta(seconds=period_s)
    t = i.start
    while t < i.end:
        yield t
        t += step


# --------------------------------------------------------------------------
# Policy cells (Lemma 1)
# --------------------------------------------------------------------------
def _cut_points(rel: str, c: int) -> tuple[int, ...]:
    if rel in ("<=", ">"):
        return (c + 1,)
    if rel in ("<", ">="):
        return (c,)
    if rel in ("==", "!="):
        return (c, c + 1)
    raise TimecoreError(f"unsupported comparison {rel!r} on minute")


def cells(comparisons: Iterable[tuple[str, int]]) -> list[int]:
    """Sorted breakpoints [0, ..., 1440] from every `minute <rel> c` in phi_eff and K.

    Cell k is the half-open minute range [bp[k], bp[k+1]). Within one cell every
    comparison listed keeps one truth value (Lemma 1), so the PDP can group
    records by cell. Constants outside the domain only add the outer points.

    >>> cells([(">=", 480), ("<=", 1020)])
    [0, 480, 1021, 1440]
    """
    points = {0, MINUTES_PER_DAY}
    for rel, c in comparisons:
        if rel not in _SUPPORTED_RELS:
            raise TimecoreError(f"unsupported comparison {rel!r} on minute")
        if isinstance(c, bool) or not isinstance(c, int):
            raise TimecoreError(f"minute constant must be int, got {c!r}")
        for p in _cut_points(rel, c):
            if 0 < p < MINUTES_PER_DAY:
                points.add(p)
    return sorted(points)


def cell_of(minute: int, breakpoints: list[int]) -> int:
    """Index k of the cell [bp[k], bp[k+1]) that holds `minute`."""
    if not 0 <= minute < MINUTES_PER_DAY:
        raise TimecoreError(f"minute out of range 0..1439: {minute}")
    if len(breakpoints) < 2 or breakpoints[0] != 0 or breakpoints[-1] != MINUTES_PER_DAY:
        raise TimecoreError("breakpoints must start at 0 and end at 1440 (use cells())")
    return bisect_right(breakpoints, minute) - 1


def compare(minute: int, rel: str, c: int) -> bool:
    """Truth value of `minute <rel> c`; shared by tests and evaluators."""
    if rel == "<":
        return minute < c
    if rel == "<=":
        return minute <= c
    if rel == ">":
        return minute > c
    if rel == ">=":
        return minute >= c
    if rel == "==":
        return minute == c
    if rel == "!=":
        return minute != c
    raise TimecoreError(f"unsupported comparison {rel!r} on minute")