"""Tests for M6 step 1 (spec 04 §M6.2-M6.8, 09 §9.1 conformal rows, 09 §9.2 row M6)."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

from cpsedge.predsvc import (
    binomial_ci,
    calibrate,
    conformal_rank,
    nonconformity,
    predict_set,
    predict_sets,
    quantile_threshold,
    run_owner,
)

EPS = {"true": 0.01, "false": 0.05}
SPLIT = {"parts": [0.5, 0.25, 0.25], "day_boundaries_if_days_ge": 4, "buffer_min": 30}


# --------------------------------------------------------------------------
# Spec answers (09 §9.1)
# --------------------------------------------------------------------------
def test_conformal_ranks():
    assert conformal_rank(399, 0.01) == 396
    assert conformal_rank(1599, 0.05) == 1520
    assert conformal_rank(50, 0.01) == 51


def test_k_greater_than_n_gives_infinity():
    q, k = quantile_threshold(np.linspace(0, 1, 50), 0.01)
    assert k == 51 and math.isinf(q)
    # the class is then always in the set
    cal = calibrate(np.full(60, 0.9), np.array([True] * 50 + [False] * 10), "mondrian", EPS)
    assert math.isinf(cal.q_hat["true"])
    assert all("true" in s for s in predict_sets(np.array([0.0, 0.5, 1.0]), cal))


def test_prediction_sets_of_the_running_example():
    q = {"true": 0.93, "false": 0.80}
    def ps(p_home):
        return predict_set({"true": p_home, "false": 1 - p_home}, q)
    assert [ps(p) for p in (0.03, 0.40, 0.95, 0.06, 0.08, 0.81)] == [
        ["false"], ["true", "false"], ["true"], ["false"], ["true", "false"], ["true"]]


def test_vectorised_sets_equal_reference():
    from cpsedge.predsvc.conformal import Calibration
    cal = Calibration("mondrian", EPS, {}, {}, {"true": 0.93, "false": 0.80})
    p = np.linspace(0, 1, 101)
    assert predict_sets(p, cal) == [predict_set({"true": x, "false": 1 - x}, cal.q_hat) for x in p]


def test_empty_set_becomes_full_domain():
    from cpsedge.predsvc.conformal import Calibration
    cal = Calibration("mondrian", EPS, {}, {}, {"true": 0.1, "false": 0.1})
    assert predict_sets(np.array([0.5]), cal) == [["true", "false"]]


def test_nonconformity():
    assert nonconformity(np.array([0.9, 0.9]), np.array([True, False])).tolist() == pytest.approx([0.1, 0.9])


def test_marginal_uses_one_threshold():
    rng = np.random.default_rng(1)
    p, y = rng.random(500), rng.random(500) < 0.3
    cal = calibrate(p, y, "marginal", EPS)
    assert cal.q_hat["true"] == cal.q_hat["false"] and cal.eps == {"true": 0.01, "false": 0.01}


def test_argmax_sets():
    cal = calibrate(np.array([]), np.array([], bool), "argmax", {})
    assert predict_sets(np.array([0.2, 0.5, 0.7]), cal) == [["false"], ["false"], ["true"]]


def test_unknown_method_rejected():
    with pytest.raises(ValueError):
        calibrate(np.array([0.5]), np.array([True]), "aci", EPS)


def test_binomial_ci():
    lo, hi = binomial_ci(99, 100)
    assert lo < 0.99 < hi
    assert binomial_ci(0, 0) == (None, None)


# --------------------------------------------------------------------------
# Owner pipeline on synthetic exchangeable data
# --------------------------------------------------------------------------
def synthetic_owner(n_days=8, per_day=900, seed=0, home_rate=0.35, signal=1.5):
    """Rows of one owner: features with signal about atHome; i.i.d. across time (exchangeable)."""
    rng = np.random.default_rng(seed)
    n = n_days * per_day
    t0 = int(pd.Timestamp("2026-11-02T00:00:00Z").timestamp())
    t = np.array([t0 + d * 86400 + 60 * i for d in range(n_days) for i in range(per_day)], dtype=np.int64)
    dates = [f"2026-11-{2 + d:02d}" for d in range(n_days) for _ in range(per_day)]
    y = rng.random(n) < home_rate
    f0 = rng.normal(signal * y, 1.0)
    f1 = rng.normal(0, 1, n)
    f1[rng.random(n) < 0.1] = np.nan
    lab = pd.array([None if m else bool(v) for v, m in zip(y, rng.random(n) < 0.05)], dtype="boolean")
    truth = pd.DataFrame({"t_utc": t, "date_local": dates, "weekday": 1, "minute_local": 0,
                          "label_atHome": lab, "label_source": "self_report"})
    feats = pd.DataFrame({"t_utc": t, "f_0": f0.astype(np.float32), "f_1": f1.astype(np.float32),
                          "mask_0": np.isnan(f1)})
    return truth, feats


def test_run_owner_outputs_and_split():
    truth, feats = synthetic_owner()
    r = run_owner("es_test0001", truth, feats, "atHome", "mondrian", EPS, SPLIT)
    a = r.annotations
    assert list(a.columns) == ["record_id", "t_utc", "attr", "set", "method", "eps_json", "qhat_json",
                               "model_version", "p_hat", "true_value"]
    # annotations only for the test part, ordered by time
    assert len(a) == r.split.mask("test").sum() and a.t_utc.is_monotonic_increasing
    assert a.record_id.iloc[0].startswith("es_test0001/location/2026-11-")
    assert set(map(tuple, a.set)) <= {("true",), ("false",), ("true", "false")}
    cj = r.calibration_json
    assert cj["n_c"]["true"] == int(((truth.label_atHome == True) & r.split.mask("cal")).sum())  # noqa: E712
    assert cj["split"]["train"] < cj["split"]["cal"] < cj["split"]["test"]
    assert cj["k_c"]["true"] == conformal_rank(cj["n_c"]["true"], 0.01)


def test_coverage_on_exchangeable_data():
    """Spec M6.8: per-class coverage within the binomial 95% interval of 1 - eps_c (averaged over owners)."""
    cov_t, n_t, cov_f, n_f = 0, 0, 0, 0
    for seed in range(6):
        truth, feats = synthetic_owner(seed=seed)
        r = run_owner(f"es_s{seed}", truth, feats, "atHome", "mondrian", EPS, SPLIT)
        ct, cf = r.coverage
        cov_t, n_t = cov_t + ct["covered"], n_t + ct["n_test"]
        cov_f, n_f = cov_f + cf["covered"], n_f + cf["n_test"]
    _, hi_t = binomial_ci(cov_t, n_t, 0.99)
    _, hi_f = binomial_ci(cov_f, n_f, 0.99)
    assert hi_t >= 0.99, (cov_t, n_t)          # not significantly below 1 - eps_true
    assert hi_f >= 0.95, (cov_f, n_f)          # not significantly below 1 - eps_false
    assert cov_f / n_f <= 0.99                  # and the false class is not trivially always covered


def test_test_labels_never_change_the_sets():
    """Labels of the test part may be wrong or missing: sets, thresholds, model are identical."""
    truth, feats = synthetic_owner()
    r1 = run_owner("es_x", truth, feats, "atHome", "mondrian", EPS, SPLIT)
    t2 = truth.copy()
    test = r1.split.mask("test")
    t2.loc[test, "label_atHome"] = pd.array([None] * int(test.sum()), dtype="boolean")
    r2 = run_owner("es_x", t2, feats, "atHome", "mondrian", EPS, SPLIT)
    assert r1.annotations["set"].tolist() == r2.annotations["set"].tolist()
    assert r1.calibration.q_hat == r2.calibration.q_hat


def test_rerun_is_identical():
    truth, feats = synthetic_owner(seed=3)
    a = run_owner("es_y", truth, feats, "atHome", "mondrian", EPS, SPLIT).annotations
    b = run_owner("es_y", truth, feats, "atHome", "mondrian", EPS, SPLIT).annotations
    pd.testing.assert_frame_equal(a, b)


def test_single_class_training_gives_constant_model():
    truth, feats = synthetic_owner()
    truth["label_atHome"] = pd.array([False] * len(truth), dtype="boolean")
    truth.loc[truth.index[-10:], "label_atHome"] = True
    r = run_owner("es_z", truth, feats, "atHome", "mondrian", EPS, SPLIT)
    assert r.model.kind == "constant"


def test_all_nan_constant_and_inf_columns_are_handled():
    """Real ExtraSensory owners have whole sensor groups missing in train (HGB binner fails on them)."""
    truth, feats = synthetic_owner()
    feats["f_2"] = np.float32(np.nan)          # all NaN (e.g. no watch)
    feats["f_3"] = np.float32(1.0)             # constant
    feats["f_4"] = np.float32(np.inf)          # inf only -> NaN
    feats = feats[["t_utc", "f_0", "f_1", "f_2", "f_3", "f_4", "mask_0"]]
    for kind in ("hgb", "logreg"):
        r = run_owner("es_nan", truth, feats, "atHome", "mondrian", EPS, SPLIT, model_kind=kind)
        assert r.model.columns.tolist() == [0, 1, 5]     # f_0, f_1, mask_0
        assert r.coverage[0]["n_test"] > 0


def test_empty_test_part_is_not_an_error():
    """Test days holding less than the 30-minute buffer leave 0 test rows."""
    truth, feats = synthetic_owner(n_days=4, per_day=300)
    last = truth.date_local == truth.date_local.max()
    keep = ~last | (truth.groupby("date_local").cumcount() < 10)        # last day: 10 minutes only
    truth, feats = truth[keep].reset_index(drop=True), feats[keep].reset_index(drop=True)
    r = run_owner("es_short", truth, feats, "atHome", "mondrian", EPS, SPLIT)
    assert len(r.annotations) == 0 and all(c["n_test"] == 0 for c in r.coverage)
    assert r.annotations["set"].dtype == object


def test_empty_annotations_write(tmp_path):
    pytest.importorskip("pyarrow")
    from cpsedge.predsvc.runner import _write_annotations
    truth, feats = synthetic_owner(n_days=4, per_day=300)
    last = truth.date_local == truth.date_local.max()
    keep = ~last | (truth.groupby("date_local").cumcount() < 10)
    r = run_owner("es_short", truth[keep].reset_index(drop=True), feats[keep].reset_index(drop=True),
                  "atHome", "mondrian", EPS, SPLIT)
    _write_annotations(r.annotations, tmp_path / "empty.parquet")


def test_rows_must_match():
    truth, feats = synthetic_owner()
    with pytest.raises(ValueError):
        run_owner("es_z", truth.iloc[1:], feats, "atHome", "mondrian", EPS, SPLIT)


def test_annotations_parquet_schema(tmp_path):
    pytest.importorskip("pyarrow")
    from cpsedge.predsvc.runner import _write_annotations
    truth, feats = synthetic_owner(n_days=4, per_day=300)
    r = run_owner("es_w", truth, feats, "atHome", "mondrian", EPS, SPLIT)
    _write_annotations(r.annotations, tmp_path / "a.parquet")
    import pyarrow.parquet as pq
    back = pq.read_table(tmp_path / "a.parquet").to_pandas()
    assert back["set"].map(list).tolist() == r.annotations["set"].tolist()


# --------------------------------------------------------------------------
# hgb_select: model chosen inside the train part only (R09, PREREG D2)
# --------------------------------------------------------------------------
def test_inner_split_uses_last_train_day_and_buffer():
    from cpsedge.predsvc import inner_split
    t0 = int(pd.Timestamp("2026-11-02T00:00:00Z").timestamp())
    t = np.array([t0 + d * 86400 + 60 * i for d in range(3) for i in range(120)], dtype=np.int64)
    d = np.array([f"2026-11-0{2 + k}" for k in range(3) for _ in range(120)])
    fit, val, how = inner_split(t, d, buffer_min=30)
    assert "2026-11-04" in how
    assert fit.sum() == 240 and val.sum() == 90 and not (fit & val).any()
    fit1, val1, how1 = inner_split(t[:120], d[:120], buffer_min=0)
    assert "only train day" in how1 and fit1.sum() + val1.sum() == 120


def test_select_records_grid_and_picks_minimum():
    truth, feats = synthetic_owner(seed=5)
    r = run_owner("es_sel", truth, feats, "atHome", "mondrian", EPS, SPLIT, model_kind="hgb_select")
    sel = r.calibration_json["model_selection"]
    assert sel["validated"] and len(sel["grid"]) == 5
    best = min(sel["grid"], key=lambda g: g["logloss"])
    assert sel["chosen"] == best["name"]
    assert "select-" in r.model.version


def test_select_never_looks_at_calibration_or_test():
    """Changing labels and features of the cal and test parts leaves the selection unchanged."""
    truth, feats = synthetic_owner(seed=6)
    r1 = run_owner("es_sel", truth, feats, "atHome", "mondrian", EPS, SPLIT, model_kind="hgb_select")
    outside = ~r1.split.mask("train")
    t2, f2 = truth.copy(), feats.copy()
    t2.loc[outside, "label_atHome"] = pd.array([True] * int(outside.sum()), dtype="boolean")
    f2.loc[outside, "f_0"] = np.float32(0.0)
    r2 = run_owner("es_sel", t2, f2, "atHome", "mondrian", EPS, SPLIT, model_kind="hgb_select")
    assert r1.calibration_json["model_selection"] == r2.calibration_json["model_selection"]


def test_select_is_deterministic():
    truth, feats = synthetic_owner(seed=7)
    a = run_owner("es_sel", truth, feats, "atHome", "mondrian", EPS, SPLIT, model_kind="hgb_select")
    b = run_owner("es_sel", truth, feats, "atHome", "mondrian", EPS, SPLIT, model_kind="hgb_select")
    assert a.calibration_json["model_selection"] == b.calibration_json["model_selection"]
    pd.testing.assert_frame_equal(a.annotations, b.annotations)


def test_log_loss_punishes_saturated_wrong_scores():
    from cpsedge.predsvc import log_loss
    y = np.array([True, False, True, False])
    soft = log_loss(np.array([0.7, 0.3, 0.6, 0.4]), y)
    saturated_one_wrong = log_loss(np.array([1.0, 0.0, 0.0, 0.0]), y)
    assert saturated_one_wrong > soft


# --------------------------------------------------------------------------
# aci / rolling: forward only (spec 04 §M6.2, M6.8 test_forward_only)
# --------------------------------------------------------------------------
from cpsedge.predsvc.online import online_sets  # noqa: E402


def _online_case(n_cal=600, n_test=2000, shift=0.0, seed=0):
    rng = np.random.default_rng(seed)
    y_cal = rng.random(n_cal) < 0.4
    p_cal = np.clip(rng.normal(np.where(y_cal, 0.75, 0.25), 0.15), 0, 1)
    y_test = rng.random(n_test) < 0.4
    # shift: home minutes look less like home in the test period
    p_test = np.clip(rng.normal(np.where(y_test, 0.75 - shift, 0.25), 0.15), 0, 1)
    t0 = 1_793_000_000
    t_cal = t0 + 60 * np.arange(n_cal)
    t_test = t0 + 86400 + 60 * np.arange(n_test)
    return p_cal, y_cal, t_cal, p_test, [bool(v) for v in y_test], t_test


def test_aci_with_gamma_zero_equals_mondrian():
    p_cal, y_cal, t_cal, p_test, y_test, t_test = _online_case()
    on = online_sets("aci", p_test, t_test, y_test, p_cal, y_cal, t_cal, EPS, gamma=0.0)
    ref = predict_sets(p_test, calibrate(p_cal, y_cal, "mondrian", EPS))
    assert on.sets == ref


def test_forward_only_labels_never_change_earlier_sets():
    """A label of minute r can change only sets of minutes at or after t_r + delay."""
    p_cal, y_cal, t_cal, p_test, y_test, t_test = _online_case(n_test=600)
    for method in ("aci", "rolling"):
        a = online_sets(method, p_test, t_test, y_test, p_cal, y_cal, t_cal, EPS, gamma=0.01, every_h=1.0)
        r = 200
        flipped = list(y_test)
        flipped[r] = not flipped[r]
        b = online_sets(method, p_test, t_test, flipped, p_cal, y_cal, t_cal, EPS, gamma=0.01, every_h=1.0)
        cutoff = t_test[r] + 3600
        for i in range(len(t_test)):
            if t_test[i] < cutoff:
                assert a.sets[i] == b.sets[i], (method, i)


def test_aci_restores_coverage_under_shift():
    p_cal, y_cal, t_cal, p_test, y_test, t_test = _online_case(n_test=6000, shift=0.25, seed=2)
    y = np.array(y_test)
    mond = predict_sets(p_test, calibrate(p_cal, y_cal, "mondrian", EPS))
    aci = online_sets("aci", p_test, t_test, y_test, p_cal, y_cal, t_cal, EPS, gamma=0.01).sets
    cov = lambda sets: np.mean([("true" in s) for s, v in zip(sets, y) if v])  # noqa: E731
    assert cov(aci) > cov(mond) + 0.01
    assert cov(aci) >= 0.975


def test_rolling_changes_threshold_only_at_recompute_marks():
    p_cal, y_cal, t_cal, p_test, y_test, t_test = _online_case(n_test=1500, shift=0.2)
    on = online_sets("rolling", p_test, t_test, y_test, p_cal, y_cal, t_cal, EPS, every_h=6.0)
    changes = [i for i in range(1, len(on.q_rows)) if on.q_rows[i] != on.q_rows[i - 1]]
    assert changes and all((t_test[i] - t_test[0]) % (6 * 3600) == 0 for i in changes)


def test_online_methods_in_run_owner():
    truth, feats = synthetic_owner(seed=11)
    for method in ("aci", "rolling"):
        r = run_owner("es_on", truth, feats, "atHome", method, EPS, SPLIT)
        assert r.calibration_json["online"]["method"] == method
        assert (r.annotations["method"] == method).all()
        assert len(set(r.annotations["qhat_json"])) >= 1
        assert r.coverage[0]["longest_miss_run_min"] is not None


def test_longest_miss_run():
    from cpsedge.predsvc.service import longest_miss_run
    y = pd.Series(pd.array([True, True, True, False, True, True], dtype="boolean"))
    sets = [["false"], ["false"], ["true"], ["false"], ["false"], ["false"]]
    t = np.array([0, 60, 120, 180, 240, 360])        # gap between 240 and 360
    assert longest_miss_run(sets, y, t) == 2
