"""Provider outages (spec 03 §M4 step 3). The status is that of a QUERY at time t_utc.

Modes:
  none            every query answers "ok";
  mcar(r)         each query fails independently with probability r -> "timeout";
                  a retry (attempt + 1) is a new, independent draw;
  burst           per provider, outage starts form a Poisson process (rate_per_day, default 2),
                  each lasting one of duration_min (default 10 or 60, equally likely) -> "unavailable";
                  a retry inside the outage fails again;
  adversarial     outages exactly on the intervals of data/workloads/W3c/outage_targets.parquet
                  (written by M19; columns provider, from_utc, to_utc and optionally owner) -> "unavailable".
Explicit intervals (`from_intervals`) reproduce fixed cases such as q_C.

`clock` never fails (it is local to the PDP).
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Literal, Optional, Sequence

from cpsedge.enterprise_sim.rng import exponential, randint, uniform
from cpsedge.timecore import Interval

UTC = timezone.utc
Mode = Literal["none", "mcar", "burst", "adversarial", "fixed"]
Status = Literal["ok", "timeout", "unavailable"]
NEVER_FAILS = frozenset({"clock"})
DEFAULT_PROVIDERS = ("hr_calendar", "roster")


@dataclass(frozen=True)
class OutageInterval:
    provider: str
    start: datetime
    end: datetime
    owner: Optional[str] = None        # None = every owner (a provider-wide outage)
    status: Status = "unavailable"     # what a query inside the outage gets

    def covers(self, t: datetime, owner: Optional[str]) -> bool:
        return self.start <= t < self.end and (self.owner is None or self.owner == owner)


@dataclass
class OutageModel:
    mode: Mode = "none"
    seed: int = 0
    rate: float = 0.0                                   # mcar
    intervals: list[OutageInterval] = field(default_factory=list)

    def __post_init__(self):
        if self.mode == "mcar" and not 0.0 <= self.rate < 1.0:
            raise ValueError("mcar rate must be in [0, 1)")
        self.intervals.sort(key=lambda o: (o.provider, o.start))
        self._by_provider: dict[str, list[OutageInterval]] = {}
        for o in self.intervals:
            self._by_provider.setdefault(o.provider, []).append(o)
        self._starts = {p: [o.start for o in v] for p, v in self._by_provider.items()}
        self._max_len = {p: max((o.end - o.start for o in v), default=timedelta(0))
                         for p, v in self._by_provider.items()}

    # -- constructors ----------------------------------------------------------
    @classmethod
    def none(cls) -> "OutageModel":
        return cls("none")

    @classmethod
    def mcar(cls, rate: float, seed: int) -> "OutageModel":
        return cls("mcar", seed, rate)

    @classmethod
    def burst(cls, seed: int, start: datetime, end: datetime, providers: Sequence[str] = DEFAULT_PROVIDERS,
              rate_per_day: float = 2.0, duration_min: Sequence[int] = (10, 60)) -> "OutageModel":
        out = []
        for p in providers:
            t, i = start, 0
            while True:
                t = t + timedelta(days=exponential(rate_per_day, seed, p, "burst_gap", i))
                if t >= end:
                    break
                d = duration_min[randint(len(duration_min), seed, p, "burst_len", i)]
                t0 = t.replace(second=0, microsecond=0)           # whole minutes
                out.append(OutageInterval(p, t0, t0 + timedelta(minutes=d)))
                i += 1
        return cls("burst", seed, intervals=out)

    @classmethod
    def from_intervals(cls, items: Iterable[OutageInterval], mode: Mode = "fixed") -> "OutageModel":
        return cls(mode, intervals=list(items))

    @classmethod
    def adversarial(cls, targets: str | Path) -> "OutageModel":
        import pandas as pd

        p = Path(targets)
        if not p.exists():
            raise FileNotFoundError(f"{p}: adversarial outages need the W3c targets of M19")
        df = pd.read_parquet(p)
        owner = df["owner"] if "owner" in df else [None] * len(df)
        items = [OutageInterval(r.provider, _aware(r.from_utc), _aware(r.to_utc), o)
                 for r, o in zip(df.itertuples(index=False), owner)]
        return cls("adversarial", intervals=items)

    # -- queries -----------------------------------------------------------------
    def status(self, provider: str, t_utc: datetime, *, owner: Optional[str] = None, attempt: int = 0,
               key: str = "") -> Status:
        """`key` names the query (e.g. the local day for hr_calendar): different queries at the
        same time are independent draws under mcar."""
        if provider in NEVER_FAILS or self.mode == "none":
            return "ok"
        if self.mode == "mcar":
            u = uniform(self.seed, "mcar", provider, owner, t_utc.isoformat(), attempt, key)
            return "timeout" if u < self.rate else "ok"
        hit = self._hit(provider, t_utc, owner)
        return "ok" if hit is None else hit.status

    def _hit(self, provider: str, t_utc: datetime, owner: Optional[str]) -> Optional[OutageInterval]:
        lst = self._by_provider.get(provider)
        if not lst:
            return None
        starts = self._starts[provider]
        hi = bisect.bisect_right(starts, t_utc)
        lo = bisect.bisect_left(starts, t_utc - self._max_len[provider])
        return next((lst[i] for i in range(lo, hi) if lst[i].covers(t_utc, owner)), None)

    def active(self, provider: str, t_utc: datetime, owner: Optional[str] = None) -> bool:
        return self._hit(provider, t_utc, owner) is not None

    def rows(self) -> list[dict]:
        """outages.parquet rows (mcar and none have no intervals)."""
        return [{"provider": o.provider, "mode": self.mode, "owner": o.owner,
                 "from_utc": o.start, "to_utc": o.end} for o in self.intervals]


def _aware(t) -> datetime:
    t = t.to_pydatetime() if hasattr(t, "to_pydatetime") else t
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


def as_interval(o: OutageInterval) -> Interval:
    return Interval(o.start, o.end)


__all__ = ["Mode", "Status", "OutageInterval", "OutageModel", "DEFAULT_PROVIDERS", "NEVER_FAILS", "as_interval"]
