"""RQ2 harness: statistics and an end-to-end run on synthetic owners."""
from __future__ import annotations

import json
import math

import numpy as np
import pandas as pd
import pytest

from cpsedge.harness import rq2


def test_kupiec_and_christoffersen():
    assert rq2.kupiec(1000, 10, 0.01) == pytest.approx(1.0)
    assert rq2.kupiec(1000, 60, 0.01) < 1e-6
    assert rq2.kupiec(0, 0, 0.01) is None
    assert 0.0 < rq2.kupiec(1000, 0, 0.01) < 0.01          # no miss at all is also unlikely at eps 0.01
    t = np.arange(400) * 60
    scattered = [i % 20 != 0 for i in range(400)]
    clustered = [not (100 <= i < 120) for i in range(400)]
    assert rq2.christoffersen(scattered, t) > 0.05
    assert rq2.christoffersen(clustered, t) < 1e-6
    assert rq2.christoffersen([True] * 50, np.arange(50) * 60) is None


def test_runs_and_holm():
    t = np.array([0, 60, 120, 180, 600, 660, 720])
    assert rq2._runs_exact([False, False, True, False, False, False, True], t) == [2, 1, 2]  # the 180 -> 600 gap breaks a run
    assert rq2.holm([0.01, 0.04, None, 0.03]) == [0.03, 0.06, None, 0.06]


try:
    import pyarrow  # noqa: F401
    HAVE_PA = True
except ImportError:                       # sandbox without pyarrow: same files as pickles
    HAVE_PA = False


def _save(df, path):
    df.to_parquet(path) if HAVE_PA else df.to_pickle(path)


def _owner(root, name, days, seed):
    rng = np.random.default_rng(seed)
    t0 = int(pd.Timestamp("2026-10-31 00:00", tz="Asia/Ho_Chi_Minh").timestamp())
    n = days * 1440 // 2                             # one row every 2 minutes, like ExtraSensory gaps
    t = t0 + np.arange(n) * 120
    minute = ((t - t0) // 60) % 1440
    home = (minute < 8 * 60) | (minute >= 18 * 60)
    meet = (~home) & (minute % 240 < 40)
    x = home.astype(float) + rng.normal(0, 0.6, n)
    local = pd.to_datetime(t, unit="s", utc=True).tz_convert("Asia/Ho_Chi_Minh")
    truth = pd.DataFrame({"t_utc": t, "date_local": local.strftime("%Y-%m-%d"), "minute_local": minute,
                          "label_atHome": pd.array(home, dtype="boolean"),
                          "label_inMeeting": pd.array(meet, dtype="boolean")})
    feats = pd.DataFrame({"t_utc": t, "f_a": x, "f_b": rng.normal(0, 1, n), "f_c": meet + rng.normal(0, .5, n)})
    lat = np.where(home, 10.77 + rng.normal(0, 2e-4, n), 10.80 + rng.normal(0, 2e-3, n))
    coords = pd.DataFrame({"t_utc": t, "lat": lat, "lon": np.full(n, 106.70)})
    d = root / "truth" / "extrasensory"
    d.mkdir(parents=True, exist_ok=True)
    f = root / "features" / "extrasensory"
    f.mkdir(parents=True, exist_ok=True)
    _save(truth, d / f"{name}.parquet")
    _save(feats, f / f"{name}.parquet")
    _save(coords, f / f"{name}.coords.parquet")


def test_end_to_end(tmp_path, monkeypatch):
    root = tmp_path / "data"
    owners = [f"es_{i:02d}" for i in range(6)]
    for i, o in enumerate(owners):
        _owner(root, o, 8 if i else 3, i)            # es_00 has 3 days: split_fallback = 1
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "owners.txt").write_text("\n".join(owners) + "\n")
    (tmp_path / "configs" / "rq2.yaml").write_text(f"""rq: rq2
stage: test
owners_file: configs/owners.txt
model: hgb
methods: [marginal, mondrian, mondrian_geo, aci, rolling]
scenarios: [chrono, early, xuser]
attributes: [atHome, inMeeting]
eps_true: [0.01, 0.05]
xuser_folds: 3
bootstrap: {{resamples: 200}}
data_root: {root.as_posix()}
out_dir: {(tmp_path / 'out').as_posix()}
""")
    import shutil
    from pathlib import Path
    shutil.copy(Path(__file__).resolve().parents[1] / "configs" / "common.yaml", tmp_path / "configs" / "common.yaml")
    monkeypatch.chdir(tmp_path)
    if not HAVE_PA:
        monkeypatch.setattr(rq2, "_read", pd.read_pickle)
    cfg = rq2.load_rq2_config("configs/rq2.yaml")
    res = rq2.run_rq2(cfg, jobs=1, log=lambda *_: None)
    assert res["errors"] == {}
    cov = pd.read_csv(tmp_path / "out" / "coverage.csv", dtype={"class": str})
    assert set(cov["scenario"]) == {"chrono", "early", "xuser"}
    assert set(cov["method"]) == {"marginal", "mondrian", "mondrian_geo", "aci", "rolling"}
    assert not ((cov["method"] == "mondrian_geo") & ((cov["attr"] == "inMeeting") | (cov["scenario"] == "xuser"))).any()
    assert set(cov.loc[(cov["owner"] == "es_00") & (cov["scenario"] != "xuser"), "split_fallback"]) == {1}
    assert cov.groupby(["scenario"])["owner"].nunique().to_dict() == {"chrono": 6, "early": 6, "xuser": 6}
    prot = cov[(cov["class"] == "true") & (cov["attr"] == "atHome") & (cov["method"] == "mondrian")]
    assert prot["coverage"].median() > 0.9
    bt = pd.read_csv(tmp_path / "out" / "backtests.csv")
    assert {"kupiec_p_holm", "christoffersen_p_holm"} <= set(bt.columns)
    assert (bt["kupiec_p_holm"].dropna() >= bt["kupiec_p"].dropna().loc[bt["kupiec_p_holm"].dropna().index]).all()
    s = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert s["H2"]["cell"] == rq2.PRIMARY and isinstance(s["H2"]["refuted"], bool)
    assert set(s["folds"]) == set(owners)
    meet = pd.read_csv(tmp_path / "out" / "meeting.csv")
    assert len(meet) == 6 and "eligible" in meet.columns
    g = next(x for x in s["groups"] if x["attr"] == "atHome" and x["scenario"] == "chrono" and x["method"] == "aci"
             and x["eps_true"] == 0.01)
    lo, hi = g["median_ci95"]
    assert lo is None or (lo <= g["median_coverage"] <= hi and not math.isnan(lo))
