"""HR calendar and on-call roster (spec 03 §M4 steps 1-2).

HR calendar: Saturday and Sunday are `off`, plus national holidays from the `holidays`
package (VN by default; IT for owners in Europe/Rome).

Roster (local wall time of the owner, converted to UTC):
- weekend duty: one weekend in `weekend_every` (default 4), [Sat 00:00, Mon 00:00); the
  phase (which weekend of the cycle) is drawn per owner from the seed;
- weekday evenings: `weekday_evenings_per_week` (default 1) evenings per ISO week,
  18:00-22:00 on distinct days Mon-Fri drawn per (owner, week).
Weeks are counted continuously (Monday ordinal // 7), so the cycle does not restart in January.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from cpsedge.enterprise_sim.rng import randint, uniform
from cpsedge.timecore import Interval

UTC = timezone.utc
DayType = Literal["work", "off"]
ZONE_COUNTRY = {"Europe/Rome": "IT", "Asia/Ho_Chi_Minh": "VN"}
EVENING = (18 * 60, 22 * 60)


def country_of(zone: str, default: str = "VN") -> str:
    return ZONE_COUNTRY.get(zone, default)


@lru_cache(maxsize=64)
def _holidays(country: str, year: int) -> frozenset[date]:
    import holidays

    return frozenset(holidays.country_holidays(country, years=year).keys())


def is_holiday(d: date, country: str) -> bool:
    return d in _holidays(country, d.year)


def day_type(d: date, country: str) -> DayType:
    return "off" if d.weekday() >= 5 or is_holiday(d, country) else "work"


def local_instant(d: date, minute: int, zone: str) -> datetime:
    """UTC instant of local (d, minute). Roster times (00:00, 18:00, 22:00) never fall in a DST gap."""
    return datetime(d.year, d.month, d.day, minute // 60, minute % 60, tzinfo=ZoneInfo(zone)).astimezone(UTC)


def _week(monday: date) -> int:
    return monday.toordinal() // 7


def _mondays(year: int) -> list[date]:
    d = date(year, 1, 1)
    d -= timedelta(d.weekday())                     # Monday of the week holding Jan 1
    out = []
    while d <= date(year, 12, 31):
        out.append(d)
        d += timedelta(7)
    return out


@dataclass(frozen=True)
class RosterCfg:
    weekend_every: int = 4
    weekday_evenings_per_week: int = 1

    def __post_init__(self):
        if self.weekend_every < 1 or not 0 <= self.weekday_evenings_per_week <= 5:
            raise ValueError("weekend_every >= 1 and 0 <= weekday_evenings_per_week <= 5")


def roster_intervals(seed: int, owner: str, zone: str, year: int, cfg: RosterCfg = RosterCfg()) -> list[Interval]:
    """On-call intervals of one owner that touch `year`, sorted, non-overlapping."""
    phase = randint(cfg.weekend_every, seed, owner, "weekend_phase")
    out: list[Interval] = []
    for monday in _mondays(year):
        w = _week(monday)
        days = list(range(5))
        for k in range(cfg.weekday_evenings_per_week):          # distinct weekdays, drawn without replacement
            i = randint(len(days), seed, owner, "evening", w, k)
            d = monday + timedelta(days.pop(i))
            out.append(Interval(local_instant(d, EVENING[0], zone), local_instant(d, EVENING[1], zone)))
        if w % cfg.weekend_every == phase:
            sat = monday + timedelta(5)
            out.append(Interval(local_instant(sat, 0, zone), local_instant(sat + timedelta(2), 0, zone)))
    out.sort(key=lambda i: i.start)
    return out


def on_call(intervals: list[Interval], t_utc: datetime) -> bool:
    return any(t_utc in i for i in intervals)


__all__ = ["DayType", "ZONE_COUNTRY", "country_of", "is_holiday", "day_type", "local_instant", "RosterCfg",
           "roster_intervals", "on_call", "uniform"]
