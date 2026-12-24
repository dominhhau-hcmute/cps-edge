"""Per-owner pipeline: split -> fit (train) -> calibrate (cal) -> annotate (test) (spec 04 §M6.2).

Pure functions on DataFrames; reading and writing files is in `runner.py`.
Labels of the TEST part are only copied into `true_value` for analysis and into the
coverage report; they never influence the model, the thresholds or the sets.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Mapping, Optional

import numpy as np
import pandas as pd

from cpsedge.datasets.split import SplitResult, temporal_split
from cpsedge.predsvc.conformal import Calibration, calibrate, predict_sets
from cpsedge.predsvc.model import ScoreModel, fit_model, select_and_fit
from cpsedge.predsvc.online import online_sets
from cpsedge.timecore import format_utc, parse_utc
from cpsedge.predsvc.conformal import Calibration, calibrate, nonconformity, predict_sets   


@dataclass
class OwnerResult:
    owner: str
    attr: str
    method: str
    split: SplitResult
    model: ScoreModel
    calibration: Calibration
    annotations: pd.DataFrame          # rows of data/annotations/<method>/<owner>.parquet
    coverage: list[dict]               # one row per class (test part)
    calibration_json: dict = field(default_factory=dict)


def feature_matrix(feats: pd.DataFrame) -> np.ndarray:
    cols = [c for c in feats.columns if c.startswith("f_")] + [c for c in feats.columns if c.startswith("mask_")]
    return feats[cols].to_numpy(dtype=np.float32)


def record_id(owner: str, t_utc: int, stream: str = "location") -> str:
    return f"{owner}/{stream}/{format_utc(parse_utc(pd.Timestamp(int(t_utc), unit='s', tz='UTC').to_pydatetime()))}"


def _qjson(q: dict) -> str:
    return json.dumps({c: ("inf" if v == float("inf") else ("-inf" if v == float("-inf") else round(float(v), 10)))
                       for c, v in q.items()}, sort_keys=True)


def longest_miss_run(sets: list[list[str]], y: pd.Series, t: np.ndarray, cls: str = "true",
                     period_s: int = 60) -> int:
    """Longest run of consecutive minutes truly in `cls` whose set missed it (minutes)."""
    best = cur = 0
    prev_t = None
    val = cls == "true"
    lab = y.to_numpy(dtype=object)
    for i, s in enumerate(sets):
        v = lab[i]
        miss = v is not pd.NA and v is not None and bool(v) == val and cls not in s
        if miss and prev_t is not None and cur > 0 and int(t[i]) - prev_t == period_s:
            cur += 1
        elif miss:
            cur = 1
        else:
            cur = 0
        best = max(best, cur)
        prev_t = int(t[i])
    return best


def _coverage(sets: list[list[str]], y: pd.Series, t: Optional[np.ndarray] = None) -> list[dict]:
    rows = []
    lab = y.to_numpy(dtype=object)
    for c, val in (("true", True), ("false", False)):
        idx = [i for i, v in enumerate(lab) if v is not pd.NA and v is not None and bool(v) == val]
        n = len(idx)
        cov = sum(1 for i in idx if c in sets[i])
        full = sum(1 for i in idx if len(sets[i]) == 2)
        rows.append({"class": c, "n_test": n, "covered": cov,
                     "coverage": (cov / n) if n else None,
                     "frac_full_domain": (full / n) if n else None,
                     "longest_miss_run_min": longest_miss_run(sets, y, t, c) if t is not None else None})
    return rows


def run_owner(
    owner: str,
    truth: pd.DataFrame,
    feats: pd.DataFrame,
    attr: str,
    method: str,
    eps: Mapping[str, float],
    split_cfg: Mapping,
    model_kind: str = "hgb",
    seed: int = 0,
    version: str = "predsvc-0.1.0",
    stream: str = "location",
    aci_gamma: float = 0.005,
    label_delay_min: int = 60,
    rolling_every_h: float = 6.0,
) -> OwnerResult:
    if not np.array_equal(truth["t_utc"].to_numpy(), feats["t_utc"].to_numpy()):
        raise ValueError(f"{owner}: truth and features rows differ (run `cpsedge data prepare` again)")
    y = truth[f"label_{attr}"].astype("boolean")
    labelled = y.notna().to_numpy()
    X = feature_matrix(feats)

    sp = temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(), labelled,
                        tuple(split_cfg.get("parts", (0.5, 0.25, 0.25))),
                        int(split_cfg.get("day_boundaries_if_days_ge", 4)),
                        int(split_cfg.get("buffer_min", 30)))
    tr = sp.mask("train") & labelled
    ca = sp.mask("cal") & labelled
    te = sp.mask("test")

    if model_kind == "hgb_select":
        model = select_and_fit(X[tr], y[tr].to_numpy(dtype=bool), truth["t_utc"].to_numpy()[tr],
                               truth["date_local"].to_numpy()[tr], seed, f"{version}/{owner}",
                               int(split_cfg.get("buffer_min", 30)))
    else:
        model = fit_model(X[tr], y[tr].to_numpy(dtype=bool), model_kind, seed, f"{version}/{owner}")
    online = method in ("aci", "rolling")
    p_cal, y_cal = model.p_true(X[ca]), y[ca].to_numpy(dtype=bool)
    cal = calibrate(p_cal, y_cal, "mondrian" if online else method, eps)

    p_test = model.p_true(X[te])
    y_test = y[te].reset_index(drop=True)
    t_test = truth["t_utc"].to_numpy()[te]
    online_info = None
    if online:
        yl = [None if v is pd.NA or v is None else bool(v) for v in y_test]
        on = online_sets(method, p_test, t_test, yl, p_cal, y_cal, truth["t_utc"].to_numpy()[ca], dict(eps),
                         gamma=aci_gamma, label_delay_s=label_delay_min * 60, every_h=rolling_every_h)
        sets = on.sets
        eps_json = [json.dumps(e, sort_keys=True) for e in on.eps_rows]
        qhat_json = [_qjson(q) for q in on.q_rows]
        online_info = {"method": method, "label_delay_min": label_delay_min, "updates": on.updates,
                       **on.trajectory}
    else:
        sets = predict_sets(p_test, cal)
        eps_json = json.dumps(dict(cal.eps), sort_keys=True)
        qhat_json = json.dumps(cal.to_json()["q_hat"], sort_keys=True)
    true_value = [None if v is pd.NA or v is None else ("true" if bool(v) else "false") for v in y_test]
    ann = pd.DataFrame({
        "record_id": [record_id(owner, t, stream) for t in t_test],
        "t_utc": t_test.astype(np.int64),
        "attr": attr,
        "set": pd.Series(sets, dtype=object),       # object even when empty (pyarrow list<string>)
        "method": method,
        "eps_json": eps_json,
        "qhat_json": qhat_json,
        "model_version": model.version,
        "p_hat": p_test.astype(np.float32),     # p(true); p(false) = 1 - p_hat
        "true_value": true_value,               # analysis only, the PDP never reads it
    })
    cov = _coverage(sets, y_test, t_test)

    parts = {}
    for name in ("train", "cal", "test", "buffer"):
        m = sp.mask(name)
        parts[name] = {"rows": int(m.sum()), "labelled": int((m & labelled).sum()),
                       "days": sorted(set(truth["date_local"].to_numpy()[m].tolist()))}
    cj = {
        "user": owner, "attr": attr, "method": method, "model": model.version,
        "features_used": None if model.columns is None else int(len(model.columns)),
        "features_total": int(X.shape[1]),
        "model_selection": model.selection,
        "online": online_info,
        "split": {k: v["days"] for k, v in parts.items() if k != "buffer"},
        "split_fallback": int(sp.fallback),
        "cuts_utc": [format_utc(pd.Timestamp(c, unit="s", tz="UTC").to_pydatetime()) for c in sp.cuts_utc],
        "buffer_min": int(split_cfg.get("buffer_min", 30)),
        "rows": {k: {"rows": v["rows"], "labelled": v["labelled"]} for k, v in parts.items()},
        "label_delay_min": None,
        **cal.to_json(),
        "test_coverage": cov,
        "cal_scores": {c: [round(float(v), 8) for v in sorted(nonconformity(p_cal, y_cal)[y_cal if c == "true" else ~y_cal])]
            for c in ("true", "false")},
    }
    return OwnerResult(owner, attr, method, sp, model, cal, ann, cov, cj)


def binomial_ci(k: int, n: int, level: float = 0.95) -> tuple[Optional[float], Optional[float]]:
    """Clopper-Pearson interval (used to read per-owner coverage; M18 does the real statistics)."""
    if n == 0:
        return None, None
    from scipy.stats import beta
    a = (1 - level) / 2
    lo = 0.0 if k == 0 else float(beta.ppf(a, k, n - k + 1))
    hi = 1.0 if k == n else float(beta.ppf(1 - a, k + 1, n - k))
    return lo, hi

