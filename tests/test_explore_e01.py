"""E01 (and E09): ACI with a label schedule and a guard (src/cpsedge/predsvc/online_sched.py)."""
from __future__ import annotations

import math

import numpy as np
import pytest

from cpsedge.predsvc.online import online_sets
from cpsedge.predsvc.online_sched import (FULL, L_and_dL, best_guess, bound, make_schedule, max_overlap,
                                          online_sets_sched)

EPS = {"true": 0.01, "false": 0.05}
GAMMA = 0.005
T0 = 1_793_000_000


def _case(seed, n_cal=400, n_test=3000, unlabelled=0.25, gaps=True, shift=0.0):
    rng = np.random.default_rng(seed)
    y_cal = rng.random(n_cal) < 0.4
    p_cal = np.clip(rng.normal(np.where(y_cal, 0.75, 0.25), 0.15), 0, 1)
    y = rng.random(n_test) < 0.4
    p_test = np.clip(rng.normal(np.where(y, 0.75 - shift, 0.25), 0.18), 0, 1)
    step = 60 * np.ones(n_test, dtype=np.int64)
    if gaps:                                   # some longer holes in time (phone off, night)
        step[rng.random(n_test) < 0.01] = 60 * 240
    t_test = T0 + np.cumsum(step)
    y_test = [None if rng.random() < unlabelled else bool(v) for v in y]
    return p_cal, y_cal, p_test, t_test, y_test


def _sched(name, t_test, eligible=None):
    return make_schedule(name, t_test, "es_test", "Europe/Rome", 20261106, eligible=eligible)


# ------------------------------------------------------------------ reproduction of online_sets
@pytest.mark.parametrize("seed", [0, 1, 2, 3, 4])
def test_delay60_without_guard_equals_online_sets(seed):
    p_cal, y_cal, p_test, t_test, y_test = _case(seed, shift=0.1 * (seed % 3))
    ref = online_sets("aci", p_test, t_test, y_test, p_cal, y_cal, np.zeros(len(y_cal), np.int64), dict(EPS),
                      gamma=GAMMA, label_delay_s=3600)
    new = online_sets_sched(p_test, t_test, y_test, p_cal, y_cal, dict(EPS), gamma=GAMMA,
                            schedule=_sched("delay60", t_test))
    assert new.sets == ref.sets
    assert new.q_rows == ref.q_rows
    assert new.eps_rows == ref.eps_rows
    assert new.updates == ref.updates
    assert not any(new.guard)
    assert new.natural == new.sets


# ------------------------------------------------------------------ guard
def _cal_100_true():
    """>= 100 points of class true, so that eps_true = 0.01 gives a finite threshold (k <= n)."""
    rng = np.random.default_rng(7)
    y_cal = np.r_[np.ones(150, bool), np.zeros(150, bool)]
    p_cal = np.r_[rng.uniform(0.6, 1.0, 150), rng.uniform(0.0, 0.4, 150)]
    return p_cal, y_cal


def test_none_with_guard_60_full_after_exactly_60_false_sets():
    p_cal, y_cal = _cal_100_true()
    n = 400
    t = T0 + 60 * np.arange(n)
    p = np.full(n, 0.001)                     # every natural set is ["false"]
    y = [False] * n
    r = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched("none", t), guard_d=60)
    assert all(s == ["false"] for s in r.natural)
    assert r.sets[:60] == [["false"]] * 60
    assert all(s == FULL for s in r.sets[60:])
    assert r.guard[:60] == [False] * 60 and all(r.guard[60:])
    assert r.first_guard_index == 60 and r.updates == 0 and r.pending_end == 60


def test_guard_mode_A_keeps_true_singletons():
    p_cal, y_cal = _cal_100_true()
    n = 200
    t = T0 + 60 * np.arange(n)
    p = np.r_[np.full(100, 0.001), np.full(100, 0.999)]      # 100 ["false"], then 100 ["true"]
    y = [None] * n
    a = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched("none", t), guard_d=60,
                          guard_mode="A")
    b = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched("none", t), guard_d=60,
                          guard_mode="B")
    assert all(s == ["true"] for s in a.sets[100:])
    assert all(s == FULL for s in b.sets[100:])
    assert a.sets[:100] == b.sets[:100]


@pytest.mark.parametrize("name", ["delay60", "eod", "rand10", "none"])
@pytest.mark.parametrize("seed", [0, 1])
def test_guard_keeps_G_and_dL_at_most_d(name, seed):
    p_cal, y_cal, p_test, t_test, y_test = _case(seed, shift=0.25)
    r = online_sets_sched(p_test, t_test, y_test, p_cal, y_cal, dict(EPS), gamma=GAMMA,
                          schedule=_sched(name, t_test), guard_d=60)
    # replay G from the result
    applied_at = {i: a for i, a in enumerate(r.arrival) if a is not None}
    for k in range(len(t_test)):
        g = sum(1 for i in range(k) if r.sets[i] == ["false"]
                and not (i in applied_at and applied_at[i] <= t_test[k]))
        assert g <= 60
        if g >= 60:
            assert r.guard[k]
    _, dL = L_and_dL(r, t_test, y_test)
    assert dL <= 60


# ------------------------------------------------------------------ forward only
@pytest.mark.parametrize("name", ["delay60", "eod", "rand10"])
def test_forward_only_labels_never_change_earlier_sets(name):
    p_cal, y_cal, p_test, t_test, y_test = _case(5, n_test=800, unlabelled=0.0)
    a = online_sets_sched(p_test, t_test, y_test, p_cal, y_cal, dict(EPS), gamma=0.01,
                          schedule=_sched(name, t_test), guard_d=60)
    for r_ in (100, 300, 500):
        if a.arrival[r_] is None:
            continue
        flipped = list(y_test)
        flipped[r_] = not flipped[r_]
        b = online_sets_sched(p_test, t_test, flipped, p_cal, y_cal, dict(EPS), gamma=0.01,
                              schedule=_sched(name, t_test), guard_d=60)
        for i in range(len(t_test)):
            if t_test[i] < a.arrival[r_]:
                assert a.sets[i] == b.sets[i], (name, r_, i)


# ------------------------------------------------------------------ Proposition 3
def _check_bound(res, t, y):
    L, dL = L_and_dL(res, t, y)
    nH = sum(1 for v in y if v is True)
    assert L <= bound(nH, dL, EPS["true"], GAMMA) + 1e-9, (L, nH, dL)


@pytest.mark.parametrize("name", ["delay60", "eod", "rand10", "none"])
@pytest.mark.parametrize("guard", [None, 60])
@pytest.mark.parametrize("seed", [0, 1, 2])
def test_bound_holds_on_random_traces(name, guard, seed):
    p_cal, y_cal, p_test, t_test, y_test = _case(seed, shift=0.3)
    r = online_sets_sched(p_test, t_test, y_test, p_cal, y_cal, dict(EPS), gamma=GAMMA,
                          schedule=_sched(name, t_test), guard_d=guard)
    _check_bound(r, t_test, y_test)


@pytest.mark.parametrize("name", ["delay60", "eod", "none"])
@pytest.mark.parametrize("guard", [None, 60])
def test_bound_holds_on_adversarial_trace(name, guard):
    """Every test minute is truly at home but looks like away: the worst case for L."""
    p_cal, y_cal = _cal_100_true()
    n = 5000
    t = T0 + 60 * np.arange(n)
    p = np.full(n, 0.02)
    y = [True] * n
    r = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched(name, t), guard_d=guard)
    _check_bound(r, t, y)


def test_withheld_schedule():
    t = T0 + 60 * np.arange(4)
    el = [True, False, True, True]
    s = _sched("withheld", t, eligible=el)
    assert s(0, ["true", "false"]) == int(t[0]) + 3600
    assert s(1, ["true", "false"]) is None          # two-valued but not eligible (denied outright)
    assert s(2, ["true"]) is None                   # denied outright: no question, no label
    assert s(3, ["false"]) is None                  # released: no question
    with pytest.raises(ValueError):
        _sched("withheld", t)


def test_withheld_eligibility_with_G03():
    """12:30 on a working day (lunch break forbidden) is not eligible; 10:00 on a working day is."""
    pytest.importorskip("cedarpy")
    from pathlib import Path

    from cpsedge.attacks.truth import TruthRecord, permitted_if_not_protected
    from cpsedge.contracts import load_attributes
    from cpsedge.workloads.templates import load_templates

    schema = load_attributes("schema/attributes.yaml")
    tpl = {t.id: t for t in load_templates(Path("bench/templates/provisional"))}["G-03"]
    ir = tpl.compile(schema)
    roles = ["supervisor", "customer", "hr"]

    def rec(minute):
        return TruthRecord("o/location/x", None, minute, None, True, (True, False),
                           {"dayType": "work", "onCall": False, "minute": minute})
    assert permitted_if_not_protected(ir, rec(10 * 60), roles, "atHome") is True
    assert permitted_if_not_protected(ir, rec(12 * 60 + 30), roles, "atHome") is False


def test_eod_is_next_local_midnight():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Rome")
    t = np.array([int(datetime(2026, 3, 10, 23, 59, tzinfo=tz).timestamp()),
                  int(datetime(2026, 3, 11, 0, 0, tzinfo=tz).timestamp())])
    s = _sched("eod", t)
    assert s(0, ["false"]) == int(datetime(2026, 3, 11, 0, 0, tzinfo=tz).timestamp())
    assert s(1, ["false"]) == int(datetime(2026, 3, 12, 0, 0, tzinfo=tz).timestamp())


def test_rand10_is_a_fixed_draw():
    t = T0 + 60 * np.arange(5000)
    s1, s2 = _sched("rand10", t), _sched("rand10", t)
    a = [s1(i, ["false"]) for i in range(len(t))]
    assert a == [s2(i, ["false"]) for i in range(len(t))]
    share = sum(x is not None for x in a) / len(a)
    assert 0.08 < share < 0.12


def test_max_overlap_ends_before_starts():
    assert max_overlap([(0, 10), (10, 20)]) == 1
    assert max_overlap([(0, 10), (5, 20), (6, math.inf)]) == 3
    assert max_overlap([]) == 0


# ------------------------------------------------------------------ E09: best guess in the set
def test_best_guess_rule_matches_argmax_ties():
    assert best_guess(0.6) == "true"
    assert best_guess(0.5) == "false"
    assert best_guess(float(np.float32(0.5000001))) == "false"
    assert best_guess(0.4) == "false"


def test_add_best_guess_every_set_contains_it():
    p_cal, y_cal, p_test, t_test, y_test = _case(3, shift=0.3)
    r = online_sets_sched(p_test, t_test, y_test, p_cal, y_cal, dict(EPS), gamma=GAMMA,
                          schedule=_sched("delay60", t_test), add_best_guess=True)
    assert all(best_guess(p) in s for p, s in zip(p_test, r.sets))
    assert all(s in (["true"], ["false"], FULL) for s in r.sets)


def test_aci_learns_on_the_issued_set():
    """E09 §7: err is measured on the issued set (after the union), not on the natural set."""
    y_cal = np.r_[np.ones(100, bool), np.zeros(100, bool)]
    p_cal = np.r_[np.full(100, 0.9), np.full(100, 0.7)]
    t = np.array([T0, T0 + 3600])
    p = np.array([0.6, 0.6])
    y = [True, True]
    on = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched("delay60", t),
                           add_best_guess=True)
    off = online_sets_sched(p, t, y, p_cal, y_cal, dict(EPS), gamma=GAMMA, schedule=_sched("delay60", t),
                            add_best_guess=False)
    assert on.natural[0] == ["false"] and on.sets[0] == FULL
    assert on.eps_rows[1]["true"] == pytest.approx(0.01005)
    assert off.eps_rows[1]["true"] == pytest.approx(0.00505)


# ------------------------------------------------------------------ build script on a synthetic owner
def _load_build_script():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("e01_build", Path("scripts/explore/e01_build.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _synthetic_owner(seed=11):
    """An annotation table and calibration.json written the way predsvc/service.py writes them."""
    import json

    import pandas as pd

    from cpsedge.predsvc.conformal import nonconformity
    from cpsedge.predsvc.service import _qjson
    p_cal, y_cal, p_test, t_test, y_test = _case(seed, n_test=1500, shift=0.2)
    on = online_sets("aci", p_test, t_test, y_test, p_cal, y_cal, np.zeros(len(y_cal), np.int64), dict(EPS),
                     gamma=GAMMA, label_delay_s=3600)
    s = nonconformity(p_cal, y_cal)
    cal = {"online": {"gamma": GAMMA, "label_delay_min": 60, "updates": on.updates},
           "cal_scores": {c: [round(float(v), 8) for v in sorted(s[y_cal if c == "true" else ~y_cal])]
                          for c in ("true", "false")}}
    ann = pd.DataFrame({"record_id": [f"o/location/{t}" for t in t_test], "t_utc": t_test,
                        "set": pd.Series(on.sets, dtype=object),
                        "eps_json": [json.dumps(e, sort_keys=True) for e in on.eps_rows],
                        "qhat_json": [_qjson(q) for q in on.q_rows],
                        "p_hat": p_test.astype(np.float32),
                        "true_value": [None if v is None else ("true" if v else "false") for v in y_test]})
    return ann, cal


def test_build_script_reproduces_stored_sets_for_reference_tag():
    m = _load_build_script()
    ann, cal = _synthetic_owner()
    spec = m.parse_tag("e01_delay60_goff")
    res, qj, ej, y, t, gamma = m.build_owner(spec, "o", "Europe/Rome", ann, cal, EPS, 20261106, None, "B")
    # the stored p_hat is float32 and the calibration scores are rounded to 8 digits, as on the lab machine:
    # sets and eps_json reproduce exactly, qhat_json only up to that rounding
    strict = m.reproduction_check("o", ann, res, qj, ej)
    assert len(strict) == 1 and "qhat_json" in strict[0]
    notes = []
    assert m.reproduction_check("o", ann, res, qj, ej, qhat_tol=1e-8, notes=notes) == []
    assert len(notes) == 1
    row = m.evidence_row(spec, "o", "Europe/Rome", res, y, t, EPS["true"], gamma, None, 0, "B")
    assert set(row) == set(m.EVIDENCE_COLS)
    assert row["bound_ok"] and row["guard_records"] == 0


def test_build_script_tags():
    m = _load_build_script()
    assert len(m.E01_TAGS) == 10
    assert m.parse_tag("e01_eod_g60")["guard_d"] == 60
    assert m.parse_tag("e01_none_goff")["guard_d"] is None
    assert m.parse_tag("e09_best_post")["variant"] == "post"
    assert m.parse_tag("e01_eod_g60")["guard_mode"] == "B"
    assert m.parse_tag("e01_eod_g60a")["guard_mode"] == "A" and m.parse_tag("e01_eod_g60a")["guard_d"] == 60
    assert len(m.E01_TAGS_A) == 5
    with pytest.raises(SystemExit):
        m.parse_tag("aci")
