"""M8 context (spec 05 §M8): evidence of q_A-q_D from M7 + M4, then decide (spec 09 §9.1).

Owner `an` (Asia/Ho_Chi_Minh), policy phi1 in M12, records and frozen atHome sets in M7,
HR calendar / roster / outages from M4. Roster of `an` is fixed for the example:
on call Saturday 2026-11-07 18:00-22:00 and Wednesday 2026-11-18 08:00-12:00 (local).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.context import ContextAssembler, expire
from cpsedge.contracts import Annotation, EvidenceItem, Record, load_sources
from cpsedge.contracts.records import record_id_of
from cpsedge.enterprise_sim import EnterpriseSim, OutageInterval, OutageModel
from cpsedge.pdp import ARMS, decide
from cpsedge.pdp.gather import gather
from cpsedge.policy_store import PolicyStore, make_artifact
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
ZONE = ex.ZONE

ROSTER = [Interval(ex.utc("2026-11-07", "18:00"), ex.utc("2026-11-07", "22:00")),
          Interval(ex.utc("2026-11-18", "08:00"), ex.utc("2026-11-18", "12:00"))]


def enterprise(outages=None, roster=ROSTER) -> EnterpriseSim:
    return EnterpriseSim(20261106, {"an": ZONE}, 2026, outages=outages or OutageModel.none(),
                         roster_overrides={"an": roster})


def annotation(rid, t, s):
    return Annotation.model_validate({
        "record_id": rid, "attr": "atHome", "set": s, "provenance": "estimated", "method": "mondrian",
        "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
        "model": "predsvc-test/an", "created_utc": format_utc(t)})


def fill(store: RecordStore, day: str, start: str, end: str, athome=None):
    items = []
    for t in iter_records(Interval(ex.utc(day, start), ex.utc(day, end))):
        local_min = (t.hour * 60 + t.minute + 7 * 60) % 1440
        s = ex.athome_set(local_min)[0] if athome is None else list(athome)
        rid = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": rid, "owner": "an", "stream": "location",
                                     "t_utc": format_utc(t), "payload": {"lat": 0.0, "lon": 0.0}})
        items.append((rec, [annotation(rid, t, s)], ex.scores(s)))
    store.as_role("device").put_many(items)


@pytest.fixture(scope="module")
def world():
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    fill(rs, "2026-11-03", "08:00", "15:00")                      # Tuesday of q_A / q_D
    fill(rs, "2026-11-07", "19:00", "20:00", athome=[False])      # Saturday of q_B
    fill(rs, "2026-11-18", "10:00", "11:00", athome=[False])      # Wednesday of q_C
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                                       ir=None if HAS_CEDAR else ex.PHI1_IR))
    return rs, ps


def run(world, q, arm="FROZEN", outages=None, roster=ROSTER, **req_kw):
    rs, ps = world
    asm = ContextAssembler(enterprise(outages, roster), ex.SCHEMA, SOURCES)
    req = ex.request(q["day"], q["start"], q["end"], q["t_access"], **req_kw)
    g = gather(req, rs.as_role("pdp"), asm, ps, arm)
    out = decide(req, g.records, g.pctx, ARMS[arm], g.context(ex.SCHEMA))
    return out, g, asm


def counts(out):
    return out.result.counts.model_dump()


ROSTER_DOWN = OutageModel.from_intervals([OutageInterval(
    "roster", ex.utc("2026-11-07", "20:00"), ex.utc("2026-11-07", "20:30"), status="timeout")])
HR_DOWN = OutageModel.from_intervals([OutageInterval(
    "hr_calendar", datetime(2026, 11, 18, 1, tzinfo=UTC), datetime(2026, 11, 18, 6, tzinfo=UTC))])


# --------------------------------------------------------------------------
# q_A, q_D
# --------------------------------------------------------------------------
def test_q_a_evidence_and_decision(world):
    out, g, asm = run(world, ex.Q_A)
    assert counts(out) == {"release": 290, "redact": 45, "withhold": 25}
    assert [(s.outcome) for s in out.result.segments] == ["release", "redact", "withhold", "release"]
    assert out.result.stats.distinct_keys == 3
    acc = g.access
    assert acc["role"].set_ == ["supervisor"] and acc["role"].provenance == "attested" and acc["role"].source == "idp"
    assert acc["accessMinute"].set_ == [15 * 60 + 5] and acc["accessMinute"].source == "clock"
    a = {r.t_utc: r.items for r in g.assembled}[ex.utc("2026-11-03", "10:50")]
    assert a["dayType"].set_ == ["work"] and a["dayType"].provenance == "attested"
    assert a["onCall"].set_ == [False] and a["minute"].set_ == [650]
    assert sorted(a["atHome"].set_) == [False, True] and a["atHome"].provenance == "estimated"
    assert asm.stats.queries == {"hr_calendar": 1, "roster": 1, "idp": 1, "clock": 1}   # cached per day / segment


def test_q_d_customer_everything_redacted(world):
    out, _, _ = run(world, ex.Q_A, consumer="cuong", role="customer")
    assert counts(out) == {"release": 0, "redact": 360, "withhold": 0}


# --------------------------------------------------------------------------
# q_B: roster down
# --------------------------------------------------------------------------
Q_B = ex.Q_B          # Saturday 19:00-20:00, accessed 20:05 local


def test_q_b_roster_down_matches_spec_example(world):
    out, g, asm = run(world, Q_B, outages=ROSTER_DOWN)
    assert counts(out) == {"release": 0, "redact": 0, "withhold": 60}
    a = {r.t_utc: r.items for r in g.assembled}[ex.utc("2026-11-07", "19:30")]
    got = {k: (sorted(v.set_, key=str), v.provenance) for k, v in a.items()}
    assert got == {"dayType": (["off"], "attested"), "minute": ([1170], "attested"),
                   "onCall": ([False, True], "none"), "atHome": ([False], "estimated")}
    assert a["onCall"].status == "timeout" and a["onCall"].source == "roster" and a["onCall"].ttl_s == 300
    assert format_utc(a["onCall"].fetched_utc) == format_utc(Q_B["t_access"])
    assert g.access["role"].set_ == ["supervisor"]
    assert asm.stats.queries["roster"] == 3 and asm.stats.failed == {"roster": 1}   # 1 + 2 retries


def test_q_b_after_roster_back(world):
    later = dict(Q_B, t_access=ex.utc("2026-11-07", "20:40"))
    out, _, _ = run(world, later, outages=ROSTER_DOWN)
    assert counts(out)["release"] == 60
    out2, _, _ = run(world, later, outages=ROSTER_DOWN, roster=ROSTER[1:])   # not on call -> redact
    assert counts(out2)["redact"] == 60


def test_q_b_testimony_on_oncall_through_m7(world):
    """Owner says "on call" (testimony, accepted for onCall): kept by M7, used while the roster is down."""
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    fill(rs, "2026-11-07", "19:00", "20:00", athome=[False])
    ids = [record_id_of("an", "location", t) for t in iter_records(
        Interval(ex.utc("2026-11-07", "19:00"), ex.utc("2026-11-07", "20:00")))]
    rs.as_role("acquisition").refine(ids, "onCall", [True], "testimony", "owner")
    out, g, _ = run((rs, world[1]), Q_B, outages=ROSTER_DOWN)
    assert counts(out)["release"] == 60
    it = g.assembled[0].items["onCall"]
    assert it.set_ == [True] and it.provenance == "testimony"
    # roster back and it says "not on call": attested False vs testimony True -> conflicted -> redact
    later = dict(Q_B, t_access=ex.utc("2026-11-07", "20:40"))
    out2, g2, _ = run((rs, world[1]), later, outages=ROSTER_DOWN, roster=ROSTER[1:])
    assert counts(out2)["redact"] == 60 and all(r.conflicted for r in g2.records)


# --------------------------------------------------------------------------
# q_C: HR calendar down
# --------------------------------------------------------------------------
def test_q_c_hr_down_exact_releases_kleene_withholds(world):
    out, g, _ = run(world, ex.Q_C, outages=HR_DOWN)
    assert counts(out) == {"release": 60, "redact": 0, "withhold": 0}
    it = g.assembled[0].items["dayType"]
    assert sorted(it.set_) == ["off", "work"] and it.provenance == "none" and it.status == "unavailable"
    assert g.assembled[0].items["onCall"].set_ == [True]
    out_k, _, _ = run(world, ex.Q_C, arm="KLEENE", outages=HR_DOWN)
    assert counts(out_k) == {"release": 0, "redact": 0, "withhold": 60}


# --------------------------------------------------------------------------
# Conflicts, acceptance, TTL, outages modes
# --------------------------------------------------------------------------
def test_conflict_on_athome_redacts_and_q_a_unchanged():
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    fill(rs, "2026-11-03", "08:00", "15:00")
    _, ps = world_policy()
    rid = record_id_of("an", "location", ex.utc("2026-11-03", "10:20"))
    res = rs.as_role("acquisition").refine([rid], "atHome", [False], "testimony", "owner")
    assert res.outcomes[0].status == "CONFLICT"
    out, g, _ = run((rs, ps), ex.Q_A)
    assert counts(out) == {"release": 290, "redact": 45, "withhold": 25}
    assert [r.record_id for r in g.records if r.conflicted] == [rid]


def world_policy():
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                                       ir=None if HAS_CEDAR else ex.PHI1_IR))
    return None, ps


def test_unaccepted_provenance_becomes_full_domain():
    asm = ContextAssembler(enterprise(), ex.SCHEMA, SOURCES)
    t = ex.utc("2026-11-03", "10:00")
    rec = Record.model_validate({"record_id": record_id_of("an", "location", t), "owner": "an",
                                 "stream": "location", "t_utc": format_utc(t), "payload": {}})
    req = ex.request("2026-11-03", "10:00", "10:01", ex.utc("2026-11-03", "10:05"))
    bad = EvidenceItem.model_validate({"set": [False], "provenance": "attested"})   # atHome accepts estimated/testimony
    [items] = asm.assemble(req, [(rec, {"atHome": bad})])
    assert sorted(items["atHome"].set_) == [False, True] and items["atHome"].provenance == "none"
    [items2] = asm.assemble(req, [(rec, {})])                                    # no annotation at all
    assert items2["atHome"].provenance == "none"


def test_ttl_expiry_s6():
    it = EvidenceItem.model_validate({"attr": "onCall", "scope": "record", "set": [True], "provenance": "attested",
                                      "source": "roster", "status": "ok", "fetched_utc": "2026-11-07T13:00:00Z",
                                      "ttl_s": 300})
    t0 = datetime(2026, 11, 7, 13, 0, tzinfo=UTC)
    assert expire(it, t0 + timedelta(seconds=300), ex.SCHEMA) is it
    old = expire(it, t0 + timedelta(seconds=301), ex.SCHEMA)
    assert old.provenance == "none" and sorted(old.set_) == [False, True]


def test_mcar_retries_and_query_keys():
    """Two local days -> two hr_calendar queries; each failing with r^(1+retries)."""
    asm = ContextAssembler(enterprise(OutageModel.mcar(0.5, 7)), ex.SCHEMA, SOURCES)
    fails = 0
    n = 400
    for k in range(n):
        req = ex.request("2026-11-03", "23:30", "23:59", ex.utc("2026-11-04", "09:00") + timedelta(minutes=k),
                         rid=f"q-{k}")
        t = ex.utc("2026-11-03", "23:50")
        rec = Record.model_validate({"record_id": record_id_of("an", "location", t), "owner": "an",
                                     "stream": "location", "t_utc": format_utc(t), "payload": {}})
        [items] = asm.assemble(req, [(rec, {})])
        fails += items["dayType"].provenance == "none"
    assert abs(fails / n - 0.5 ** 3) < 0.06                                      # hr_calendar: retries 2
    assert asm.stats.failed["hr_calendar"] == fails


def test_refresh_arms_not_available_yet(world):
    asm = ContextAssembler(enterprise(), ex.SCHEMA, SOURCES)
    req = ex.request("2026-11-03", "10:00", "10:01", ex.utc("2026-11-03", "10:05"))
    with pytest.raises(NotImplementedError):
        asm.assemble(req, [], arm="REFRESH-ROLL")


def test_replay_is_identical(world):
    a, _, _ = run(world, Q_B, outages=ROSTER_DOWN)
    b, _, _ = run(world, Q_B, outages=ROSTER_DOWN)
    assert a.result.model_dump(exclude={"stats"}) == b.result.model_dump(exclude={"stats"})
