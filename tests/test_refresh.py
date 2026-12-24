"""M6.6 RefreshEvidence (spec 04 §M6.6 tests): ROLL changes exactly at 6-hour boundaries, RAND gives different
sets for a boundary record across evaluations, FROZEN always gives the same set."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from cpsedge.predsvc.refresh import RefreshEvidence

UTC = timezone.utc
T0 = datetime(2026, 11, 3, 0, 0, tzinfo=UTC)


def make(mode, q_true_after=0.5, ties=False, alpha_true=0.01):
    """One day of minutes; ACI threshold of class true drops from 0.9 to q_true_after at 07:00."""
    times = [int((T0 + timedelta(minutes=i)).timestamp()) for i in range(24 * 60)]
    q = [{"true": 0.9 if i < 7 * 60 else q_true_after, "false": 0.8} for i in range(len(times))]
    a = [{"true": alpha_true, "false": 0.05} for _ in times]
    cal_true = [0.25] * 50 + [i / 100 for i in range(100)] if ties else [i / 100 for i in range(100)]
    return RefreshEvidence(mode=mode, times=times, q_rows=q, a_rows=a,
                           cal_sorted={"true": sorted(cal_true), "false": [i / 100 for i in range(100)]},
                           seed=7, log=[])


def test_roll_changes_exactly_at_6h_boundaries():
    r = make("roll")
    p = 0.4                                        # s_true = 0.6: in the set while q_true = 0.9, out when 0.5
    at = lambda h, m=0: r.set_for(p, T0 + timedelta(hours=h, minutes=m), "q-1", "rid")  # noqa: E731
    assert True in at(5, 59) and True in at(6, 0) and True in at(11, 59)     # state of 06:00 (q still 0.9 then)
    assert True not in at(12, 0)                                              # state of 12:00 sees the drop at 07:00
    assert r.roll_state(T0 + timedelta(hours=12, minutes=30))[0] == "roll-2"
    assert r.boundary(T0 + timedelta(hours=17, minutes=59))[0] == 2
    assert len({e["state_id"] for e in r.log}) == 3


def test_roll_is_deterministic_and_applies_to_old_records():
    r = make("roll")
    t = T0 + timedelta(hours=13)
    assert r.set_for(0.4, t, "q-1", "old") == r.set_for(0.4, t, "q-2", "old")


def test_rand_differs_across_evaluations_for_a_boundary_record():
    r = make("rand", ties=True, alpha_true=0.6)    # p(true) in [0.49, 0.83] for the tied score: crosses 0.6
    t = T0 + timedelta(hours=10)
    p_tie = 0.75                                   # s_true = 0.25: tied with 51 calibration scores
    sets = {tuple(r.set_for(p_tie, t, f"q-{i}", "rid")) for i in range(60)}
    assert len(sets) > 1                           # fresh U each evaluation
    assert r.set_for(p_tie, t, "q-5", "rid") == r.set_for(p_tie, t, "q-5", "rid")   # same key, same U


def test_rand_pvalue_semantics():
    r = make("rand")
    t = T0 + timedelta(hours=10)
    assert r.set_for(0.999, t, "q", "x") == [True]                   # s_true tiny -> p(true) ~ 1; s_false huge
    assert r.set_for(0.0, t, "q", "x") == [False]
    assert r.evidence({}, t, "q", "x") is None
    assert r.evidence({"atHome": {"true": 0.999, "false": 0.001}}, t, "q", "x") == [True]


def test_load_needs_cal_scores(tmp_path, monkeypatch):
    df = pd.DataFrame({"t_utc": [1, 2], "attr": "atHome", "qhat_json": ['{"true": 0.9, "false": 0.8}'] * 2,
                       "eps_json": ['{"true": 0.01, "false": 0.05}'] * 2})
    monkeypatch.setattr(pd, "read_parquet", lambda p, columns=None, **k: df[columns])
    cal = tmp_path / "c.json"
    cal.write_text(json.dumps({"q_hat": {}}), encoding="utf-8")
    with pytest.raises(ValueError):
        RefreshEvidence.load("x", cal, "roll")
    cal.write_text(json.dumps({"cal_scores": {"true": [0.1, 0.2], "false": ["0.3"]}}), encoding="utf-8")
    r = RefreshEvidence.load("x", cal, "rand", keep_log=True)
    assert r.cal_sorted["false"] == [0.3] and r.log == []
