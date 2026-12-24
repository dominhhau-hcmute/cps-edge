"""THR-TUNED (spec 04 §M6.2 threshold): sets, cal π̂ recovered from cal_scores, τ choice, curve, loader."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cpsedge.predsvc.conformal import nonconformity
from cpsedge.predsvc.threshold import (
    GRID, cal_from_scores, choose_tau, curve_point, run_owner_threshold, threshold_sets)


def test_sets():
    assert threshold_sets(np.array([0.95, 0.05, 0.6, 0.4, 0.5, np.nan]), 0.9) == \
        [["true"], ["false"], ["true", "false"], ["true", "false"], ["true", "false"], ["true", "false"]]
    assert threshold_sets(np.array([0.5]), 0.5) == [["true"]]           # tie at 0.5 goes to argmax true


def test_cal_scores_round_trip():
    p = np.array([0.9, 0.2, 0.7, 0.4])
    y = np.array([True, True, False, False])
    s = nonconformity(p, y)
    pc, yc = cal_from_scores({"true": list(s[y]), "false": list(s[~y])})
    assert sorted(zip(pc.round(6), yc)) == sorted(zip(p.round(6), y))


def test_choose_smallest_tau_meeting_target():
    rng = np.random.default_rng(0)
    y = rng.random(4000) < 0.5
    p = np.clip(np.where(y, rng.normal(0.8, 0.15, 4000), rng.normal(0.2, 0.15, 4000)), 0, 1)
    curve = [curve_point(p, list(y), t) for t in GRID]
    leaks = [c["leak"] for c in curve]
    assert leaks == sorted(leaks, reverse=True)                         # higher τ, less leak
    tau, met = choose_tau(curve, 0.01)
    assert met and all(c["leak"] > 0.01 for c in curve if c["tau"] < tau)
    assert next(c for c in curve if c["tau"] == tau)["leak"] <= 0.01
    tau2, met2 = choose_tau([{"tau": 0.5, "leak": 0.2}, {"tau": 0.99, "leak": 0.05}], 0.01)
    assert (tau2, met2) == (0.99, False)


def test_run_owner_threshold_and_store_load(tmp_path, monkeypatch):
    import running_example as ex
    from cpsedge.contracts import load_sources
    from cpsedge.record_store import load as L
    from cpsedge.record_store.store import RecordStore

    t0 = 1_793_000_000 - (1_793_000_000 % 60)
    n = 300
    rng = np.random.default_rng(1)
    y = rng.random(n) < 0.6
    p = np.clip(np.where(y, rng.normal(0.85, 0.1, n), rng.normal(0.15, 0.1, n)), 0, 1).astype(np.float32)
    from cpsedge.predsvc.service import record_id
    src = pd.DataFrame({"record_id": [record_id("es_t", t0 + 60 * i) for i in range(n)],
                        "t_utc": np.arange(n, dtype=np.int64) * 60 + t0, "attr": "atHome",
                        "set": [["true"]] * n, "method": "aci", "eps_json": "{}", "qhat_json": "{}",
                        "model_version": "m6/es_t", "p_hat": p,
                        "true_value": ["true" if v else "false" for v in y]})
    yc = rng.random(500) < 0.6
    pcal = np.clip(np.where(yc, rng.normal(0.85, 0.1, 500), rng.normal(0.15, 0.1, 500)), 0, 1)
    s = nonconformity(pcal, yc)
    cal = {"cal_scores": {"true": sorted(s[yc].tolist()), "false": sorted(s[~yc].tolist())}}
    res = run_owner_threshold("es_t", src, cal, 0.01)
    c = res.calibration
    assert c["tau"] in GRID and c["conformal_guarantee"] is False and len(c["curve"]) == 2 * len(GRID)
    assert list(res.annotations.columns) == list(src.columns)
    assert (res.annotations["method"] == "threshold").all()
    with pytest.raises(ValueError):
        run_owner_threshold("es_t", src, {}, 0.01)
    # the record store accepts the rows (eps from eps_json, empty q_hat)
    df = res.annotations.copy()
    df["set"] = df["set"].map(list)
    monkeypatch.setattr(L, "_read", lambda _p: df)
    st = RecordStore(tmp_path / "thr.sqlite", ex.SCHEMA,
                     load_sources(Path(__file__).resolve().parents[1] / "schema" / "sources.yaml"), role="device")
    assert L.load_owner(st, Path("x.parquet"), "es_t", {"true": 0.01, "false": 0.05}) == n
    json.dumps(c)                                                       # the calibration file is valid JSON
