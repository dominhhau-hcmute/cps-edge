"""M5 workloads (spec 03 §M5; spec 09: requests inside the trace, lengths as configured, rerun identical)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.compiler import PolicyIR, Rule
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.timecore import iter_records, to_local, Interval
from cpsedge.workloads import (
    assign,
    build,
    eligible,
    load_templates,
    owner_setup,
    permitted_roles,
    publish_gold,
    read_assignment,
    read_jsonl,
    w1,
    w2,
    w4,
    window_from_times,
)

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
needs_cedar = pytest.mark.skipif(not HAS_CEDAR, reason="cedarpy not installed")
SEED = 20261106
TEMPLATES = "bench/templates"
ROLES = ["supervisor", "customer", "hr"]


def win(owner="es_0e6184e1", zone=ex.ZONE, start="2026-11-03T01:00:00", end="2026-11-10T08:00:00"):
    a = datetime.fromisoformat(start).replace(tzinfo=UTC)
    b = datetime.fromisoformat(end).replace(tzinfo=UTC)
    return window_from_times(owner, zone, list(iter_records(Interval(a, b))))


def sim(owners):
    return EnterpriseSim(SEED, owners, 2026)


def setup_for(w, ir=ex.PHI1_IR):
    return owner_setup(w, sim({w.owner: w.zone}), ir, ex.SCHEMA)


# --------------------------------------------------------------------------
# Templates and assignment
# --------------------------------------------------------------------------
def test_provisional_templates_load():
    ts = load_templates(TEMPLATES)
    assert [t.id for t in ts] == ["G-01", "G-02", "G-03", "G-04", "G-05", "G-06"]
    assert all(t.provisional and t.split == "test" and "atHome" in t.attributes_needed for t in ts)
    assert len(eligible(ts, "extrasensory", "atHome")) == 6
    assert eligible(ts, "studentlife", "atHome") == []


@needs_cedar
def test_templates_compile_and_roles():
    ts = {t.id: t for t in load_templates(TEMPLATES)}
    irs = {k: t.compile(ex.SCHEMA) for k, t in ts.items()}
    assert permitted_roles(irs["G-01"], ROLES) == ["supervisor"]
    assert permitted_roles(irs["G-04"], ROLES) == ["supervisor", "customer"]
    assert permitted_roles(irs["G-05"], ROLES) == ["supervisor", "customer"]
    assert all(any(r.effect == "forbid" for r in ir.rules) for ir in irs.values())   # never at home
    assert irs["G-01"].canonical() == ex.PHI1_IR.canonical()                          # G-01 is phi1


def test_permitted_roles_hand_ir():
    assert permitted_roles(ex.PHI1_IR, ROLES) == ["supervisor"]
    anyone = PolicyIR((Rule("p", "permit", {"op": "const", "val": True}, {"op": "const", "val": True},
                            action="read"),))
    assert permitted_roles(anyone, ROLES) == ROLES


def test_assignment_rotation_is_seeded_and_balanced():
    ts = load_templates(TEMPLATES)
    owners = [f"es_{i:08x}" for i in range(35)]
    a = assign(owners, ts, SEED)
    assert a == assign(list(reversed(owners)), ts, SEED)                              # order-free
    c = Counter(r.template_id for r in a)
    assert max(c.values()) - min(c.values()) <= 1 and len(c) == 6
    assert [r.template_id for r in assign(owners, ts, SEED + 1)] != [r.template_id for r in a]
    assert all(r.gold_policy_id == f"{r.owner}/v1" for r in a)


# --------------------------------------------------------------------------
# W1
# --------------------------------------------------------------------------
def test_w1_count_window_lengths_consumers():
    w = win()
    reqs = w1(setup_for(w), SEED)
    assert len(reqs) == 200 * w.n_days == 200 * 8
    assert all(w.start <= r.interval.from_ < r.interval.to <= w.end for r in reqs)
    lens = Counter(int((r.interval.to - r.interval.from_).total_seconds() // 60) for r in reqs)
    assert set(lens) == {15, 60, 360}
    assert all(abs(n / len(reqs) - 1 / 3) < 0.05 for n in lens.values())
    assert {r.consumer.roles[0] for r in reqs} == {"supervisor"}                      # phi1 admits supervisors only
    assert all(r.t_access == r.interval.to + timedelta(minutes=5) for r in reqs)
    assert all(r.workload.id == "W1" and r.workload.repeat_index == 0 for r in reqs)
    ids = [r.request_id for r in reqs]
    assert len(set(ids)) == len(ids) and all(re.fullmatch(r"q-[0-9A-Za-z]+", i) for i in ids)
    assert [r.model_dump() for r in w1(setup_for(w), SEED)] == [r.model_dump() for r in reqs]


def test_w1_customers_when_policy_admits_them():
    w = win()
    cust = PolicyIR(ex.PHI1_IR.rules + (Rule("c", "permit", {"op": "in_role", "role": "customer"},
                                             {"op": "const", "val": True}, action="read"),))
    roles = Counter(r.consumer.roles[0] for r in w1(setup_for(w, cust), SEED))
    assert set(roles) == {"supervisor", "customer"} and roles["customer"] > roles["supervisor"]   # 2 customers


# --------------------------------------------------------------------------
# W2
# --------------------------------------------------------------------------
def test_w2_dashboard_on_working_days():
    w = win(start="2026-11-02T17:00:00", end="2026-11-09T17:00:00")    # 00:00 Tue .. 00:00 Tue local
    s = setup_for(w)
    reqs = w2(s, SEED)
    days = Counter(to_local(r.interval.from_, w.zone).date for r in reqs)
    assert set(days) == set(s.work_days) and all(d.weekday() < 5 for d in days)
    assert all(n == 108 + 2 for n in days.values())                     # 08:05..17:00 every 5 min + 2 full-day reads
    short = [r for r in reqs if r.interval.to - r.interval.from_ == timedelta(minutes=5)]
    assert all(r.t_access == r.interval.to for r in short)
    full = [r for r in reqs if r.interval.to - r.interval.from_ > timedelta(minutes=5)]
    assert {to_local(r.interval.from_, w.zone).minute for r in full} == {480}
    assert {r.consumer.roles[0] for r in reqs} == {"supervisor"}
    assert all(w.start <= r.interval.from_ and r.interval.to <= w.end for r in reqs)


# --------------------------------------------------------------------------
# W4
# --------------------------------------------------------------------------
def _crosses(r, zone, minute):
    a, b = r.interval.from_, r.interval.to
    for d in {to_local(a, zone).date, to_local(b, zone).date}:
        from cpsedge.enterprise_sim.schedule import local_instant
        p = local_instant(d, minute, zone)
        if a < p < b:
            return True
    return False


def test_w4_boundaries():
    w = win()
    reqs = w4(setup_for(w), SEED)
    assert len(reqs) == 50
    assert all(w.start <= r.interval.from_ < r.interval.to <= w.end for r in reqs)
    kinds = [i % 3 for i in range(50)]                                  # 08:00, 17:00, midnight (no DST, no change)
    for r, k in zip(reqs, kinds):
        assert _crosses(r, w.zone, (480, 1020, 0)[k])


def test_w4_dst_for_rome_owner_and_policy_change():
    w = win(owner="es_rome0001", zone="Europe/Rome", start="2026-10-20T00:00:00", end="2026-10-30T00:00:00")
    s = setup_for(w)
    change = datetime(2026, 10, 27, 9, 30, tzinfo=UTC)
    s2 = type(s)(s.window, s.consumers, s.supervisor, s.work_days, (change,))
    reqs = w4(s2, SEED)
    dst = datetime(2026, 10, 25, 1, tzinfo=UTC)
    assert sum(r.interval.from_ < dst < r.interval.to for r in reqs) == 10    # 5 kinds -> every 5th
    assert sum(r.interval.from_ < change < r.interval.to for r in reqs) >= 10


# --------------------------------------------------------------------------
# build(): files and rerun
# --------------------------------------------------------------------------
def test_build_files_rerun_identical(tmp_path):
    ts = load_templates(TEMPLATES)
    owners = {"es_0e6184e1": win(), "es_136562b6": win(owner="es_136562b6")}
    s = sim({o: w.zone for o, w in owners.items()})
    compiled = {t.id: ex.PHI1_IR for t in ts}                                  # no cedarpy needed
    kw = dict(seed=SEED, compiled=compiled, gen_kw={"W1": {"per_day": 20}})
    a = build(owners, s, ts, ex.SCHEMA, out_dir=tmp_path / "a", **kw)
    b = build(owners, s, ts, ex.SCHEMA, out_dir=tmp_path / "b", **kw)
    for k, p in a.paths.items():
        assert p.read_bytes() == b.paths[k].read_bytes(), k
    assert a.counts["W1"] == {"es_0e6184e1": 160, "es_136562b6": 160}
    rows = read_assignment(tmp_path / "a" / "assignment.csv")
    assert [r.owner for r in rows] == sorted(owners)
    back = read_jsonl(a.paths["W1/es_0e6184e1"])
    assert len(back) == 160 and back[0].workload.id == "W1"


@needs_cedar
def test_publish_gold():
    from cpsedge.policy_store import PolicyStore

    ts = load_templates(TEMPLATES)
    rows = assign(["es_a", "es_b"], ts, SEED)
    ps = PolicyStore(":memory:", ex.SCHEMA)
    labels = publish_gold(ps, rows, ts, ex.SCHEMA, datetime(2026, 1, 1, tzinfo=UTC))
    assert set(labels) == {"es_a", "es_b"} and all(v.startswith(f"{o}/v1#") for o, v in labels.items())
    assert publish_gold(ps, rows, ts, ex.SCHEMA, datetime(2026, 1, 1, tzinfo=UTC)) == labels   # idempotent
