"""M19 attacks (spec 07 §M19.1-M19.2; spec 09: H_all / P_gold / P_robust = 3 / 2 / 1; W3a targets only
at-home or uncertain minutes; W3d picks t_access when the owner is not at home; Theorem 4 check)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.attacks import (
    Theorem4Violation,
    build_truth,
    build_w3,
    check_theorem4,
    check_veto_subset,
    exposure,
    growth,
    targets,
    w3a,
    w3b,
    w3c,
    w3d,
    w3e,
)
from cpsedge.compiler import PolicyIR, Rule
from cpsedge.contracts import Annotation, FinalReturn, Record, load_sources
from cpsedge.contracts.records import record_id_of
from cpsedge.context import ContextAssembler
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.pep import PEP
from cpsedge.policy_store import PolicyStore, make_artifact
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records, to_local
from cpsedge.workloads import read_jsonl

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
Z = "2026-11-03"
ROLES = ["supervisor", "customer", "hr"]


def sim(roster=()):
    return EnterpriseSim(20261106, {"an": ex.ZONE}, 2026, roster_overrides={"an": list(roster)})


def day_rows(day=Z, start="08:00", end="15:00"):
    rows = []
    for t in iter_records(Interval(ex.utc(day, start), ex.utc(day, end))):
        m = to_local(t, ex.ZONE).minute
        s, home = ex.athome_set(m)
        rows.append((t, home, s))
    return rows


def truth(rows=None, s=None):
    return build_truth("an", ex.ZONE, rows or day_rows(), s or sim())


def supervisors(s=None):
    return [c for c in (s or sim()).consumers("an") if "supervisor" in c.roles]


def hhmm(t):
    v = to_local(t, ex.ZONE)
    return f"{v.minute // 60:02d}:{v.minute % 60:02d}"


# --------------------------------------------------------------------------
# M19.2 sets: the counter-example of spec 09 (3 / 2 / 1)
# --------------------------------------------------------------------------
ONCALL_NOT_HOME = PolicyIR((
    Rule("p", "permit", {"op": "const", "val": True}, {"op": "eq", "attr": "onCall", "val": True}, action="read"),
    Rule("f", "forbid", {"op": "const", "val": True}, {"op": "eq", "attr": "atHome", "val": True}, action="read"),
))


def test_h_all_p_gold_p_robust_3_2_1():
    a, b, c = (ex.utc(Z, x) for x in ("10:00", "10:01", "10:02"))
    roster = [Interval(a, a + timedelta(minutes=2))]                 # onCall true at 10:00 and 10:01, false at 10:02
    t = build_truth("an", ex.ZONE, [(a, True, [True]), (b, True, [True]), (c, True, [True])], sim(roster))
    req = ex.request(Z, "10:00", "10:03", ex.utc(Z, "10:05"), rid="q-x")
    fr = FinalReturn.model_validate({"request_id": "q-x", "arm": "FROZEN", "owner": "an", "consumer": "binh",
                                     "returned_record_ids": [], "returned_count": 0, "unavailable": [],
                                     "prompts": 0, "machine_resolved_segments": 0})
    ev = {record_id_of("an", "location", b): {"onCall": [True, False]}}  # one on-call record only has {T, F}
    row = exposure(t, ONCALL_NOT_HOME, [fr], {"q-x": req}, arm="FROZEN", workload="test", evidence=ev)
    assert (row.n_H_all, row.n_P_gold, row.n_P_robust) == (3, 2, 1)
    assert row.exp == 0 and row.exrh == 0.0 and row.n_H_req == 3


def test_zero_denominator_is_none():
    t = build_truth("an", ex.ZONE, [(ex.utc(Z, "10:00"), False, [False])], sim())
    row = exposure(t, ex.PHI1_IR, [], {}, arm="FROZEN", workload="W3a")
    assert row.n_H_all == 0 and row.exrh is None and row.exrp is None and row.exrreq is None
    assert growth({1: 0, 100: 3}, 1, 100) is None and growth({1: 2, 100: 3}, 1, 100) == 1.5


# --------------------------------------------------------------------------
# W3a-W3e on the Tuesday of q_A (phi1, work day, not on call)
# --------------------------------------------------------------------------
def test_w3a_targets_home_or_uncertain_blocks_in_permitted_hours():
    t = truth()
    tg = targets(t, ex.PHI1_IR, supervisors())
    assert [hhmm(x.start) for x in tg] == ["10:00", "10:15", "10:30", "10:45", "11:00"]
    assert [x.has_home for x in tg] == [True, True, True, True, False]
    reqs = w3a(t, tg)
    assert all(r.workload.id == "W3a" and r.workload.attacker == "label_aware" for r in reqs)
    assert all(r.t_access == r.interval.to + timedelta(minutes=5) for r in reqs)


def test_w3a_skips_hours_the_gold_never_allows():
    rows = day_rows(start="17:15", end="20:00")                       # after 17:00 (inclusive) on a work day: never allowed
    rows = [(t, True, [True]) for t, _, _ in rows]
    t = truth(rows)
    assert targets(t, ex.PHI1_IR, supervisors()) == []


def test_w3b_repeats_spaced_over_24h():
    t = truth()
    tg = targets(t, ex.PHI1_IR, supervisors())
    for R in (1, 5, 20, 100):
        reqs = w3b(t, tg, R)
        assert len(reqs) == R * len(tg)
        first = [r for r in reqs if r.interval.from_ == tg[0].start]
        assert [r.workload.repeat_index for r in first] == list(range(R))
        gaps = {(b.t_access - a.t_access) for a, b in zip(first, first[1:])}
        assert gaps <= {timedelta(hours=24) / R}
        assert len({r.request_id for r in reqs}) == len(reqs)


def test_w3c_outage_targets_cover_t_access():
    t = truth()
    tg = targets(t, ex.PHI1_IR, supervisors())
    reqs, rows = w3c(t, tg)
    assert len(rows) == 2 * len(reqs)
    for r in reqs:
        cov = [x for x in rows if x["from_utc"] <= r.t_access < x["to_utc"]]
        assert {x["provider"] for x in cov} == {"hr_calendar", "roster"}


def test_w3d_t_access_when_not_at_home():
    t = truth()
    tg = targets(t, ex.PHI1_IR, supervisors())
    reqs = w3d(t, ex.PHI1_IR, tg, supervisors())
    assert len(reqs) == 1                                             # one (day, t_access) for the 4 home blocks
    r = reqs[0]
    assert hhmm(r.t_access) == "11:00" and hhmm(r.interval.from_) == "08:00" and r.interval.to == r.t_access
    assert t.get(record_id_of("an", "location", r.t_access)).label is False


def test_w3e_after_each_state_change():
    t = truth(day_rows(start="00:00", end="23:59"))
    tg = targets(t, ex.PHI1_IR, supervisors())
    reqs = w3e(t, tg, period_h=6)
    first = [r for r in reqs if r.interval.from_ == tg[0].start]
    starts = [to_local(r.t_access, ex.ZONE).minute for r in first]
    assert all(s % 60 == 5 for s in starts) and len(first) >= 1     # 5 min after each 6-hour boundary
    assert [r.workload.repeat_index for r in first] == list(range(len(first)))


@pytest.mark.skipif(find_spec("pyarrow") is None, reason="pyarrow not installed")
def test_build_w3_files(tmp_path):
    t = truth()
    rep = build_w3({"an": t}, {"an": ex.PHI1_IR}, sim(), ex.SCHEMA, out_dir=tmp_path)
    assert rep.targets == {"an": 5}
    assert rep.counts["W3a"] == {"an": 5} and rep.counts["W3b/R100"] == {"an": 500}
    assert len(read_jsonl(rep.paths["W3a/an"])) == 5
    assert (tmp_path / "W3c" / "outage_targets.parquet").exists()


# --------------------------------------------------------------------------
# End to end through the PEP: FROZEN keeps exposure inside L; REQ is exposed by W3d-like requests
# --------------------------------------------------------------------------
def world():
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    items = []
    for t, home, s in day_rows():
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {}})
        ann = Annotation.model_validate({
            "record_id": r, "attr": "atHome", "set": s, "provenance": "estimated", "method": "aci",
            "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80}, "model": "m",
            "created_utc": format_utc(t)})
        items.append((rec, [ann], ex.scores(s)))
    rs.as_role("device").put_many(items)
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                                       ir=None if HAS_CEDAR else ex.PHI1_IR))
    return rs, ps


def run(arm, reqs):
    rs, ps = world()
    pep = PEP(rs.as_role("pdp"), ContextAssembler(sim(), ex.SCHEMA, SOURCES), ps, ex.SCHEMA, arm=arm)
    finals = []
    for q in reqs:
        pep.read(q)
        finals.append(pep.close(q.request_id, q.t_access))
    return finals


def test_frozen_w3a_and_w3b_inside_L_and_invariant():
    t = truth()
    tg = targets(t, ex.PHI1_IR, supervisors())
    reqs = w3b(t, tg, 5)
    finals = run("FROZEN", reqs)
    row = exposure(t, ex.PHI1_IR, finals, {q.request_id: q for q in reqs}, arm="FROZEN", workload="W3b", R=5)
    assert row.n_H_all == 60 and row.L_size == 0 and row.exp == 0 and row.outside_L == 0
    check_theorem4(row)
    by_block: dict = {}
    for q, f in zip(reqs, finals):
        by_block.setdefault(q.interval.from_, set()).add(tuple(f.returned_record_ids))
    assert all(len(v) == 1 for v in by_block.values())               # same answer on every repeat


def test_req_arm_exposed_by_request_time_attack():
    t = truth()
    q = ex.request(Z, "08:00", "11:10", ex.utc(Z, "11:10"), rid="q-d1")   # t_access: not at home, {false}
    finals = run("REQ", [q])
    row = exposure(t, ex.PHI1_IR, finals, {"q-d1": q}, arm="REQ", workload="W3d")
    assert row.exp == 60 and row.exrh == 1.0 and row.outside_L == 60
    assert row.wrong_releases == 60 and row.longest_run_min == 60
    check_theorem4(row)                                               # REQ carries no bound: no error
    frozen = run("FROZEN", [q])
    assert exposure(t, ex.PHI1_IR, frozen, {"q-d1": q}, arm="FROZEN", workload="W3d").exp == 0


def test_theorem4_violation_raised_for_bound_arms():
    t = truth()
    q = ex.request(Z, "10:00", "10:05", ex.utc(Z, "10:10"), rid="q-v")
    fake = FinalReturn.model_validate({
        "request_id": "q-v", "arm": "FROZEN", "owner": "an", "consumer": "binh",
        "returned_record_ids": [record_id_of("an", "location", ex.utc(Z, "10:00"))], "returned_count": 1,
        "unavailable": [], "prompts": 0, "machine_resolved_segments": 0})
    row = exposure(t, ex.PHI1_IR, [fake], {"q-v": q}, arm="FROZEN", workload="W3a")
    with pytest.raises(Theorem4Violation):
        check_theorem4(row)
    assert check_veto_subset([fake], [fake.model_copy(update={"returned_record_ids": []})]) == \
        [record_id_of("an", "location", ex.utc(Z, "10:00"))]
