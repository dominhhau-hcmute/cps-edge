"""Mandatory regression test: the paper's running example (spec 09 §9.1).

Built with M1, M2, M10 and M13. Rows of 09 §9.1 that need M6, M7, M11, M12 or
M14 come with those modules (B1-B4).
"""
from __future__ import annotations

import pytest

import running_example as ex
from cpsedge.pdp import ARMS, decide, expand_segments
from cpsedge.timecore import format_utc


def run(arm, q=ex.Q_A, recs=None, pctx=None, ctx=None, **req_kw):
    if recs is None:
        recs, _ = ex.records(q["day"], q["start"], q["end"])
    req = ex.request(q["day"], q["start"], q["end"], q["t_access"], **req_kw)
    return decide(req, recs, pctx or ex.policies(), ARMS[arm], ctx or ex.context())


def leaked(out, truth) -> int:
    return sum(1 for rid in out.ids("release") if truth[rid])


def local(seg_t) -> str:
    h = (seg_t.hour + 7) % 24
    return f"{h:02d}:{seg_t.minute:02d}"


# --------------------------------------------------------------------------
# q_A with FROZEN: 290 / 45 / 25, 4 segments, 3 keys, 2 Z3 calls
# --------------------------------------------------------------------------
def test_q_a_frozen():
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    out = run("FROZEN", recs=recs)
    r = out.result
    assert r.counts.model_dump() == {"release": 290, "redact": 45, "withhold": 25}
    assert [(local(s.from_), local(s.to), s.outcome) for s in r.segments] == [
        ("09:00", "10:00", "release"), ("10:00", "10:45", "redact"),
        ("10:45", "11:10", "withhold"), ("11:10", "15:00", "release")]
    assert r.stats.distinct_keys == 3
    assert r.stats.smt_calls == 2
    assert r.stats.prefilter_decided == 2
    assert leaked(out, truth) == 0
    w = r.segments[2]
    assert w.via == "smt" and w.unknown == ["atHome"] and w.deciding_sets == [["atHome"]]
    assert r.segments[1].reason == "forbid:atHome"


def test_q_a_matches_c5_example_shape():
    """Spec 02 C5 example: same segments, counts and stats."""
    r = run("FROZEN").result
    seg = [(format_utc(s.from_), format_utc(s.to), s.n, s.outcome) for s in r.segments]
    assert seg == [
        ("2026-11-03T02:00:00Z", "2026-11-03T03:00:00Z", 60, "release"),
        ("2026-11-03T03:00:00Z", "2026-11-03T03:45:00Z", 45, "redact"),
        ("2026-11-03T03:45:00Z", "2026-11-03T04:10:00Z", 25, "withhold"),
        ("2026-11-03T04:10:00Z", "2026-11-03T08:00:00Z", 230, "release"),
    ]
    assert r.stats.records == 360
    assert r.policy_versions.access == "an/v1#9c1e"


def test_q_a_after_testimony_home_until_11():
    """Testimony: 10:45-10:59 home, 11:00-11:09 not home -> 300 / 60, nothing at home released."""
    recs, truth = ex.records("2026-11-03", "09:00", "15:00",
                             refined={"10:45-11:00": [True], "11:00-11:10": [False]})
    out = run("FROZEN", recs=recs)
    assert out.result.counts.model_dump() == {"release": 300, "redact": 60, "withhold": 0}
    assert leaked(out, truth) == 0


# --------------------------------------------------------------------------
# Baseline arms on q_A
# --------------------------------------------------------------------------
def test_q_a_req_releases_everything():
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    ctx = ex.context(at_access={"dayType": ["work"], "onCall": [False], "atHome": [False]},
                     at_access_p_hat={"atHome": {"true": 0.03, "false": 0.97}})
    out = run("REQ", recs=recs, ctx=ctx)
    assert out.result.counts.model_dump() == {"release": 360, "redact": 0, "withhold": 0}
    assert leaked(out, truth) == 60


@pytest.mark.parametrize("arm", ["ARGMAX", "STRICT"])
def test_q_a_argmax_cedar(arm):
    pytest.importorskip("cedarpy")
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    out = run(arm, recs=recs)
    assert out.result.counts.model_dump() == {"release": 315, "redact": 45, "withhold": 0}
    assert leaked(out, truth) == 15


def test_q_a_argmax_x_exact():
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    out = run("ARGMAX-X", recs=recs)
    assert out.result.counts.model_dump() == {"release": 315, "redact": 45, "withhold": 0}
    assert leaked(out, truth) == 15


@pytest.mark.parametrize("arm", ["KLEENE", "BDD", "PARTIAL"])
def test_q_a_frozen_evidence_arms(arm):
    if arm == "BDD":
        pytest.importorskip("dd")
    if arm == "PARTIAL":
        pytest.importorskip("cedarpy")
    out = run(arm)
    assert out.result.counts.model_dump() == {"release": 290, "redact": 45, "withhold": 25}


# --------------------------------------------------------------------------
# q_B, q_C, q_D (Table 1)
# --------------------------------------------------------------------------
def q_b_records():
    return ex.records("2026-11-07", "19:00", "20:00", dayType=["off"], onCall=[True, False], atHome=[False])


def test_q_b_roster_down_withholds_on_oncall():
    recs, _ = q_b_records()
    r = run("FROZEN", q=ex.Q_B, recs=recs).result
    assert r.counts.model_dump() == {"release": 0, "redact": 0, "withhold": 60}
    assert r.segments[0].deciding_sets == [["onCall"]]


@pytest.mark.parametrize("on_call,expected", [(True, "release"), (False, "redact")])
def test_q_b_after_roster_retry(on_call, expected):
    recs, _ = ex.records("2026-11-07", "19:00", "20:00", dayType=["off"], onCall=[on_call], atHome=[False])
    counts = run("FROZEN", q=ex.Q_B, recs=recs).result.counts.model_dump()
    assert counts[expected] == 60


def test_q_b_argmax_denies():
    pytest.importorskip("cedarpy")
    recs, _ = q_b_records()
    assert run("ARGMAX", q=ex.Q_B, recs=recs).result.counts.redact == 60


def q_c_records():
    return ex.records("2026-11-18", "10:00", "11:00", dayType=["work", "off"], onCall=[True], atHome=[False])


def test_q_c_exact_releases_kleene_withholds():
    recs, _ = q_c_records()
    assert run("FROZEN", q=ex.Q_C, recs=recs).result.counts.release == 60
    assert run("KLEENE", q=ex.Q_C, recs=recs).result.counts.withhold == 60


def test_q_c_argmax_denies():
    pytest.importorskip("cedarpy")
    recs, _ = q_c_records()
    assert run("ARGMAX", q=ex.Q_C, recs=recs).result.counts.redact == 60


@pytest.mark.parametrize("arm", ["FROZEN", "KLEENE", "ARGMAX-X", "ARGMAX", "STRICT", "PARTIAL"])
def test_q_d_customer_everything_redacted(arm):
    if arm in ("ARGMAX", "STRICT", "PARTIAL"):
        pytest.importorskip("cedarpy")
    r = run(arm, consumer="chi", role="customer").result
    assert r.counts.model_dump() == {"release": 0, "redact": 360, "withhold": 0}


# --------------------------------------------------------------------------
# Versions, repeats, mandatory rules, conflicts
# --------------------------------------------------------------------------
def test_v2_narrowing_rerun_after_testimony():
    """v2 = v1 + 'not 12:00-13:00' -> 240 released / 120 redacted."""
    recs, _ = ex.records("2026-11-03", "09:00", "15:00",
                         refined={"10:45-11:00": [True], "11:00-11:10": [False]})
    pctx = ex.policies(access=ex.V2)
    for r in recs:
        r.policy_version = ex.V2.version
    counts = run("FROZEN", recs=recs, pctx=pctx).result.counts.model_dump()
    assert counts == {"release": 240, "redact": 120, "withhold": 0}


def test_record_under_older_version_gets_the_conjunction():
    """Access under v2, records collected under v1: phi_eff = phi_v2 AND phi_v1 (distinct keys)."""
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    pctx = ex.policies(access=ex.V2, **{ex.V1.version: ex.V1})
    for r in recs:
        r.policy_version = ex.V1.version
    r = run("FROZEN", recs=recs, pctx=pctx).result
    assert r.counts.release == 290 - 60      # the lunch hour is now redacted too
    assert r.policy_versions.record == [ex.V1.version]


def test_repeat_100_times_same_result():
    """[10:00, 11:00) Tuesday, 100 different t_access, nothing else changes."""
    from datetime import timedelta
    recs, truth = ex.records("2026-11-03", "10:00", "11:00")
    seen = set()
    for i in range(100):
        q = dict(day="2026-11-03", start="10:00", end="11:00",
                 t_access=ex.utc("2026-11-03", "11:00") + timedelta(minutes=7 * i + 1))
        out = run("FROZEN", q=q, recs=recs)
        seen.add(tuple(sorted(out.result.counts.model_dump().items())))
        assert leaked(out, truth) == 0
    assert len(seen) == 1


@pytest.mark.parametrize("consumer,role,mandatory,grant,expected", [
    ("binh", "supervisor", [], None, "release"),                    # no mandatory rule
    ("hr1", "hr", [ex.M1], None, "redact"),                          # one rule fires
    ("hr1", "hr", [ex.M1, ex.M2], None, "redact"),                   # two rules, one fires
    ("binh", "supervisor", [ex.M1, ex.M2], None, "release"),         # two rules, none fires -> An's policy
    ("hr1", "hr", [ex.M1, ex.M2], "g-51a0", "redact"),               # a grant never beats M
    ("binh", "supervisor", [ex.M1, ex.M2], "g-51a0", "release"),     # grant beats An's own policy
])
def test_mandatory_disjunction(consumer, role, mandatory, grant, expected):
    """v0.3 M = M1 OR M2 (not AND). Records at 10:00 local; the grant case uses an at-home record."""
    q = dict(day="2026-11-03", start="10:00", end="10:01", t_access=ex.utc("2026-11-03", "15:05"))
    recs, _ = ex.records(q["day"], q["start"], q["end"], atHome=[True] if grant else [False])
    for r in recs:
        r.grant_id = grant
    out = run("FROZEN", q=q, recs=recs, pctx=ex.policies(*mandatory), consumer=consumer, role=role)
    assert out.records[0].outcome == expected


def test_mandatory_both_fire_at_night():
    q = dict(day="2026-11-03", start="03:00", end="03:01", t_access=ex.utc("2026-11-03", "15:05"))
    recs, _ = ex.records(q["day"], q["start"], q["end"], atHome=[False])
    out = run("FROZEN", q=q, recs=recs, pctx=ex.policies(ex.M1, ex.M2), consumer="hr1", role="hr")
    assert out.records[0].outcome == "redact"
    assert out.result.segments[0].reason == "mandatory"


def test_conflicted_record_is_redacted_and_q_a_unchanged():
    """Testimony {false} at 10:20 (frozen {true}) -> CONFLICT -> that record stays redacted."""
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    for r in recs:
        if r.record_id.endswith("T03:20:00Z"):
            r.conflicted = True
    out = run("FROZEN", recs=recs)
    assert out.result.counts.model_dump() == {"release": 290, "redact": 45, "withhold": 25}
    assert [o.via for o in out.records if o.record_id.endswith("T03:20:00Z")] == ["conflict"]


def test_fresh_veto_on_q_a():
    """Simulated current state making 09:30-09:59 {true,false}: 30 release -> withhold, never the reverse."""
    from cpsedge.pdp import veto_from_scores
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    for r in recs:
        local_min = (r.t_utc.hour * 60 + r.t_utc.minute + 420) % 1440
        if 570 <= local_min < 600:
            r.p_hat = {"atHome": {"true": 0.25, "false": 0.75}}   # 1-0.25=0.75 <= 0.80 under the new state
    ctx = ex.context(veto_sets=veto_from_scores(ex.SCHEMA, {"atHome": {"true": 0.80, "false": 0.80}}))
    frozen = run("FROZEN", recs=recs)
    vetoed = run("FRESH-VETO", recs=recs, ctx=ctx)
    assert vetoed.result.counts.model_dump() == {"release": 260, "redact": 45, "withhold": 55}
    assert vetoed.result.stats.vetoes == 30
    assert set(vetoed.ids("release")) <= set(frozen.ids("release"))


def test_pdp_ignores_workload_meta():
    a = run("FROZEN", workload={"id": "W3a", "attacker": "label_aware", "repeat_index": 0})
    b = run("FROZEN", workload={"id": "W1", "repeat_index": 7})
    c = run("FROZEN")
    assert a.result == b.result == c.result


def test_segments_cover_every_record():
    out = run("FROZEN")
    expanded = expand_segments(out.result.segments, 60)
    assert [(o.t_utc, o.outcome) for o in out.records] == expanded
