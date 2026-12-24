"""RQ6 phone M6: reference ACI = online_sets, replay file round trip, export with a stand-in converter.
The real skl2onnx / onnxruntime path runs on the lab machine (test skipped when they are missing)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cpsedge.predsvc import onnx_export as ox
from cpsedge.predsvc.online import online_sets


def test_reference_aci_equals_online_sets():
    rng = np.random.default_rng(1)
    n = 900
    t = np.arange(n) * 60 + 1_700_000_000
    y = rng.integers(-1, 2, n)
    p = np.clip(rng.beta(2, 2, n), 0, 1)
    p_cal = rng.beta(2, 2, 400)
    y_cal = rng.random(400) < 0.5
    s = np.where(y_cal, 1 - p_cal, p_cal)
    cal_t, cal_f = np.sort(s[y_cal]), np.sort(s[~y_cal])
    eps = {"true": 0.01, "false": 0.05}
    ref = online_sets("aci", p, t, [None if v < 0 else bool(v) for v in y], p_cal, y_cal, t[:400] - 10**6, eps,
                      gamma=0.005, label_delay_s=3600)
    want = ["T" if s_ == ["true"] else "F" if s_ == ["false"] else "B" for s_ in ref.sets]
    got = ox.aci_replay(p, t, y, cal_t, cal_f, 0.01, 0.05, 0.005, 3600)
    assert got == want


def test_replay_round_trip(tmp_path):
    X = np.array([[1.0, np.nan], [0.5, 2.0], [np.nan, np.nan]], dtype=np.float64)
    ox.write_replay(tmp_path / "r.bin", X, np.array([1, 0, -1]), np.array([100, 160, 280]),
                    np.array([0.9, 0.2, 0.5]))
    r = ox.read_replay(tmp_path / "r.bin")
    assert r["X"].shape == (3, 2) and np.isnan(r["X"][0, 1]) and r["X"][1, 1] == 2.0
    assert r["y"].tolist() == [1, 0, -1] and r["t"].tolist() == [0, 60, 180]
    assert r["p"].tolist() == pytest.approx([0.9, 0.2, 0.5], abs=1e-7)
    assert (tmp_path / "r.bin").stat().st_size == 16 + 3 * 2 * 8 + 3 + 3 * 4 + 3 * 4


def _owner_frames(seed=0, days=8):
    rng = np.random.default_rng(seed)
    t0 = int(pd.Timestamp("2026-10-31 00:00", tz="Asia/Ho_Chi_Minh").timestamp())
    n = days * 720
    t = t0 + np.arange(n) * 120
    minute = ((t - t0) // 60) % 1440
    home = (minute < 8 * 60) | (minute >= 18 * 60)
    local = pd.to_datetime(t, unit="s", utc=True).tz_convert("Asia/Ho_Chi_Minh")
    truth = pd.DataFrame({"t_utc": t, "date_local": local.strftime("%Y-%m-%d"), "minute_local": minute,
                          "label_atHome": pd.array(np.where(rng.random(n) < 0.05, None, home), dtype="boolean")})
    a = home + rng.normal(0, 0.6, n)
    a[rng.random(n) < 0.1] = np.nan                     # missing values reach the model and the replay
    feats = pd.DataFrame({"t_utc": t, "f_a": a, "f_b": rng.normal(0, 1, n)})
    return truth, feats


def test_export_with_stand_in_converter(tmp_path, monkeypatch):
    truth, feats = _owner_frames()
    frames = {"truth": truth, "features": feats}
    from cpsedge.predsvc import runner
    monkeypatch.setattr(runner, "_read", lambda p: frames["truth" if "truth" in str(p) else "features"])
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / "configs").mkdir()
    shutil.copy(repo / "configs" / "common.yaml", tmp_path / "configs" / "common.yaml")
    monkeypatch.chdir(tmp_path)

    keep = {}

    def to_bytes(est, nf):                              # stand-in: remember the estimator
        keep["est"] = est
        return b"fake-onnx-" + str(nf).encode()

    def p_fn(mb, X, ti):                                # stand-in for ONNX Runtime: the exported trees
        return ox.nodes_p_true(ox.hgb_nodes(keep["est"]), X).astype(np.float32)

    rep = ox.export_owner("es_x", tmp_path / "out", data_root=tmp_path, model_kind="hgb",
                          to_bytes=to_bytes, p_onnx_fn=p_fn)
    assert rep.ok and rep.max_abs_diff < 1e-6 and rep.sets_differ_vs_sklearn == 0 and rep.rows_with_nan > 0
    meta = json.loads((tmp_path / "out" / "m6_meta.json").read_text())
    r = ox.read_replay(tmp_path / "out" / "m6_replay.bin")
    assert meta["n_rows"] == len(r["y"]) == rep.n_test and meta["n_features"] == r["X"].shape[1]
    again = ox.aci_replay(r["p"].astype(np.float64), r["t"], r["y"], meta["cal_scores"]["true"],
                          meta["cal_scores"]["false"], meta["eps"]["true"], meta["eps"]["false"], meta["gamma"],
                          meta["label_delay_s"])
    assert ox.sets_sha256(again) == meta["expected_sets_sha256"]   # what the phone must reproduce


def test_real_onnx_parity(tmp_path, monkeypatch):
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    truth, feats = _owner_frames(3)
    from cpsedge.predsvc import runner
    monkeypatch.setattr(runner, "_read", lambda p: truth if "truth" in str(p) else feats)
    repo = Path(__file__).resolve().parents[1]
    (tmp_path / "configs").mkdir()
    shutil.copy(repo / "configs" / "common.yaml", tmp_path / "configs" / "common.yaml")
    monkeypatch.chdir(tmp_path)
    rep = ox.export_owner("es_y", tmp_path / "out", data_root=tmp_path, model_kind="hgb")
    assert rep.max_abs_diff <= 1e-5, rep
    assert rep.sets_differ_vs_sklearn == 0, rep


def test_hgb_nodes_reproduce_sklearn_exactly():
    from sklearn.ensemble import HistGradientBoostingClassifier
    rng = np.random.default_rng(5)
    X = rng.normal(size=(800, 6))
    X[rng.random(X.shape) < 0.15] = np.nan
    y = (np.nan_to_num(X[:, 0]) + 0.5 * np.nan_to_num(X[:, 3], nan=1.0) + rng.normal(0, .5, 800)) > 0.2
    est = HistGradientBoostingClassifier(max_iter=40, random_state=0).fit(X, y)
    nd = ox.hgb_nodes(est)
    assert all(type(v) is int for k in ("treeids", "nodeids", "featureids", "true", "false", "missing")
               for v in nd[k])                                          # no numpy scalars in the attributes
    p_ref = ox.nodes_p_true(nd, X)
    p_sk = est.predict_proba(X)[:, list(est.classes_).index(True)]
    assert np.max(np.abs(p_ref - p_sk)) < 1e-12


def test_real_onnx_runtime_matches(tmp_path):
    pytest.importorskip("onnx")
    pytest.importorskip("onnxruntime")
    from sklearn.ensemble import HistGradientBoostingClassifier
    rng = np.random.default_rng(6)
    X = rng.normal(size=(500, 4))
    X[rng.random(X.shape) < 0.2] = np.nan
    y = np.nan_to_num(X[:, 1], nan=0.3) > 0
    est = HistGradientBoostingClassifier(max_iter=30, random_state=0).fit(X, y)
    mb = ox.to_onnx_bytes(est, 4)
    p = ox.onnx_p_true(mb, X, list(est.classes_).index(True))
    assert np.max(np.abs(p - est.predict_proba(X)[:, 1])) < 1e-6
