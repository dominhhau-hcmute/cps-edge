"""Unavailable spans and gap shaping (spec 06 §M15 step 3, Definition 6).

The public response never says WHY a minute is missing: redacted, withheld, suppressed at the
source and never recorded all become one `unavailable` list (the complement of what is returned).

Gap shaping with block length g > 0 (minutes; blocks aligned on UTC multiples of g):
  1. every unavailable span is widened outward to multiples of g; records in the widening are held;
  2. each g-block is held as a whole iff HMAC_SHA256(key, "owner|block_start") < rho * 2^256,
     so a repeated request sees the same gaps.
"""
from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable

from cpsedge.timecore import Interval, format_utc

UTC = timezone.utc
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def spans_missing(interval: Interval, present: Iterable[datetime], period_s: int = 60) -> list[tuple[datetime, datetime]]:
    """Maximal [a, b) on the record grid of `interval` with no time in `present`."""
    have = set(present)
    step = timedelta(seconds=period_s)
    out: list[list[datetime]] = []
    t = interval.start
    while t < interval.end:
        if t not in have:
            if out and out[-1][1] == t:
                out[-1][1] = t + step
            else:
                out.append([t, t + step])
        t += step
    return [(a, min(b, interval.end)) for a, b in out]


def _floor(t: datetime, g: timedelta) -> datetime:
    return EPOCH + ((t - EPOCH) // g) * g


def _ceil(t: datetime, g: timedelta) -> datetime:
    f = _floor(t, g)
    return f if f == t else f + g


@dataclass(frozen=True)
class GapShaping:
    g_min: int = 0                 # {0, 15, 30, 60}
    rho: float = 0.0               # {0, 0.02, 0.05, 0.1}
    key: bytes = b""               # PDP's PRF key

    def __post_init__(self):
        if self.g_min < 0 or not 0.0 <= self.rho <= 1.0:
            raise ValueError("g_min >= 0 and 0 <= rho <= 1")
        if self.g_min == 0 and self.rho > 0:
            raise ValueError("rho > 0 needs g_min > 0 (blocks of length g)")
        if self.rho > 0 and not self.key:
            raise ValueError("rho > 0 needs a PRF key")

    @property
    def active(self) -> bool:
        return self.g_min > 0

    def block_held(self, owner: str, block_start: datetime) -> bool:
        if self.rho <= 0:
            return False
        d = hmac.new(self.key, f"{owner}|{format_utc(block_start)}".encode("utf-8"), hashlib.sha256).digest()
        return int.from_bytes(d, "big") < int(self.rho * 2 ** 256)

    def allowed(self, interval: Interval, owner: str, releasable: Iterable[datetime], period_s: int = 60) -> set[datetime]:
        """Times that may be returned, out of the releasable ones."""
        rel = set(releasable)
        if not self.active:
            return rel
        g = timedelta(minutes=self.g_min)
        held: list[tuple[datetime, datetime]] = []
        for a, b in spans_missing(interval, rel, period_s):
            held.append((max(_floor(a, g), interval.start), min(_ceil(b, g), interval.end)))
        bs = _floor(interval.start, g)
        while bs < interval.end:
            if self.block_held(owner, bs):
                held.append((max(bs, interval.start), min(bs + g, interval.end)))
            bs += g
        return {t for t in rel if not any(a <= t < b for a, b in held)}


__all__ = ["GapShaping", "spans_missing"]
