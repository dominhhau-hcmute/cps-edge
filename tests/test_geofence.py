"""M6.9 geofence (spec 04 §M6.9 tests): synthetic inside / outside / on-the-edge points give the three kinds of
set; no point gives the full domain; the geofence is learned on train nights only; GEOFENCE-CP quantiles."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from cpsedge.predsvc.geofence import (
    conformal_q,
    geo_cp_q,
    geo_cp_sets,
    geofence_sets,
    haversine_m,
    learn_geofence,
    run_owner_geofence,
)

HOME = (10.8269, 106.6509)
WORK = (10.7800, 106.6710)            # about 5.7 km away


def jitter(center, n, m, seed):
    rng = np.random.default_rng(seed)
    dlat = rng.normal(0, m / 111_000, n)
    dlon = rng.normal(0, m / (111_000 * math.cos(math.radians(center[0]))), n)
    return center[0] + dlat, center[1] + dlon


def test_haversine_scale():
    assert abs(haversine_m(HOME[0], HOME[1], WORK[0], WORK[1]) - 5700) < 300
    assert haversine_m(1.0, 2.0, 1.0, 2.0) == 0


def test_learn_geofence_on_nights():
    la, lo = jitter(HOME, 400, 15, 1)
    fa, fo = jitter(WORK, 30, 15, 2)                      # a few nights elsewhere
    lat, lon = np.r_[la, fa], np.r_[lo, fo]
    minute = np.r_[np.full(400, 120), np.full(30, 200)]
    g = learn_geofence(lat, lon, minute)
    assert g is not None and haversine_m(g.lat, g.lon, *HOME) < 15
    assert 50 <= g.r_m < 60 and g.n_cluster == 400 and g.n_night == 430
    assert "lat" not in g.summary()                       # no coordinates in reports
    day = learn_geofence(lat, lon, np.full(430, 720))     # no night points -> nothing learned
    assert day is None


def test_three_kinds_of_set_and_no_point():
    r, a = 100.0, 50.0
    assert geofence_sets(np.array([40.0, 200.0, 120.0, np.nan]), a, r) == \
        [["true"], ["false"], ["true", "false"], ["true", "false"]]
    assert geofence_sets(np.array([50.0, 150.0]), a, r) == [["true"], ["true", "false"]]   # d+a<=r ; d-a>r strict


def test_geofence_cp_quantiles_and_sets():
    assert conformal_q(np.arange(1, 99), 0.01) == math.inf           # n=98: k = ceil(99*0.99) = 99 > 98 -> +inf
    assert conformal_q(np.arange(1, 101), 0.05) == 96.0
    d = np.r_[np.linspace(0, 80, 200), np.linspace(500, 5000, 200)]
    y = np.r_[np.ones(200, bool), np.zeros(200, bool)]
    q = geo_cp_q(d, y, {"true": 0.01, "false": 0.05})
    assert 79 <= q["true"] <= 80.0 and q["false"] <= -500
    assert geo_cp_sets(np.array([10.0, 3000.0, 300.0, np.nan]), q) == \
        [["true"], ["false"], ["true", "false"], ["true", "false"]]


def _owner_frames(days=10):
    t0 = 1_793_000_000 - (1_793_000_000 % 86400) - 7 * 3600     # local midnight in UTC+7
    t = t0 + 60 * np.arange(days * 1440)
    minute = (np.arange(days * 1440)) % 1440
    date = pd.to_datetime(t + 7 * 3600, unit="s").strftime("%Y-%m-%d")
    home = (minute < 8 * 60) | (minute >= 18 * 60)
    la_h, lo_h = jitter(HOME, len(t), 15, 3)
    la_w, lo_w = jitter(WORK, len(t), 15, 4)
    lat, lon = np.where(home, la_h, la_w), np.where(home, lo_h, lo_w)
    lat[::17] = np.nan                                        # some minutes without a fix
    truth = pd.DataFrame({"t_utc": t.astype(np.int64), "date_local": date, "minute_local": minute,
                          "label_atHome": pd.array(home, dtype="boolean")})
    coords = pd.DataFrame({"t_utc": t.astype(np.int64), "lat": lat, "lon": lon})
    return truth, coords


def test_run_owner_geofence_end_to_end():
    truth, coords = _owner_frames()
    res = run_owner_geofence("es_test0001", truth, coords, "atHome", {"true": 0.01, "false": 0.05},
                             {"parts": [0.5, 0.25, 0.25], "day_boundaries_if_days_ge": 4, "buffer_min": 30}, 50.0)
    assert set(res.annotations) == {"geofence_a50", "mondrian_geo"}
    g = res.annotations["geofence_a50"]
    assert list(g.columns) == ["record_id", "t_utc", "attr", "set", "method", "eps_json", "qhat_json",
                               "model_version", "p_hat", "true_value"]
    assert g["record_id"].iloc[0].startswith("es_test0001/location/")
    cov = {c["method"]: c for c in res.coverage}
    assert cov["geofence_a50"]["coverage"] > 0.99 and cov["mondrian_geo"]["coverage"] > 0.95
    assert abs(cov["geofence_a50"]["frac_no_point"] - 1 / 17) < 0.01
    cal = res.calibration["mondrian_geo"]
    assert cal["geofence"]["r_m"] >= 50 and "lat" not in cal["geofence"]
    assert len(cal["cal_scores"]["true"]) == cal["n_cal"]["true"] > 0
    assert set(cal["split"]["train"]).isdisjoint(cal["split"]["test"])


def test_no_coordinates_at_all_gives_full_domain():
    truth, coords = _owner_frames()
    coords["lat"] = np.nan
    res = run_owner_geofence("es_test0002", truth, coords, "atHome", {"true": 0.01, "false": 0.05}, {}, 50.0)
    for df in res.annotations.values():
        assert all(sorted(s) == ["false", "true"] for s in df["set"])


def test_store_load_accepts_geofence_rows(tmp_path, monkeypatch):
    from pathlib import Path

    import running_example as ex

    from cpsedge.contracts import load_sources
    from cpsedge.record_store import load as L
    from cpsedge.record_store.store import RecordStore

    truth, coords = _owner_frames(6)
    res = run_owner_geofence("es_test0003", truth, coords, "atHome", {"true": 0.01, "false": 0.05}, {}, 50.0)
    sources = load_sources(Path(__file__).resolve().parents[1] / "schema" / "sources.yaml")
    for method, df in res.annotations.items():
        df = df.copy()
        df["set"] = df["set"].map(list)
        monkeypatch.setattr(L, "_read", lambda _p, df=df: df)
        st = RecordStore(tmp_path / f"{method}.sqlite", ex.SCHEMA, sources, role="device")
        n = L.load_owner(st, Path("x.parquet"), "es_test0003", {"true": 0.01, "false": 0.05})
        assert n == len(df)
