"""Property tests for M13 (spec 09 §9.2 row M13, 09 §9.1 counterexample rows).

- grouped decision == per-record decision, for FROZEN and FRESH-VETO
  (test_segments_equal_per_record / test_grouped_equals_per_record);
- the veto only removes releases (test_veto_monotone);
- the counterexample with two records of one key and different scores;
- a solver timeout redacts.
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import running_example as ex
from cpsedge.pdp import ARMS, RecordEvidence, decide, expand_segments, veto_from_scores
from cpsedge.timecore import format_utc

ATHOME_SETS = [[True], [False], [True, False]]
DAY = "2026-11-03"


@st.composite
def record_runs(draw, max_len=40):
    """Random records on Tuesday from 07:30 with gaps, random frozen sets and scores."""
    n = draw(st.integers(min_value=1, max_value=max_len))
    t = ex.utc(DAY, "07:30")
    recs = []
    for _ in range(n):
        t += timedelta(minutes=draw(st.sampled_from([1, 1, 1, 2, 30])))
        s = draw(st.sampled_from(ATHOME_SETS))
        p = draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False))
        recs.append(RecordEvidence(
            f"an/location/{format_utc(t)}", t,
            {"dayType": [draw(st.sampled_from(["work", "off"]))],
             "onCall": draw(st.sampled_from([[True], [False], [True, False]])),
             "atHome": s},
            p_hat={"atHome": {"true": p, "false": 1 - p}},
            conflicted=draw(st.booleans()) and draw(st.booleans()),
        ))
    return recs


q_state = st.fixed_dictionaries({"true": st.floats(0.0, 1.0), "false": st.floats(0.0, 1.0)})


def req_for(recs):
    start, end = recs[0].t_utc, recs[-1].t_utc + timedelta(minutes=1)
    return ex.Request.model_validate({
        "request_id": "q-prop", "consumer": {"id": "binh", "roles": ["supervisor"]}, "action": "read",
        "owner": "an", "stream": "location",
        "interval": {"from": format_utc(start), "to": format_utc(end)}, "t_access": format_utc(end)})


@settings(max_examples=150, deadline=None)
@given(record_runs(), q_state)
def test_grouped_equals_per_record(recs, q_now):
    req = req_for(recs)
    for arm, ctx in [("FROZEN", ex.context()),
                     ("FRESH-VETO", ex.context(veto_sets=veto_from_scores(ex.SCHEMA, {"atHome": q_now})))]:
        grouped = decide(req, recs, ex.policies(), ARMS[arm], ctx)
        single = decide(req, recs, ex.policies(), ARMS[arm], ctx, group=False)
        assert [(o.record_id, o.outcome) for o in grouped.records] == \
               [(o.record_id, o.outcome) for o in single.records]
        # segments expand back to exactly the per-record outcomes
        assert expand_segments(grouped.result.segments, 60) == [(o.t_utc, o.outcome) for o in grouped.records]
        assert grouped.result.stats.distinct_keys <= single.result.stats.distinct_keys


@settings(max_examples=300, deadline=None)
@given(record_runs(), q_state)
def test_veto_monotone(recs, q_now):
    """FRESH-VETO releases a subset of FROZEN; nothing redacted/withheld becomes released."""
    req = req_for(recs)
    frozen = decide(req, recs, ex.policies(), ARMS["FROZEN"], ex.context())
    vetoed = decide(req, recs, ex.policies(), ARMS["FRESH-VETO"],
                    ex.context(veto_sets=veto_from_scores(ex.SCHEMA, {"atHome": q_now})))
    assert set(vetoed.ids("release")) <= set(frozen.ids("release"))
    for f, v in zip(frozen.records, vetoed.records):
        if f.outcome != "release":
            assert v.outcome == f.outcome
        elif v.outcome != "release":
            assert v.outcome == "withhold" and v.via == "veto"


def test_counterexample_two_records_same_key_different_scores():
    """09 §9.1 v0.3.1: pi(home)=0.10 and 0.30; stored q=(0.60, 0.80) -> both {false};
    new q_home=0.80 -> r1 {false}, r2 {false,true}. FROZEN: both release. FRESH-VETO: r1 release, r2 withhold."""
    t1, t2 = ex.utc(DAY, "09:00"), ex.utc(DAY, "09:01")
    recs = [RecordEvidence(f"an/location/{format_utc(t)}", t,
                           {"dayType": ["work"], "onCall": [False], "atHome": [False]},
                           p_hat={"atHome": {"true": p, "false": 1 - p}}) for t, p in [(t1, 0.10), (t2, 0.30)]]
    req = req_for(recs)
    frozen = decide(req, recs, ex.policies(), ARMS["FROZEN"], ex.context())
    assert [o.outcome for o in frozen.records] == ["release", "release"]
    assert frozen.result.stats.distinct_keys == 1
    ctx = ex.context(veto_sets=veto_from_scores(ex.SCHEMA, {"atHome": {"true": 0.80, "false": 0.80}}))
    vetoed = decide(req, recs, ex.policies(), ARMS["FRESH-VETO"], ctx)
    assert [o.outcome for o in vetoed.records] == ["release", "withhold"]
    single = decide(req, recs, ex.policies(), ARMS["FRESH-VETO"], ctx, group=False)
    assert [o.outcome for o in single.records] == ["release", "withhold"]


def test_solver_timeout_redacts(monkeypatch):
    import cpsedge.compiler.z3enc as z3enc
    from cpsedge.compiler.z3enc import ExactResult

    monkeypatch.setattr(z3enc, "exact_outcome", lambda *a, **k: ExactResult("timeout", smt_calls=2))
    recs, _ = ex.records(DAY, "10:45", "11:00")      # all {true,false}: Kleene U -> solver
    out = decide(ex.request(DAY, "10:45", "11:00", ex.utc(DAY, "15:05")), recs,
                 ex.policies(), ARMS["FROZEN"], ex.context())
    assert out.result.counts.redact == 15
    assert out.result.stats.solver_timeouts == 1
    assert out.result.segments[0].reason == "solver_timeout"


def test_records_outside_interval_ignored():
    recs, _ = ex.records(DAY, "09:00", "10:00")
    out = decide(ex.request(DAY, "09:30", "09:40", ex.utc(DAY, "15:05")), recs,
                 ex.policies(), ARMS["FROZEN"], ex.context())
    assert out.result.stats.records == 10


def test_empty_interval():
    out = decide(ex.request(DAY, "09:30", "09:40", ex.utc(DAY, "15:05")), [],
                 ex.policies(), ARMS["FROZEN"], ex.context())
    assert out.result.segments == [] and out.result.counts.total == 0


def test_unknown_arm_evaluator_rejected():
    from cpsedge.pdp import ArmConfig
    with pytest.raises(ValueError):
        decide(ex.request(DAY, "09:30", "09:40", ex.utc(DAY, "15:05")), [],
               ex.policies(), ArmConfig("X", evaluator="llm"), ex.context())  # type: ignore[arg-type]
