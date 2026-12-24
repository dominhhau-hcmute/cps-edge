"""M15 pep (spec 06 §M15; spec 09: S7, S9, S10, S11/test_snapshot_invalidation, gap shaping).

World: owner `an`, phi1 in M12, Tuesday 2026-11-03 08:00-15:00 in M7 with the frozen atHome
sets of spec 09 §9.1, HR calendar / roster from M4 (Tuesday: work, not on call).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.compiler import PolicyIR, Rule
from cpsedge.context import ContextAssembler
from cpsedge.contracts import Annotation, Record, load_sources
from cpsedge.contracts.records import record_id_of
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.pdp import ARMS
from cpsedge.pep import PEP, GapShaping, JsonlSink, next_access_boundary, run_request
from cpsedge.policy_store import PolicyStore, make_artifact, new_device_key, sign_grant
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
Z = "2026-11-03"


def rid(day, hhmm):
    return record_id_of("an", "location", ex.utc(day, hhmm))


def fill(store: RecordStore, day: str, start: str, end: str, athome=None):
    items = []
    for t in iter_records(Interval(ex.utc(day, start), ex.utc(day, end))):
        local_min = (t.hour * 60 + t.minute + 7 * 60) % 1440
        s = ex.athome_set(local_min)[0] if athome is None else list(athome)
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {"lat": 10.78, "lon": 106.70}})
        ann = Annotation.model_validate({
            "record_id": r, "attr": "atHome", "set": s, "provenance": "estimated", "method": "mondrian",
            "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
            "model": "predsvc-test/an", "created_utc": format_utc(t)})
        items.append((rec, [ann], ex.scores(s)))
    store.as_role("device").put_many(items)


def v1():
    return make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                         ir=None if HAS_CEDAR else ex.PHI1_IR)


def make(arm="FROZEN", gap=GapShaping(), sink=None, store=None, policies=None, **kw):
    rs = store or RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    if store is None:
        fill(rs, Z, "08:00", "15:00")
    ps = policies or PolicyStore(":memory:", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    if policies is None:
        ps.add_version("an", v1())
    ent = EnterpriseSim(20261106, {"an": ex.ZONE}, 2026, roster_overrides={"an": []})
    asm = ContextAssembler(ent, ex.SCHEMA, SOURCES)
    return PEP(rs.as_role("pdp"), asm, ps, ex.SCHEMA, arm=arm, gap=gap, sink=sink, **kw), rs, ps


def q(start="09:00", end="15:00", t="15:05", rid_="q-7f1c", day=Z, **kw):
    t_access = ex.utc(day, t) if isinstance(t, str) else t
    return ex.request(day, start, end, t_access, rid=rid_, **kw)


def spans(resp):
    return [[format_utc(a), format_utc(b)] for a, b in resp.unavailable]


# --------------------------------------------------------------------------
# q_A through the PEP (spec 01 §1.3 steps 6 and 12)
# --------------------------------------------------------------------------
def test_q_a_first_response_and_after_testimony():
    pep, rs, _ = make()
    r1 = pep.read(q())
    assert len(r1.records) == 290 and r1.pending is True
    assert spans(r1) == [["2026-11-03T03:00:00Z", "2026-11-03T04:10:00Z"]]
    assert all(r.payload == {"lat": 10.78, "lon": 106.70} for r in r1.records)
    # testimony "at home until 11:00": 10:45-10:59 -> {true}, 11:00-11:09 -> {false}
    acq = rs.as_role("acquisition")
    acq.refine([rid(Z, f"10:{m:02d}") for m in range(45, 60)], "atHome", [True], "testimony", "owner")
    acq.refine([rid(Z, f"11:{m:02d}") for m in range(0, 10)], "atHome", [False], "testimony", "owner")
    r2 = pep.resolve("q-7f1c", ex.utc(Z, "15:21"), prompts=1)
    assert len(r2.records) == 300 and r2.pending is False
    assert spans(r2) == [["2026-11-03T03:00:00Z", "2026-11-03T04:00:00Z"]]
    fr = pep.close("q-7f1c", ex.utc(Z, "15:21"))
    assert fr.returned_count == 300 and fr.prompts == 1 and fr.resolution_s == 960
    assert [[format_utc(a), format_utc(b)] for a, b in fr.unavailable] == [["2026-11-03T03:00:00Z",
                                                                           "2026-11-03T04:00:00Z"]]
    truth = {rid(Z, f"{h:02d}:{m:02d}"): ex.athome_set(h * 60 + m)[1] for h in range(9, 15) for m in range(60)}
    assert sum(truth[r] for r in fr.returned_record_ids) == 0           # 0 home records released
    assert [e["event"] for e in pep.sink.transcript] == ["read", "poll", "close"]
    assert [e["added"] for e in pep.sink.transcript] == [290, 10, 0]


def test_response_has_no_reason_codes():
    pep, _, _ = make()
    d = pep.read(q()).model_dump(mode="json", by_alias=True)
    assert set(d) == {"request_id", "records", "unavailable", "pending"}
    text = json.dumps(d)
    for word in ("redact", "withhold", "release", "reason", "via", "conflict", "suppress", "deciding"):
        assert word not in text


def test_s7_returned_equals_released_set_of_c5():
    pep, _, _ = make()
    pep.read(q())
    fr = pep.close("q-7f1c", ex.utc(Z, "15:06"))
    st = pep.requests["q-7f1c"]
    assert set(fr.returned_record_ids) == st.released and fr.returned_count == 290
    c5 = pep.sink.release[0]
    assert c5["counts"] == {"release": 290, "redact": 45, "withhold": 25}
    assert len(st.expired) == 25 and not st.pending


# --------------------------------------------------------------------------
# S9 / S10: final responses look the same for every kind of gap
# --------------------------------------------------------------------------
def test_s9_final_responses_identical_and_s10_suppressed():
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    d = "2026-11-04"
    fill(rs, d, "09:00", "10:00", athome=[True])            # redacted
    fill(rs, d, "10:00", "11:00", athome=[True, False])     # withheld, then expired
    dev = rs.as_role("device")
    for t in iter_records(Interval(ex.utc(d, "11:00"), ex.utc(d, "12:00"))):
        dev.put_suppressed(record_id_of("an", "location", t), "an", "location", t)   # suppressed at the source
    # 12:00-13:00: never recorded
    pep, _, _ = make(store=rs)
    finals = []
    for i, (a, b) in enumerate([("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00"), ("12:00", "13:00")]):
        pep.read(q(a, b, t="13:05", rid_=f"q-{i}", day=d))
        pep.close(f"q-{i}", ex.utc(d, "13:30"))
        r = pep.response(f"q-{i}").model_dump(mode="json", by_alias=True)
        r.pop("request_id")
        r["unavailable"] = [[x[11:], y[11:]] for x, y in r["unavailable"]]   # compare shapes, not dates
        finals.append((r["records"], r["pending"], [[x, y] for x, y in r["unavailable"]]))
    assert all(f[0] == [] and f[1] is False for f in finals)
    assert len({json.dumps(f[2]) for f in finals}) == 4                    # one span = the whole interval each
    for (recs, pend, sp), (a, b) in zip(finals, [("09:00", "10:00"), ("10:00", "11:00"), ("11:00", "12:00"),
                                                  ("12:00", "13:00")]):
        assert sp == [[format_utc(ex.utc(d, a))[11:], format_utc(ex.utc(d, b))[11:]]]
    assert len(pep.requests["q-2"].payload) == 0                               # S10: no payload ever loaded


# --------------------------------------------------------------------------
# S11 / test_snapshot_invalidation
# --------------------------------------------------------------------------
def test_cache_hit_and_valid_until_is_earliest_expiry():
    pep, _, _ = make()
    pep.read(q(t="15:05"))
    c5 = pep.sink.release[0]
    # role from the IdP has ttl 60 s: the earliest expiry
    assert c5["valid_until"] == format_utc(ex.utc(Z, "15:06"))
    assert c5["evidence_snapshot"].startswith("snap-")
    pep.read(q(t=ex.utc(Z, "15:05") + timedelta(seconds=30), rid_="q-2"))
    pep.read(q(t="15:07", rid_="q-3"))                                        # past valid_until
    assert [e.reason for e in pep.cache_log] == ["miss:new", "hit", "miss:expired"]
    assert pep.sink.release[1]["cache_hit"] is True and pep.sink.release[1]["request_id"] == "q-2"
    assert pep.sink.release[1]["counts"] == c5["counts"]


def _reasons(pep):
    return [e.reason for e in pep.cache_log]


def test_cache_not_reused_after_role_change():
    pep, _, _ = make()
    pep.read(q(t="15:05"))
    pep.read(q(t=ex.utc(Z, "15:05") + timedelta(seconds=10), rid_="q-2", role="customer"))
    assert _reasons(pep) == ["miss:new", "miss:snapshot"]


def test_cache_not_reused_after_grant_added_expired_or_revoked():
    pep, _, ps = make()
    sk, pk = new_device_key()
    ps.register_device_key("an", "phone", pk, now=ex.utc(Z, "08:00"))
    t0 = ex.utc(Z, "15:05")
    pep.read(q(t=t0))
    g = sign_grant({"grant_id": "g-1", "owner": "an", "consumer": "binh", "stream": "location",
                    "record_interval": {"from": format_utc(ex.utc(Z, "10:00")), "to": format_utc(ex.utc(Z, "10:30"))},
                    "expires_utc": format_utc(t0 + timedelta(seconds=40)), "nonce": "n1"}, sk)
    assert ps.add_grant(g, now=t0 + timedelta(seconds=5)).accepted
    pep.read(q(t=t0 + timedelta(seconds=10), rid_="q-2"))                    # grant added -> miss
    assert pep.sink.release[1]["valid_until"] == format_utc(t0 + timedelta(seconds=40))   # grant expiry
    assert pep.sink.release[1]["counts"]["release"] == 290 + 30
    pep.read(q(t=t0 + timedelta(seconds=20), rid_="q-3"))                    # same snapshot -> hit
    ps.revoke("g-1", now=t0 + timedelta(seconds=25))
    pep.read(q(t=t0 + timedelta(seconds=30), rid_="q-4"))                    # revoked -> miss
    assert _reasons(pep) == ["miss:new", "miss:snapshot", "hit", "miss:snapshot"]
    assert pep.sink.release[3]["counts"]["release"] == 290


@pytest.mark.skipif(find_spec("z3") is None, reason="z3 needed to classify a second version")
def test_cache_not_reused_after_policy_change_or_conflict():
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=False)
    ps.add_version("an", v1())
    pep, rs, _ = make(policies=ps)
    t0 = ex.utc(Z, "15:05")
    pep.read(q(t=t0))
    rs.as_role("acquisition").refine([rid(Z, "10:20")], "atHome", [False], "testimony", "owner")   # CONFLICT
    pep.read(q(t=t0 + timedelta(seconds=5), rid_="q-2"))
    pep.read(q(t=t0 + timedelta(seconds=10), rid_="q-3"))
    lunch = Rule("policy2", "forbid", {"op": "const", "val": True},
                 {"op": "and", "args": [{"op": "cmp", "attr": "minute", "rel": ">=", "val": 720},
                                        {"op": "cmp", "attr": "minute", "rel": "<", "val": 780}]}, action="read")
    v2 = make_artifact("an", 2, t0 + timedelta(seconds=12), "// v2 (hand IR)", ex.SCHEMA,
                       ir=PolicyIR(ex.PHI1_IR.rules + (lunch,)))
    assert ps.add_version("an", v2).kind == "narrowing"
    pep.read(q(t=t0 + timedelta(seconds=15), rid_="q-4"))
    assert _reasons(pep) == ["miss:new", "miss:snapshot", "hit", "miss:snapshot"]
    assert pep.sink.release[3]["counts"]["release"] == 290 - 60                # 12:00-13:00 now forbidden
    assert pep.sink.release[3]["policy_versions"]["access"].startswith("an/v2#")


def test_cache_not_reused_after_recalibration_with_veto():
    pep, _, _ = make(arm="FRESH-VETO", calibration_state_id="cal-1", decide_kw={"veto_sets": lambda r: None})
    t0 = ex.utc(Z, "15:05")
    pep.read(q(t=t0))
    pep.read(q(t=t0 + timedelta(seconds=5), rid_="q-2"))
    pep.calibration_state_id = "cal-2"
    pep.read(q(t=t0 + timedelta(seconds=10), rid_="q-3"))
    assert _reasons(pep) == ["miss:new", "hit", "miss:snapshot"]
    plain, _, _ = make(calibration_state_id="cal-1")                         # no veto: state not in snapshot
    plain.read(q(t=t0))
    plain.calibration_state_id = "cal-2"
    plain.read(q(t=t0 + timedelta(seconds=5), rid_="q-2"))
    assert _reasons(plain) == ["miss:new", "hit"]


def test_access_minute_boundary():
    """A policy that compares accessMinute (>= 16:40): valid_until stops at the boundary; crossing it misses."""
    late = Rule("policy2", "forbid", {"op": "const", "val": True},
                {"op": "cmp", "attr": "accessMinute", "rel": ">=", "val": 1000}, action="read")
    ir = PolicyIR(ex.PHI1_IR.rules + (late,))
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=False)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA, ir=ir))
    pep, _, _ = make(policies=ps)
    t0 = ex.utc(Z, "16:39") + timedelta(seconds=30)
    pep.read(q(t=t0))
    assert pep.sink.release[0]["valid_until"] == format_utc(ex.utc(Z, "16:40"))
    assert pep.sink.release[0]["counts"]["release"] == 290
    pep.read(q(t=ex.utc(Z, "16:40") + timedelta(seconds=10), rid_="q-2"))
    assert _reasons(pep) == ["miss:new", "miss:snapshot"]
    assert pep.sink.release[1]["counts"]["release"] == 0                     # forbidden after 16:40
    assert next_access_boundary(t0, ex.ZONE, [0, 1440]) is None


# --------------------------------------------------------------------------
# Gap shaping (Definition 6)
# --------------------------------------------------------------------------
def test_gap_widening_to_blocks():
    pep, _, _ = make(gap=GapShaping(g_min=15))
    r = pep.read(q())
    assert spans(r) == [["2026-11-03T03:00:00Z", "2026-11-03T04:15:00Z"]]   # 11:10 -> 11:15 local
    assert len(r.records) == 285


def test_random_blocks_are_deterministic():
    g = GapShaping(g_min=15, rho=0.1, key=b"k" * 32)
    a, _, _ = make(gap=g)
    b, _, _ = make(gap=g)
    ra, rb = a.read(q()), b.read(q(rid_="q-other"))
    assert spans(ra) == spans(rb) and len(ra.records) == len(rb.records)
    ra2 = a.read(q(rid_="q-again", t="15:30"))
    assert spans(ra2) == spans(ra)
    # rate over many blocks ~ rho
    t = datetime(2026, 1, 1, tzinfo=UTC)
    n = 4000
    held = sum(g.block_held("an", t + timedelta(minutes=15 * i)) for i in range(n))
    assert abs(held / n - 0.1) < 0.02
    with pytest.raises(ValueError):
        GapShaping(g_min=0, rho=0.1, key=b"k")
    with pytest.raises(ValueError):
        GapShaping(g_min=15, rho=0.1)


def test_returned_records_never_taken_back_with_shaping():
    pep, rs, _ = make(gap=GapShaping(g_min=15))
    r1 = pep.read(q())
    first = {x.record_id for x in r1.records}
    acq = rs.as_role("acquisition")
    acq.refine([rid(Z, f"10:{m:02d}") for m in range(45, 60)], "atHome", [True], "testimony", "owner")
    acq.refine([rid(Z, f"11:{m:02d}") for m in range(0, 10)], "atHome", [False], "testimony", "owner")
    r2 = pep.poll("q-7f1c", ex.utc(Z, "15:20"))
    assert first <= {x.record_id for x in r2.records}
    assert spans(r2) == [["2026-11-03T03:00:00Z", "2026-11-03T04:00:00Z"]]


# --------------------------------------------------------------------------
# Workload meta, sinks, run_request
# --------------------------------------------------------------------------
def test_workload_meta_ignored_by_decision_and_kept_in_c11():
    pep, _, _ = make(cache=False)
    a = pep.read(q())
    b = pep.read(q(rid_="q-w", workload={"id": "W3a", "attacker": "label_aware", "repeat_index": 3}))
    assert [x.record_id for x in a.records] == [x.record_id for x in b.records]
    fr = pep.close("q-w", ex.utc(Z, "15:06"))
    assert fr.workload == "W3a" and fr.repeat_index == 3


def test_jsonl_sink_and_run_request(tmp_path):
    with JsonlSink(tmp_path / "raw", extra={"config_sha256": "abc"}) as sink:
        pep, _, _ = make(sink=sink)
        fr = run_request(pep, q(), close_at=ex.utc(Z, "15:10"))
    assert fr.returned_count == 290
    lines = [json.loads(x) for x in (tmp_path / "raw" / "final.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 1 and lines[0]["config_sha256"] == "abc" and lines[0]["returned_count"] == 290
    assert (tmp_path / "raw" / "release.jsonl").exists() and (tmp_path / "raw" / "transcript.jsonl").exists()


def test_read_twice_same_id_refused():
    pep, _, _ = make()
    pep.read(q())
    with pytest.raises(ValueError):
        pep.read(q())
