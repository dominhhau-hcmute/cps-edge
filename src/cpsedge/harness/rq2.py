"""RQ2: coverage of the protected class per owner under shift (spec 08 RQ2 row, spec 04 §M6.2-§M6.5).

    uv run python -m cpsedge.harness.rq2 --config configs/rq2/confirm.yaml --jobs 10

For every owner, attribute (atHome, inMeeting) and scenario, ONE score model is fitted; all calibration methods
and every eps_true of the grid are then applied to the same scores (calibration is cheap, fitting is not):

  scenario  train / calibration / test (spec 04 §M6.5)
  chrono    the M6 split: 50 % / 25 % / 25 % of the days (time quantiles below 4 days, split_fallback = 1)
  early     the first 40 % of the days (train 75 %, calibration 25 % inside), test = the remaining 60 %
  xuser     leave-one-owner-out in 5 folds by owner: train and calibration on the other folds' owners (their
            chrono train / calibration parts), test = the owner's whole trace

  method        marginal, mondrian (offline); aci, rolling (forward-only, label delay as common.yaml);
                mondrian_geo (atHome only, not xuser: the geofence is the owner's own home)

Outputs in out_dir (and a result bundle, like RQ1/RQ3):
  coverage.csv   owner x attr x scenario x method x eps_true x class: n_test, covered, coverage, full-domain share,
                 longest miss run, split_fallback, n_cal of the class
  backtests.csv  protected class (true): Kupiec POF and Christoffersen independence p-values per owner,
                 Holm across owners within (attr, scenario, method, eps_true)
  runs.csv       run lengths of consecutive misses of the protected class (count per length)
  meeting.csv    inMeeting eligibility per owner (n_cal of the true class >= 100 in chrono) and coverage
  summary.json   per group: owners, median coverage with owner-bootstrap CI, worst decile, share >= 0.95,
                 and the H2 verdict on the primary cell (atHome, chrono, aci, eps_true 0.01; paper Table 4)
Coverage is of the minutes whose TRUE class is c (the protected class is "true"); owners without such minutes in
the test part give no coverage value and are counted, not imputed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

PRIMARY = {"attr": "atHome", "scenario": "chrono", "method": "aci", "eps_true": 0.01}
H2_MEDIAN, H2_LEVEL, H2_SHARE = 0.97, 0.95, 0.75          # paper Table 4
OFFLINE = ("marginal", "mondrian")
ONLINE = ("aci", "rolling")


@dataclass
class Rq2Config:
    owners: list[str]
    attributes: list[str]
    scenarios: list[str]
    methods: list[str]
    eps_true: list[float]
    eps_false: float
    aci_gamma: float
    label_delay_min: int
    rolling_every_h: float
    split_cfg: dict
    model: str
    seed: int
    data_root: str
    dataset: str
    out_dir: str
    folds: int
    alpha: float
    resamples: int
    version: str
    stage: str
    config_path: str
    config_sha256: str
    common_path: str = "configs/common.yaml"
    owners_csv: str = "results/data/owners.csv"
    meeting_min_cal: int = 100
    extra: dict = field(default_factory=dict)


def load_rq2_config(path: str | Path, common_path: str = "configs/common.yaml",
                    owners_override: Optional[Sequence[str]] = None) -> Rq2Config:
    import yaml

    from cpsedge.contracts import config_sha256, load_common
    from cpsedge.harness import read_owner_file

    d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if d.get("rq") != "rq2":
        raise ValueError(f"{path}: rq must be rq2")
    common = load_common(common_path)
    conf = common.conformal
    eps_home = (conf.get("eps", {}).get("atHome") or {})
    return Rq2Config(
        owners=list(owners_override) if owners_override else read_owner_file(Path(d["owners_file"])),
        attributes=list(d.get("attributes", ["atHome"])), scenarios=list(d.get("scenarios", ["chrono"])),
        methods=list(d.get("methods", ["mondrian", "aci"])),
        eps_true=[float(x) for x in d.get("eps_true", [0.01])],
        eps_false=float(d.get("eps_false", eps_home.get("false", 0.05))),
        aci_gamma=float(d.get("aci_gamma", conf.get("aci_gamma", 0.005))),
        label_delay_min=int(conf.get("label_delay_min", 60)), rolling_every_h=float(d.get("rolling_every_h", 6.0)),
        split_cfg=dict(conf.get("split", {})), model=str(d.get("model", "hgb_select")), seed=int(common.seed),
        data_root=str(d.get("data_root", "data")), dataset=(d.get("datasets") or ["extrasensory"])[0],
        out_dir=str(d.get("out_dir", "results/rq2")), folds=int(d.get("xuser_folds", 5)),
        alpha=float((d.get("backtests") or {}).get("alpha", 0.05)),
        resamples=int((d.get("bootstrap") or {}).get("resamples", 2000)),
        version=common.version, stage=str(d.get("stage", "pilot")), config_path=str(path),
        config_sha256=config_sha256(path), common_path=common_path)


# ------------------------------------------------------------------------------------------ data per owner
def _read(p: Path) -> pd.DataFrame:
    import pyarrow.parquet as pq

    return pq.read_table(p).to_pandas()


def load_owner(cfg: Rq2Config, owner: str, need_coords: bool) -> dict:
    from cpsedge.predsvc.service import feature_matrix

    root = Path(cfg.data_root)
    truth = _read(root / "truth" / cfg.dataset / f"{owner}.parquet")
    feats = _read(root / "features" / cfg.dataset / f"{owner}.parquet")
    if not np.array_equal(truth["t_utc"].to_numpy(), feats["t_utc"].to_numpy()):
        raise ValueError(f"{owner}: truth and features rows differ")
    out = {"truth": truth, "X": feature_matrix(feats)}
    if need_coords:
        cp = root / "features" / cfg.dataset / f"{owner}.coords.parquet"
        c = _read(cp) if cp.exists() else pd.DataFrame({"t_utc": truth["t_utc"], "lat": np.nan, "lon": np.nan})
        if not np.array_equal(truth["t_utc"].to_numpy(), c["t_utc"].to_numpy()):
            c = truth[["t_utc"]].merge(c, on="t_utc", how="left")
        out["lat"], out["lon"] = c["lat"].to_numpy(dtype=float), c["lon"].to_numpy(dtype=float)
    return out


def labels(truth: pd.DataFrame, attr: str) -> pd.Series:
    col = f"label_{attr}"
    if col not in truth.columns:
        raise ValueError(f"truth has no {col}: add {attr} to the label map and rerun `cpsedge data prepare`")
    return truth[col].astype("boolean")


def scenario_split(cfg: Rq2Config, truth: pd.DataFrame, lab: np.ndarray, scenario: str):
    from cpsedge.datasets.split import temporal_split

    parts = tuple(cfg.split_cfg.get("parts", (0.5, 0.25, 0.25)))
    if scenario == "early":
        parts = (0.30, 0.10, 0.60)        # 40 % of the days for train + calibration (75 / 25), test the rest
    return temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(), lab, parts,
                          int(cfg.split_cfg.get("day_boundaries_if_days_ge", 4)),
                          int(cfg.split_cfg.get("buffer_min", 30)))


def fit(cfg: Rq2Config, X, y, t, date_local, tag: str, kind: Optional[str] = None):
    from cpsedge.predsvc.model import fit_model, select_and_fit

    kind = kind or cfg.model
    if kind == "hgb_select":
        return select_and_fit(X, y, t, date_local, cfg.seed, f"rq2/{tag}", int(cfg.split_cfg.get("buffer_min", 30)))
    return fit_model(X, y, kind, cfg.seed, f"rq2/{tag}")


# ------------------------------------------------------------------------------------------ sets and metrics
def method_sets(cfg: Rq2Config, method: str, eps: dict, p_cal, y_cal, t_cal, p_test, y_test, t_test,
                d_cal=None, d_test=None) -> list[list[str]]:
    from cpsedge.predsvc.conformal import calibrate, predict_sets
    from cpsedge.predsvc.geofence import geo_cp_q, geo_cp_sets
    from cpsedge.predsvc.online import online_sets

    if method in OFFLINE:
        return predict_sets(p_test, calibrate(p_cal, y_cal, method, eps))
    if method in ONLINE:
        yl = [None if v is None else bool(v) for v in y_test]
        return online_sets(method, p_test, t_test, yl, p_cal, y_cal, t_cal, dict(eps), gamma=cfg.aci_gamma,
                           label_delay_s=cfg.label_delay_min * 60, every_h=cfg.rolling_every_h).sets
    if method == "mondrian_geo":
        return geo_cp_sets(d_test, geo_cp_q(d_cal, y_cal, eps))
    raise ValueError(f"unknown method {method!r}")


def _runs_exact(hits, t, period_s: int = 60) -> list[int]:
    """Lengths of runs of consecutive misses (consecutive = labelled minutes one period apart)."""
    runs, cur, prev = [], 0, None
    for h, ti in zip(hits, t):
        ti = int(ti)
        if not h:
            if cur and prev is not None and ti - prev == period_s:
                cur += 1
            else:
                if cur:
                    runs.append(cur)
                cur = 1
        elif cur:
            runs.append(cur)
            cur = 0
        prev = ti
    if cur:
        runs.append(cur)
    return runs


def _chi2_1_sf(x: float) -> float:
    return float(math.erfc(math.sqrt(max(x, 0.0) / 2.0)))


def _xlogy(x: float, y: float) -> float:
    return 0.0 if x == 0 else x * math.log(y)


def kupiec(n: int, x: int, eps: float) -> Optional[float]:
    """Proportion-of-failures test: x misses in n trials against rate eps. p-value (chi2, 1 df)."""
    if n == 0:
        return None
    ph = x / n
    lr = -2 * (_xlogy(n - x, 1 - eps) + _xlogy(x, eps) - _xlogy(n - x, 1 - ph) - _xlogy(x, ph))
    return _chi2_1_sf(lr)


def christoffersen(hits: Sequence[bool], t: np.ndarray, period_s: int = 60) -> Optional[float]:
    """Independence of misses (Markov, 1st order) over consecutive minutes; p-value (chi2, 1 df)."""
    n = np.zeros((2, 2))
    for i in range(1, len(hits)):
        if int(t[i]) - int(t[i - 1]) != period_s:
            continue
        n[int(not hits[i - 1]), int(not hits[i])] += 1
    n00, n01, n10, n11 = n[0, 0], n[0, 1], n[1, 0], n[1, 1]
    if n.sum() == 0 or (n01 + n11) == 0 or (n00 + n10) == 0:
        return None
    p01 = n01 / (n00 + n01) if (n00 + n01) else 0.0
    p11 = n11 / (n10 + n11) if (n10 + n11) else 0.0
    p = (n01 + n11) / n.sum()
    l0 = _xlogy(n00 + n10, 1 - p) + _xlogy(n01 + n11, p)
    l1 = _xlogy(n00, 1 - p01) + _xlogy(n01, p01) + _xlogy(n10, 1 - p11) + _xlogy(n11, p11)
    return _chi2_1_sf(-2 * (l0 - l1))


def holm(p: Sequence[Optional[float]]) -> list[Optional[float]]:
    idx = [i for i, v in enumerate(p) if v is not None and not (isinstance(v, float) and math.isnan(v))]
    m = len(idx)
    order = sorted(idx, key=lambda i: p[i])
    out: list[Optional[float]] = [None] * len(p)
    run = 0.0
    for k, i in enumerate(order):
        run = max(run, min(1.0, (m - k) * p[i]))
        out[i] = run
    return out


def evaluate(key: dict, sets, y_test, t_test, eps: dict, n_cal: dict) -> tuple[list[dict], dict, list[dict]]:
    """Coverage rows (both classes), the backtest row and the miss-run rows of one cell."""
    lab = [None if v is pd.NA or v is None else bool(v) for v in y_test]
    cov_rows, runs_rows = [], []
    bt = None
    for c, val in (("true", True), ("false", False)):
        idx = [i for i, v in enumerate(lab) if v is not None and v == val]
        hits = [c in sets[i] for i in idx]
        tt = np.asarray(t_test)[idx]
        n, k = len(idx), int(sum(hits))
        rr = _runs_exact(hits, tt, 60)
        cov_rows.append({**key, "class": c, "eps": eps[c], "n_cal": n_cal.get(c), "n_test": n, "covered": k,
                         "coverage": (k / n) if n else None,
                         "frac_full_domain": (sum(len(sets[i]) == 2 for i in idx) / n) if n else None,
                         "longest_miss_run_min": max(rr) if rr else 0})
        if c == "true":
            bt = {**key, "n_test": n, "misses": n - k, "miss_rate": ((n - k) / n) if n else None,
                  "eps": eps[c], "kupiec_p": kupiec(n, n - k, eps[c]),
                  "christoffersen_p": christoffersen(hits, tt, 60)}
            for length, cnt in pd.Series(rr, dtype=int).value_counts().sort_index().items():
                runs_rows.append({**key, "class": c, "run_length_min": int(length), "count": int(cnt)})
    return cov_rows, bt, runs_rows


# ------------------------------------------------------------------------------------------ tasks
def _cells(cfg: Rq2Config, owner: str, attr: str, scenario: str, fallback: int, p_cal, y_cal, t_cal, p_test,
           y_test, t_test, d_cal=None, d_test=None, n_train: int = 0):
    cov, bts, runs = [], [], []
    for method in cfg.methods:
        if method == "mondrian_geo" and (attr != "atHome" or d_cal is None):
            continue
        for et in cfg.eps_true:
            eps = {"true": et, "false": cfg.eps_false}
            sets = method_sets(cfg, method, eps, p_cal, y_cal, t_cal, p_test, y_test, t_test, d_cal, d_test)
            key = {"owner": owner, "attr": attr, "scenario": scenario, "method": method, "eps_true": et,
                   "split_fallback": fallback, "n_train": n_train}
            yc = np.asarray(y_cal, dtype=bool)
            if method == "mondrian_geo":
                ok = np.isfinite(np.asarray(d_cal, dtype=float))
                n_cal = {"true": int((ok & yc).sum()), "false": int((ok & ~yc).sum())}
            else:
                n_cal = {"true": int(yc.sum()), "false": int((~yc).sum())}
            c, b, r = evaluate(key, sets, y_test, t_test, eps, n_cal)
            cov += c
            bts.append(b)
            runs += r
    return cov, bts, runs


def owner_task(cfg: Rq2Config, owner: str) -> dict:
    """chrono and early for one owner, every attribute."""
    from cpsedge.predsvc.geofence import learn_geofence

    t0 = time.time()
    need_geo = "mondrian_geo" in cfg.methods and "atHome" in cfg.attributes
    D = load_owner(cfg, owner, need_geo)
    truth, X = D["truth"], D["X"]
    t, dl = truth["t_utc"].to_numpy(), truth["date_local"].to_numpy()
    cov, bts, runs, skipped = [], [], [], []
    for attr in cfg.attributes:
        try:
            y = labels(truth, attr)
        except ValueError as e:              # e.g. inMeeting not prepared: atHome still runs
            skipped.append(str(e))
            continue
        lab = y.notna().to_numpy()
        for scenario in [s for s in cfg.scenarios if s != "xuser"]:
            sp = scenario_split(cfg, truth, lab, scenario)
            tr, ca, te = sp.mask("train") & lab, sp.mask("cal") & lab, sp.mask("test")
            if not te.any() or not tr.any():
                continue
            model = fit(cfg, X[tr], y[tr].to_numpy(dtype=bool), t[tr], dl[tr], f"{owner}/{attr}/{scenario}")
            p_cal, y_cal = model.p_true(X[ca]), y[ca].to_numpy(dtype=bool)
            p_test = model.p_true(X[te])
            y_test = [None if v is pd.NA else bool(v) for v in y[te]]
            d_cal = d_test = None
            if need_geo and attr == "atHome":
                g = learn_geofence(D["lat"][sp.mask("train")], D["lon"][sp.mask("train")],
                                   truth["minute_local"].to_numpy()[sp.mask("train")])
                d = g.distance(D["lat"], D["lon"]) if g is not None else np.full(len(truth), np.nan)
                d_cal, d_test = d[ca], d[te]
            c, b, r = _cells(cfg, owner, attr, scenario, int(sp.fallback), p_cal, y_cal, t[ca], p_test, y_test,
                             t[te], d_cal, d_test, int(tr.sum()))
            cov += c
            bts += b
            runs += r
    return {"owner": owner, "cov": cov, "bts": bts, "runs": runs, "skipped": skipped,
            "seconds": round(time.time() - t0, 1)}


def fold_of(owner: str, folds: int) -> int:
    return int(hashlib.sha256(owner.encode()).hexdigest(), 16) % folds


def xuser_task(cfg: Rq2Config, fold: int, attr: str) -> dict:
    """One model per fold: trained on the other folds' owners (their chrono train part), calibrated on their
    chrono calibration part; tested on the whole trace of each owner of this fold."""
    t0 = time.time()
    try:
        labels(load_owner(cfg, cfg.owners[0], False)["truth"], attr)
    except ValueError as e:
        return {"owner": f"xuser-f{fold}-{attr}", "cov": [], "bts": [], "runs": [], "skipped": [str(e)],
                "seconds": 0.0}
    test_owners = [o for o in cfg.owners if fold_of(o, cfg.folds) == fold]
    other = [o for o in cfg.owners if fold_of(o, cfg.folds) != fold]
    Xtr, ytr, Xca, yca, tca = [], [], [], [], []
    for o in other:
        D = load_owner(cfg, o, False)
        y = labels(D["truth"], attr)
        lab = y.notna().to_numpy()
        sp = scenario_split(cfg, D["truth"], lab, "chrono")
        tr, ca = sp.mask("train") & lab, sp.mask("cal") & lab
        Xtr.append(D["X"][tr]); ytr.append(y[tr].to_numpy(dtype=bool))
        Xca.append(D["X"][ca]); yca.append(y[ca].to_numpy(dtype=bool))
        tca.append(D["truth"]["t_utc"].to_numpy()[ca])
    model = fit(cfg, np.vstack(Xtr), np.concatenate(ytr), None, None, f"xuser/f{fold}/{attr}", kind="hgb")
    p_cal, y_cal = model.p_true(np.vstack(Xca)), np.concatenate(yca)
    cov, bts, runs = [], [], []
    for o in test_owners:
        D = load_owner(cfg, o, False)
        y = labels(D["truth"], attr)
        t = D["truth"]["t_utc"].to_numpy()
        # other owners' calibration times are on other days: place them just before this trace (rolling uses
        # their order only), so no calibration minute looks "newer" than a test minute
        tc = np.concatenate(tca)
        tc = (t[0] - 60 - (tc.max() - tc)) if len(tc) else tc
        c, b, r = _cells(cfg, o, attr, "xuser", 0, p_cal, y_cal, tc, model.p_true(D["X"]),
                         [None if v is pd.NA else bool(v) for v in y], t, n_train=int(sum(len(a) for a in ytr)))
        cov += c
        bts += b
        runs += r
    return {"owner": f"xuser-f{fold}-{attr}", "cov": cov, "bts": bts, "runs": runs,
            "seconds": round(time.time() - t0, 1)}


# ------------------------------------------------------------------------------------------ aggregation
def boot_median(x: np.ndarray, resamples: int, seed: int) -> tuple[Optional[float], Optional[float]]:
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    if len(x) < 2:
        return (None, None)
    rng = np.random.default_rng(seed)
    meds = np.median(rng.choice(x, size=(resamples, len(x)), replace=True), axis=1)
    return float(np.quantile(meds, 0.025)), float(np.quantile(meds, 0.975))


def summarize(cfg: Rq2Config, cov: pd.DataFrame, bt: pd.DataFrame) -> dict:
    groups = []
    keys = ["attr", "scenario", "method", "eps_true"]
    pt = cov[cov["class"] == "true"]
    for k, g in pt.groupby(keys, sort=True):
        x = g["coverage"].dropna().to_numpy(dtype=float)
        b = bt[(bt[keys] == pd.Series(dict(zip(keys, k)))).all(axis=1)]
        lo, hi = boot_median(x, cfg.resamples, cfg.seed)
        groups.append({
            **dict(zip(keys, k)), "owners": int(g["owner"].nunique()), "owners_with_protected_test": int(len(x)),
            "median_coverage": float(np.median(x)) if len(x) else None, "median_ci95": [lo, hi],
            "worst_decile": float(np.quantile(x, 0.10)) if len(x) else None,
            "min_coverage": float(x.min()) if len(x) else None,
            "share_ge_0.95": float((x >= H2_LEVEL).mean()) if len(x) else None,
            "share_full_domain_median": float(g["frac_full_domain"].dropna().median()) if len(x) else None,
            "kupiec_reject_holm": int((b["kupiec_p_holm"].dropna() < cfg.alpha).sum()),
            "christoffersen_reject_holm": int((b["christoffersen_p_holm"].dropna() < cfg.alpha).sum()),
            "split_fallback_owners": int(g.loc[g["split_fallback"] == 1, "owner"].nunique())})
    prim = next((g for g in groups if all(g[k] == v for k, v in PRIMARY.items())), None)
    h2 = None
    if prim and prim["median_coverage"] is not None:
        refuted = prim["median_coverage"] < H2_MEDIAN or prim["share_ge_0.95"] < H2_SHARE
        h2 = {"cell": PRIMARY, "median": prim["median_coverage"], "share_ge_0.95": prim["share_ge_0.95"],
              "criterion": f"refuted if median < {H2_MEDIAN} or share >= {H2_LEVEL} below {H2_SHARE}",
              "refuted": bool(refuted)}
    return {"groups": groups, "H2": h2}


def _one_thread() -> None:
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(1)
    except ImportError:
        pass


def run_rq2(cfg: Rq2Config, jobs: int = 1, log=print) -> dict:
    tasks = [("owner", o) for o in cfg.owners]
    if "xuser" in cfg.scenarios:
        tasks += [("xuser", (f, a)) for f in range(cfg.folds) for a in cfg.attributes]
    out, errors = [], {}

    def call(kind, arg):
        return owner_task(cfg, arg) if kind == "owner" else xuser_task(cfg, *arg)

    if jobs <= 1:
        for i, (kind, arg) in enumerate(tasks, 1):
            try:
                out.append(call(kind, arg))
                log(f"[{i}/{len(tasks)}] {out[-1]['owner']} {out[-1]['seconds']} s")
            except Exception as e:  # noqa: BLE001
                errors[str(arg)] = f"{type(e).__name__}: {e}"
                log(f"[{i}/{len(tasks)}] {arg} FAILED: {errors[str(arg)]}")
    else:
        # one thread per worker: HistGradientBoosting uses OpenMP on every core by default, and `jobs` workers
        # each doing that oversubscribe the CPU many times over
        os.environ.setdefault("OMP_NUM_THREADS", "1")
        with ProcessPoolExecutor(max_workers=jobs, initializer=_one_thread) as ex:
            futs = {(ex.submit(owner_task, cfg, arg) if kind == "owner" else ex.submit(xuser_task, cfg, *arg)):
                    arg for kind, arg in tasks}
            for i, fu in enumerate(as_completed(futs), 1):
                arg = futs[fu]
                try:
                    out.append(fu.result())
                    log(f"[{i}/{len(tasks)}] {out[-1]['owner']} {out[-1]['seconds']} s")
                except Exception as e:  # noqa: BLE001
                    errors[str(arg)] = f"{type(e).__name__}: {e}"
                    log(f"[{i}/{len(tasks)}] {arg} FAILED: {errors[str(arg)]}")
    cov = pd.DataFrame([r for x in out for r in x["cov"]])
    bt = pd.DataFrame([r for x in out for r in x["bts"]])
    runs = pd.DataFrame([r for x in out for r in x["runs"]])
    d = Path(cfg.out_dir)
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    if len(bt):
        keys = ["attr", "scenario", "method", "eps_true"]
        bt = bt.sort_values(keys + ["owner"]).reset_index(drop=True)
        for col in ("kupiec_p", "christoffersen_p"):
            bt[f"{col}_holm"] = None
            for _, idx in bt.groupby(keys).groups.items():
                adj = holm([None if pd.isna(v) else float(v) for v in bt.loc[idx, col]])
                bt.loc[idx, f"{col}_holm"] = adj
        cov = cov.sort_values(["attr", "scenario", "method", "eps_true", "owner", "class"]).reset_index(drop=True)
        meet = _meeting(cfg, cov)
        summ = summarize(cfg, cov, bt)
        summ.update({"owners": cfg.owners, "errors": errors,
                     "skipped": sorted({m for x in out for m in x.get("skipped", [])}), "config_sha256": cfg.config_sha256,
                     "version": cfg.version, "folds": {o: fold_of(o, cfg.folds) for o in cfg.owners},
                     "inMeeting_eligible_owners": int(meet["eligible"].sum()) if len(meet) else 0})
        for name, df in (("coverage", cov), ("backtests", bt), ("runs", runs), ("meeting", meet)):
            paths[name] = d / f"{name}.csv"
            df.to_csv(paths[name], index=False, lineterminator="\n")
        paths["summary"] = d / "summary.json"
        paths["summary"].write_text(json.dumps(summ, indent=1, default=str) + "\n", encoding="utf-8", newline="\n")
    return {"paths": paths, "errors": errors, "coverage": cov, "backtests": bt}


def _meeting(cfg: Rq2Config, cov: pd.DataFrame) -> pd.DataFrame:
    m = cov[(cov["attr"] == "inMeeting") & (cov["scenario"] == "chrono") & (cov["class"] == "true")]
    if not len(m):
        return pd.DataFrame(columns=["owner", "n_cal_true", "eligible"])
    first = m.sort_values(["owner", "method", "eps_true"]).groupby("owner").first().reset_index()
    out = first[["owner", "n_cal", "n_test"]].rename(columns={"n_cal": "n_cal_true", "n_test": "n_test_true"})
    out["eligible"] = out["n_cal_true"] >= cfg.meeting_min_cal
    piv = m.pivot_table(index="owner", columns=["method", "eps_true"], values="coverage")
    piv.columns = [f"coverage_{a}_e{b}" for a, b in piv.columns]
    return out.merge(piv.reset_index(), on="owner", how="left")


def print_summary(res: dict) -> None:
    p = res["paths"].get("summary")
    if not p:
        print("no results", res["errors"])
        return
    s = json.loads(Path(p).read_text(encoding="utf-8"))
    print(f"{'attr':<10}{'scenario':<9}{'method':<13}{'eps':>6}{'own':>5}{'median':>8}{'p10':>7}{'>=.95':>7}"
          f"{'Kup':>5}{'Chr':>5}")
    for g in s["groups"]:
        f = lambda v: "   –" if v is None else f"{v:.3f}"  # noqa: E731
        print(f"{g['attr']:<10}{g['scenario']:<9}{g['method']:<13}{g['eps_true']:>6}{g['owners_with_protected_test']:>5}"
              f"{f(g['median_coverage']):>8}{f(g['worst_decile']):>7}{f(g['share_ge_0.95']):>7}"
              f"{g['kupiec_reject_holm']:>5}{g['christoffersen_reject_holm']:>5}")
    print("H2:", s["H2"])
    if s["errors"]:
        print("errors:", s["errors"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.harness.rq2")
    ap.add_argument("--config", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--owners", default=None, help="comma-separated subset (smoke test)")
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--purpose", default="")
    a = ap.parse_args(argv)
    cfg = load_rq2_config(a.config, owners_override=a.owners.split(",") if a.owners else None)
    if a.owners:
        cfg.out_dir = str(Path(cfg.out_dir).with_name(Path(cfg.out_dir).name + "_subset"))
    if a.no_bundle:
        res = run_rq2(cfg, a.jobs)
        print_summary(res)
        return 4 if res["errors"] else 0
    from cpsedge.harness import RunBundle

    kind = f"rq2-{cfg.stage}" + ("-subset" if a.owners else "")
    with RunBundle(kind, cfg.version, argv=["python", "-m", "cpsedge.harness.rq2", *sys.argv[1:]],
                   purpose=a.purpose) as b:
        for c in (a.config, cfg.common_path, "configs/PREREG_v1.0.md", "configs/FROZEN.sha256"):
            if Path(c).exists():
                b.add_config(c)
        b.add_input(cfg.owners_csv)
        res = run_rq2(cfg, a.jobs)
        print_summary(res)
        for pth in res["paths"].values():
            b.add_result(pth, "tables")
        for k, e in res["errors"].items():
            b.skip(k, e)
        b.meta.update({"stage": f"rq2.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners,
                       "primary_cell": PRIMARY})
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 4 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
