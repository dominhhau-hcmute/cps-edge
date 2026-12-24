"""THR-TUNED evidence (spec 04 §M6.2 `threshold`, spec 07 THR-TUNED): a tuned threshold, NOT conformal.

Set rule:  Γ(x) = {argmax π̂}  if  max π̂(x) >= τ,  otherwise the full domain.
τ is chosen on the CALIBRATION part from the grid {0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99}: the smallest τ whose
calibration LEAK RATE is at most the target, where

    leak(τ) = #{cal minutes with y = true and Γ = [false]} / #{cal minutes with y = true}

(a home minute whose frozen set excludes `true`: exactly what goes into L). The target is ε_true of
configs/common.yaml, so THR-TUNED and FROZEN aim at the same level; only FROZEN carries the conformal guarantee.
If no τ on the grid meets the target, τ = the largest grid value and `target_met` is false (reported).

Scores: the same model as M6 (no refit). Test π̂ comes from the source annotations (p_hat); calibration π̂ is
recovered from the source calibration.json `cal_scores` (s = 1 - π̂(y): class true gives π̂_true = 1 - s,
class false gives π̂_true = s). The whole τ curve (calibration and test) is stored.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

GRID = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99)


def threshold_sets(p_true: np.ndarray, tau: float) -> list[list[str]]:
    out = []
    for p in np.asarray(p_true, dtype=float):
        if not math.isfinite(p):
            out.append(["true", "false"])
        elif p >= tau and p >= 0.5:
            out.append(["true"])
        elif 1.0 - p >= tau and p < 0.5:
            out.append(["false"])
        else:
            out.append(["true", "false"])
    return out


def curve_point(p_true: np.ndarray, y: Sequence, tau: float) -> dict:
    """Leak rate, coverage and share of single-value sets at τ (labelled minutes only)."""
    p = np.asarray(p_true, dtype=float)
    lab = np.array([v is not None and not (isinstance(v, float) and math.isnan(v)) for v in y])
    yy = np.array([bool(v) if ok else False for v, ok in zip(y, lab)])
    sets = threshold_sets(p, tau)
    single = np.array([len(s) == 1 for s in sets])
    has_true = np.array(["true" in s for s in sets])
    has_false = np.array(["false" in s for s in sets])
    n_true, n_lab = int((lab & yy).sum()), int(lab.sum())
    hit = np.where(yy, has_true, has_false) & lab
    return {"tau": tau, "n_labelled": n_lab, "n_true": n_true,
            "leak": float(((lab & yy) & ~has_true).sum() / n_true) if n_true else None,
            "coverage": float(hit.sum() / n_lab) if n_lab else None,
            "frac_single": float(single.mean()) if len(single) else None}


def choose_tau(cal_curve: Sequence[dict], target: float) -> tuple[float, bool]:
    ok = [c["tau"] for c in cal_curve if c["leak"] is not None and c["leak"] <= target]
    if ok:
        return min(ok), True
    return max(c["tau"] for c in cal_curve), False


def cal_from_scores(cal_scores: Mapping[str, Sequence[float]]) -> tuple[np.ndarray, np.ndarray]:
    """(π̂_true, y) of the calibration minutes, from M6 cal_scores (s = 1 - π̂(y))."""
    st = np.asarray(cal_scores.get("true", []), dtype=float)
    sf = np.asarray(cal_scores.get("false", []), dtype=float)
    return np.r_[1.0 - st, sf], np.r_[np.ones(len(st), bool), np.zeros(len(sf), bool)]


@dataclass
class ThrResult:
    annotations: pd.DataFrame
    calibration: dict
    curve: list[dict]


def run_owner_threshold(owner: str, src_ann: pd.DataFrame, src_cal: Mapping, target: float,
                        grid: Sequence[float] = GRID, version: str = "0.1.0", src_method: str = "aci") -> ThrResult:
    if "cal_scores" not in src_cal:
        raise ValueError(f"{owner}: source calibration has no cal_scores (rerun `cpsedge device calibrate`)")
    p_cal, y_cal = cal_from_scores(src_cal["cal_scores"])
    cal_curve = [curve_point(p_cal, list(y_cal), t) for t in grid]
    tau, met = choose_tau(cal_curve, target)
    p_test = src_ann["p_hat"].to_numpy(dtype=float)
    tv = [None if v is None or (isinstance(v, float) and math.isnan(v)) else (v == "true" or v is True)
          for v in src_ann["true_value"]]
    test_curve = [curve_point(p_test, tv, t) for t in grid]
    sets = threshold_sets(p_test, tau)
    ann = pd.DataFrame({
        "record_id": src_ann["record_id"].to_numpy(), "t_utc": src_ann["t_utc"].to_numpy(dtype=np.int64),
        "attr": src_ann["attr"].to_numpy(), "set": pd.Series(sets, dtype=object), "method": "threshold",
        "eps_json": json.dumps({}), "qhat_json": json.dumps({}),
        "model_version": [f"{m}/thr{tau:g}" for m in src_ann["model_version"]],
        "p_hat": src_ann["p_hat"].to_numpy(dtype=np.float32), "true_value": src_ann["true_value"].to_numpy()})
    curve = ([{"owner": owner, "part": "cal", "chosen": c["tau"] == tau, **c} for c in cal_curve] +
             [{"owner": owner, "part": "test", "chosen": c["tau"] == tau, **c} for c in test_curve])
    cal = {"user": owner, "attr": str(src_ann["attr"].iloc[0]) if len(src_ann) else None, "method": "threshold",
           "source_method": src_method, "tau": tau, "target_leak": target, "target_met": met, "grid": list(grid),
           "n_cal": {"true": int(y_cal.sum()), "false": int((~y_cal).sum())},
           "curve": curve, "conformal_guarantee": False, "version": version}
    return ThrResult(ann, cal, curve)


def threshold_many(data_root, owners: Sequence[str], target: float, grid: Sequence[float] = GRID,
                   src_method: str = "aci", results_root="results", version: str = "0.1.0", log=print) -> pd.DataFrame:
    from cpsedge.predsvc.runner import _read, _write_annotations

    data_root, results_root = Path(data_root), Path(results_root)
    curves, status = [], []
    for i, o in enumerate(owners, 1):
        log(f"[{i}/{len(owners)}] {o}")
        ap = data_root / "annotations" / src_method / f"{o}.parquet"
        cp = data_root / "annotations" / src_method / f"{o}.calibration.json"
        if not (ap.exists() and cp.exists()):
            status.append({"owner": o, "status": f"missing {ap if not ap.exists() else cp}"})
            continue
        try:
            res = run_owner_threshold(o, _read(ap), json.loads(cp.read_text(encoding="utf-8")), target, grid,
                                      version, src_method)
        except Exception as e:  # one owner failing does not stop the run
            status.append({"owner": o, "status": f"{type(e).__name__}: {e}"})
            continue
        out = data_root / "annotations" / "threshold"
        _write_annotations(res.annotations, out / f"{o}.parquet")
        (out / f"{o}.calibration.json").write_text(json.dumps(res.calibration, indent=2), encoding="utf-8")
        curves += res.curve
        status.append({"owner": o, "status": "ok", "tau": res.calibration["tau"],
                       "target_met": res.calibration["target_met"]})
    df = pd.DataFrame(curves)
    path = results_root / "m6" / f"threshold_curve-{version}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False)
    return pd.DataFrame(status).merge(
        df[(df["part"] == "test") & df["chosen"]][["owner", "leak", "coverage", "frac_single"]]
        if len(df) else pd.DataFrame(columns=["owner"]), on="owner", how="left")


__all__ = ["GRID", "threshold_sets", "curve_point", "choose_tau", "cal_from_scores", "run_owner_threshold",
           "threshold_many", "ThrResult"]
