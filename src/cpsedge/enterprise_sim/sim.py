"""M4 enterprise_sim: HR calendar, roster, outages, consumers (spec 03 §M4).

Every lookup is a pure function of (seed, owner, day / time): replaying it for another arm
gives exactly the same context. The parquet files under data/enterprise/ are a record of
the same functions (for M19, the analysis and the result bundles), not a second source.

    sim = EnterpriseSim.from_config(common, owners)          # owners: {owner: zone}
    sim.hr_calendar("an", date(2026, 11, 7))                 # "off" (Saturday)
    sim.on_call("an", t_utc)
    sim.provider_status("roster", t_utc, owner="an", attempt=0)
    sim.consumers("an")                                      # 1 supervisor, 2 customers, 1 hr
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
from pathlib import Path
from typing import Mapping, Optional, Sequence

from cpsedge.contracts import Consumer
from cpsedge.enterprise_sim.outages import DEFAULT_PROVIDERS, OutageModel, Status
from cpsedge.enterprise_sim.schedule import (
    DayType,
    RosterCfg,
    country_of,
    day_type,
    on_call,
    roster_intervals,
)
from cpsedge.timecore import Interval, to_local

UTC = timezone.utc
CONSUMER_ROLES = (("sup", "supervisor"), ("cus1", "customer"), ("cus2", "customer"), ("hr", "hr"))


def consumers_of(owner: str) -> list[Consumer]:
    """Spec 03 §M4 step 4: 1 supervisor, 2 customers, 1 hr per owner."""
    return [Consumer(id=f"{owner}-{suffix}", roles=[role]) for suffix, role in CONSUMER_ROLES]


@dataclass
class EnterpriseSim:
    seed: int
    owners: Mapping[str, str]                  # owner -> IANA zone
    year: int
    holidays_country: str = "VN"
    roster_cfg: RosterCfg = field(default_factory=RosterCfg)
    outages: OutageModel = field(default_factory=OutageModel.none)
    roster_overrides: Mapping[str, list[Interval]] = field(default_factory=dict)   # fixed cases (spec 09 §9.1)

    def __post_init__(self):
        self._roster: dict[str, list[Interval]] = {o: sorted(v, key=lambda i: i.start)
                                                   for o, v in self.roster_overrides.items()}

    # -- construction --------------------------------------------------------
    @classmethod
    def from_config(cls, common, owners: Mapping[str, str], outages: Optional[OutageModel] = None) -> "EnterpriseSim":
        ent = common.enterprise or {}
        r = ent.get("roster") or {}
        return cls(seed=common.seed, owners=dict(owners), year=common.year,
                   holidays_country=ent.get("holidays_country", "VN"),
                   roster_cfg=RosterCfg(int(r.get("weekend_every", 4)), int(r.get("weekday_evenings_per_week", 1))),
                   outages=outages or OutageModel.none())

    def with_outages(self, outages: OutageModel) -> "EnterpriseSim":
        """Same calendar and roster, another outage mode (one sim per experiment cell)."""
        return EnterpriseSim(self.seed, self.owners, self.year, self.holidays_country, self.roster_cfg, outages,
                             self.roster_overrides)

    # -- lookups (spec 03 §M4 interface) ---------------------------------------
    def zone(self, owner: str) -> str:
        try:
            return self.owners[owner]
        except KeyError:
            raise KeyError(f"unknown owner {owner!r}") from None

    def country(self, owner: str) -> str:
        return country_of(self.zone(owner), self.holidays_country)

    def hr_calendar(self, owner: str, date_local: date) -> DayType:
        return day_type(date_local, self.country(owner))

    def day_type_at(self, owner: str, t_utc: datetime) -> DayType:
        """dayType of the record at t_utc (local date of the owner)."""
        return self.hr_calendar(owner, to_local(t_utc, self.zone(owner)).date)

    def roster(self, owner: str) -> list[Interval]:
        if owner not in self._roster:
            self._roster[owner] = roster_intervals(self.seed, owner, self.zone(owner), self.year, self.roster_cfg)
        return self._roster[owner]

    def on_call(self, owner: str, t_utc: datetime) -> bool:
        return on_call(self.roster(owner), t_utc)

    def provider_status(self, provider: str, t_utc: datetime, *, owner: Optional[str] = None,
                        attempt: int = 0, key: str = "") -> Status:
        return self.outages.status(provider, t_utc, owner=owner, attempt=attempt, key=key)

    def consumers(self, owner: str) -> list[Consumer]:
        self.zone(owner)
        return consumers_of(owner)

    @cached_property
    def year_span(self) -> tuple[datetime, datetime]:
        return datetime(self.year, 1, 1, tzinfo=UTC), datetime(self.year + 1, 1, 1, tzinfo=UTC)


# --------------------------------------------------------------------------
# Config helpers
# --------------------------------------------------------------------------
def outage_model(common, mode: str, *, rate: Optional[float] = None, targets: Optional[str | Path] = None,
                 providers: Sequence[str] = DEFAULT_PROVIDERS) -> OutageModel:
    """OutageModel for one experiment cell from common.yaml `outages`."""
    o = common.outages or {}
    if mode == "none":
        return OutageModel.none()
    if mode == "mcar":
        if rate is None:
            raise ValueError(f"mcar needs a rate, one of {o.get('mcar_rates')}")
        return OutageModel.mcar(rate, common.seed)
    if mode == "burst":
        b = o.get("burst") or {}
        start, end = datetime(common.year, 1, 1, tzinfo=UTC), datetime(common.year + 1, 1, 1, tzinfo=UTC)
        return OutageModel.burst(common.seed, start, end, providers, float(b.get("rate_per_day", 2)),
                                 tuple(b.get("duration_min", (10, 60))))
    if mode == "adversarial":
        return OutageModel.adversarial(targets or "data/workloads/W3c/outage_targets.parquet")
    raise ValueError(f"unknown outage mode {mode!r}")


def load_owners(owners_csv: str | Path, included_only: bool = True) -> dict[str, str]:
    """{owner: time_zone} from results/data/owners.csv."""
    import pandas as pd

    df = pd.read_csv(owners_csv)
    if included_only and "included" in df:
        df = df[df["included"].astype(int) == 1]
    return dict(zip(df["owner"], df["time_zone"]))


# --------------------------------------------------------------------------
# data/enterprise/*.parquet (spec 02 §2.4)
# --------------------------------------------------------------------------
def simulate(sim: EnterpriseSim, out_dir: str | Path, outage_models: Sequence[OutageModel] = ()) -> dict[str, Path]:
    import pandas as pd

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    owners = sorted(sim.owners)
    first, last = date(sim.year, 1, 1), date(sim.year, 12, 31)
    days = [first + timedelta(i) for i in range((last - first).days + 1)]

    cal = pd.DataFrame([{"owner": o, "date_local": d.isoformat(), "dayType": sim.hr_calendar(o, d)}
                        for o in owners for d in days])
    ros = pd.DataFrame([{"owner": o, "from_utc": i.start, "to_utc": i.end} for o in owners for i in sim.roster(o)],
                       columns=["owner", "from_utc", "to_utc"])
    rows = [r for m in outage_models for r in m.rows()]
    outg = pd.DataFrame(rows, columns=["provider", "mode", "owner", "from_utc", "to_utc"])
    outg["owner"] = outg["owner"].astype("string")
    for c in ("from_utc", "to_utc"):
        ros[c] = pd.to_datetime(ros[c], utc=True).astype("datetime64[s, UTC]")
        outg[c] = pd.to_datetime(outg[c], utc=True).astype("datetime64[s, UTC]")
    cons = pd.DataFrame([{"consumer": c.id, "roles": list(c.roles), "owner": o}
                         for o in owners for c in sim.consumers(o)])
    paths = {
        "hr_calendar": out / "hr_calendar.parquet",
        "roster": out / "roster.parquet",
        "outages": out / "outages.parquet",
        "consumers": out / "consumers.parquet",
    }
    for name, df in (("hr_calendar", cal), ("roster", ros), ("outages", outg), ("consumers", cons)):
        df.to_parquet(paths[name], index=False)
    return paths


__all__ = ["EnterpriseSim", "consumers_of", "outage_model", "load_owners", "simulate", "CONSUMER_ROLES"]
