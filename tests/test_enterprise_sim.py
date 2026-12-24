"""M4 enterprise_sim (spec 03 §M4, spec 09: same seed -> same output; outage rates match the config)."""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

from cpsedge.contracts import load_common
from cpsedge.enterprise_sim import (
    EnterpriseSim,
    OutageInterval,
    OutageModel,
    RosterCfg,
    consumers_of,
    outage_model,
    simulate,
)
from cpsedge.timecore import to_local

UTC = timezone.utc
SEED = 20261106
OWNERS = {"an": "Asia/Ho_Chi_Minh", "es_rome0001": "Europe/Rome", "es_x": "Asia/Ho_Chi_Minh"}


def sim(seed=SEED, **kw) -> EnterpriseSim:
    return EnterpriseSim(seed, OWNERS, 2026, **kw)


# --------------------------------------------------------------------------
# HR calendar
# --------------------------------------------------------------------------
@pytest.mark.parametrize("owner,d,expected", [
    ("an", date(2026, 11, 7), "off"),            # Saturday (spec example)
    ("an", date(2026, 11, 8), "off"),            # Sunday
    ("an", date(2026, 9, 2), "off"),             # Quoc khanh (spec example)
    ("an", date(2026, 4, 30), "off"),            # Reunification Day, Thursday
    ("an", date(2026, 11, 3), "work"),           # ordinary Tuesday (q_A)
    ("an", date(2026, 6, 2), "work"),
    ("es_rome0001", date(2026, 6, 2), "off"),    # Festa della Repubblica, Tuesday (IT for Rome owners)
    ("es_rome0001", date(2026, 9, 2), "work"),
    ("es_rome0001", date(2026, 12, 25), "off"),
])
def test_hr_calendar(owner, d, expected):
    assert sim().hr_calendar(owner, d) == expected


def test_day_type_uses_local_date():
    s = sim()
    # 2026-11-06T18:30Z is Saturday 01:30 in Ho Chi Minh, still Friday 19:30 in Rome
    t = datetime(2026, 11, 6, 18, 30, tzinfo=UTC)
    assert s.day_type_at("an", t) == "off"
    assert s.day_type_at("es_rome0001", t) == "work"


# --------------------------------------------------------------------------
# Roster
# --------------------------------------------------------------------------
def _weekend_duties(s, owner):
    return [i for i in s.roster(owner) if (i.end - i.start) >= timedelta(hours=47)]


def _evenings(s, owner):
    return [i for i in s.roster(owner) if (i.end - i.start) == timedelta(hours=4)]


@pytest.mark.parametrize("owner", sorted(OWNERS))
def test_roster_one_weekend_in_four(owner):
    s = sim()
    zone = OWNERS[owner]
    sats = [to_local(i.start, zone) for i in _weekend_duties(s, owner)]
    assert all(v.weekday == 6 and v.minute == 0 for v in sats)          # Saturday 00:00 local
    ords = [v.date.toordinal() for v in sats]
    assert all(b - a == 28 for a, b in zip(ords, ords[1:]))             # every fourth weekend
    assert 12 <= len(sats) <= 14


@pytest.mark.parametrize("owner", sorted(OWNERS))
def test_roster_one_weekday_evening_per_week(owner):
    s = sim()
    zone = OWNERS[owner]
    ev = _evenings(s, owner)
    views = [to_local(i.start, zone) for i in ev]
    assert all(1 <= v.weekday <= 5 and v.minute == 18 * 60 for v in views)
    assert all(to_local(i.end, zone).minute == 22 * 60 for i in ev)
    weeks = [v.date.toordinal() - (v.weekday - 1) for v in views]       # Monday of each evening
    assert len(weeks) == len(set(weeks))                                # one per week
    assert len(ev) + len(_weekend_duties(s, owner)) == len(s.roster(owner))


def test_roster_dst_weekend_in_rome():
    """Duty over the fall-back weekend 2026-10-24/25 lasts 49 h; evenings stay 4 h local."""
    s = EnterpriseSim(SEED, {"r": "Europe/Rome"}, 2026, roster_cfg=RosterCfg(weekend_every=1))
    lens = {to_local(i.start, "Europe/Rome").date: i.end - i.start for i in _weekend_duties(s, "r")}
    assert lens[date(2026, 10, 24)] == timedelta(hours=49)
    assert lens[date(2026, 3, 28)] == timedelta(hours=47)
    assert lens[date(2026, 11, 7)] == timedelta(hours=48)


def test_roster_several_evenings_are_distinct_days():
    s = EnterpriseSim(SEED, {"a": "Asia/Ho_Chi_Minh"}, 2026, roster_cfg=RosterCfg(4, 3))
    ev = _evenings(s, "a")
    by_week: dict[int, set] = {}
    for i in ev:
        v = to_local(i.start, "Asia/Ho_Chi_Minh")
        by_week.setdefault(v.date.toordinal() - (v.weekday - 1), set()).add(v.weekday)
    assert all(len(d) == 3 for d in by_week.values())


def test_roster_is_deterministic_and_seeded():
    a, b, c = sim().roster("an"), sim().roster("an"), sim(seed=SEED + 1).roster("an")
    assert a == b and a != c
    s = sim()
    s.roster("es_x")                                                    # call order does not matter
    assert s.roster("an") == a


def test_on_call_half_open():
    s = sim()
    i = _evenings(s, "an")[10]
    assert s.on_call("an", i.start) and s.on_call("an", i.end - timedelta(minutes=1))
    assert not s.on_call("an", i.end) and not s.on_call("an", i.start - timedelta(minutes=1))


# --------------------------------------------------------------------------
# Outages
# --------------------------------------------------------------------------
T0 = datetime(2026, 11, 1, tzinfo=UTC)


def test_mode_none_and_clock_never_fail():
    s = sim()
    assert all(s.provider_status("roster", T0 + timedelta(minutes=k)) == "ok" for k in range(500))
    m = sim(outages=OutageModel.mcar(0.9, SEED))
    assert all(m.provider_status("clock", T0 + timedelta(minutes=k)) == "ok" for k in range(500))


@pytest.mark.parametrize("rate", [0.05, 0.1, 0.2, 0.3])
def test_mcar_rate_matches_config(rate):
    m = OutageModel.mcar(rate, SEED)
    n = 20_000
    fails = sum(m.status("roster", T0 + timedelta(minutes=k), owner="an") == "timeout" for k in range(n))
    sd = math.sqrt(rate * (1 - rate) / n)
    assert abs(fails / n - rate) < 4 * sd


def test_mcar_retry_is_an_independent_draw():
    m = OutageModel.mcar(0.3, SEED)
    ts = [T0 + timedelta(minutes=k) for k in range(5000)]
    first = [m.status("roster", t, owner="an", attempt=0) != "ok" for t in ts]
    second = [m.status("roster", t, owner="an", attempt=1) != "ok" for t in ts]
    both = sum(a and b for a, b in zip(first, second)) / len(ts)
    assert abs(both - 0.09) < 0.02                                      # 0.3 * 0.3
    assert first == [m.status("roster", t, owner="an", attempt=0) != "ok" for t in ts]   # replayable


def test_burst_rate_and_durations():
    start, end = datetime(2026, 1, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    m = OutageModel.burst(SEED, start, end, ("hr_calendar", "roster"), 2.0, (10, 60))
    for p in ("hr_calendar", "roster"):
        ivs = [o for o in m.intervals if o.provider == p]
        assert abs(len(ivs) - 730) < 4 * math.sqrt(730)                 # Poisson, 2 per day
        lens = {int((o.end - o.start).total_seconds() // 60) for o in ivs}
        assert lens == {10, 60}
        o = ivs[5]
        assert m.status(p, o.start) == "unavailable" and m.status(p, o.end - timedelta(seconds=1)) == "unavailable"
        assert m.status(p, o.start, attempt=2) == "unavailable"        # retry inside an outage fails again
    assert m.status("idp", ivs[5].start) == "ok"                        # provider not in the list
    again = OutageModel.burst(SEED, start, end, ("hr_calendar", "roster"), 2.0, (10, 60))
    assert again.rows() == m.rows()


def test_q_c_fixed_outage():
    """Spec example: hr_calendar unavailable in [01:00Z, 06:00Z) on 2026-11-18 (q_C)."""
    m = OutageModel.from_intervals([OutageInterval("hr_calendar", datetime(2026, 11, 18, 1, tzinfo=UTC),
                                                   datetime(2026, 11, 18, 6, tzinfo=UTC))])
    s = sim(outages=m)
    assert s.provider_status("hr_calendar", datetime(2026, 11, 18, 3, tzinfo=UTC)) == "unavailable"
    assert s.provider_status("hr_calendar", datetime(2026, 11, 18, 6, tzinfo=UTC)) == "ok"
    assert s.provider_status("roster", datetime(2026, 11, 18, 3, tzinfo=UTC)) == "ok"


def test_owner_scoped_outage():
    m = OutageModel.from_intervals([OutageInterval("roster", T0, T0 + timedelta(hours=1), owner="an")],
                                   mode="adversarial")
    assert m.status("roster", T0, owner="an") == "unavailable"
    assert m.status("roster", T0, owner="es_x") == "ok"


@pytest.mark.skipif(find_spec("pyarrow") is None, reason="pyarrow not installed")
def test_adversarial_reads_targets(tmp_path):
    import pandas as pd

    p = tmp_path / "outage_targets.parquet"
    pd.DataFrame({"provider": ["roster"], "owner": ["an"],
                  "from_utc": [pd.Timestamp("2026-11-07T12:00:00Z")],
                  "to_utc": [pd.Timestamp("2026-11-07T13:00:00Z")]}).to_parquet(p)
    m = OutageModel.adversarial(p)
    assert m.status("roster", datetime(2026, 11, 7, 12, 30, tzinfo=UTC), owner="an") == "unavailable"
    with pytest.raises(FileNotFoundError):
        OutageModel.adversarial(tmp_path / "missing.parquet")


# --------------------------------------------------------------------------
# Consumers, config, files
# --------------------------------------------------------------------------
def test_consumers_per_owner():
    cs = sim().consumers("an")
    roles = sorted(c.roles[0] for c in cs)
    assert roles == ["customer", "customer", "hr", "supervisor"]
    assert len({c.id for c in cs}) == 4 and all(c.id.startswith("an-") for c in cs)
    assert consumers_of("an") == cs
    with pytest.raises(KeyError):
        sim().consumers("nobody")


def test_from_config_and_outage_model():
    common = load_common("configs/common.yaml")
    s = EnterpriseSim.from_config(common, OWNERS)
    assert s.seed == common.seed and s.roster_cfg == RosterCfg(4, 1) and s.holidays_country == "VN"
    assert outage_model(common, "none").mode == "none"
    assert outage_model(common, "mcar", rate=0.1).rate == 0.1
    assert outage_model(common, "burst").intervals
    with pytest.raises(ValueError):
        outage_model(common, "mcar")
    assert s.with_outages(OutageModel.mcar(0.2, 1)).roster("an") == s.roster("an")


@pytest.mark.skipif(find_spec("pyarrow") is None, reason="pyarrow not installed")
def test_simulate_files_are_reproducible(tmp_path):
    import pandas as pd

    common = load_common("configs/common.yaml")
    s = EnterpriseSim.from_config(common, OWNERS)
    models = [outage_model(common, "burst")]
    a = simulate(s, tmp_path / "a", models)
    b = simulate(EnterpriseSim.from_config(common, OWNERS), tmp_path / "b", [outage_model(common, "burst")])
    for k in a:
        assert a[k].read_bytes() == b[k].read_bytes(), k
    cal = pd.read_parquet(a["hr_calendar"])
    assert len(cal) == 365 * len(OWNERS)
    row = cal[(cal.owner == "an") & (cal.date_local == "2026-09-02")]
    assert row.dayType.tolist() == ["off"]
    ros = pd.read_parquet(a["roster"])
    assert len(ros) == sum(len(s.roster(o)) for o in OWNERS)
    cons = pd.read_parquet(a["consumers"])
    assert len(cons) == 4 * len(OWNERS) and list(cons.columns) == ["consumer", "roles", "owner"]
    out = pd.read_parquet(a["outages"])
    assert set(out["mode"]) == {"burst"} and list(out.columns) == ["provider", "mode", "owner", "from_utc", "to_utc"]
