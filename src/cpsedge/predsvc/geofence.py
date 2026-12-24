"""M6.9 geofence evidence for atHome (arms GEOFENCE, GEOFENCE-CP; spec 04 §M6.9).

Question it answers: is a GPS geofence enough instead of the multi-sensor classifier? (review C08)

Learning (train days only, on the device, never uploaded):
  1. points 00:00-05:00 local of the TRAIN part;
  2. centre = medoid of the largest DBSCAN cluster (haversine, eps 100 m);
  3. radius r = max(50 m, p95 of the distances of that cluster's points to the centre).
  (The largest cluster's points, not every night point: nights spent elsewhere would inflate r.)
GEOFENCE (no calibration), for a record with distance d to the centre and accuracy a:
  d + a <= r -> [true];  d - a > r -> [false];  otherwise [true, false];  no point -> full domain.
  ExtraSensory gives no per-point accuracy: a = acc_m is a BASELINE ASSUMPTION (default 50 m; sensitivity
  20 / 50 / 100 / 200 m, 200 m being the dataset's own filter), not a verified uncertainty radius.
GEOFENCE-CP: Mondrian on the one-dimensional score, class true s = d, class false s = -d; q_c from the
  CALIBRATION part (k = ceil((n+1)(1-eps)), +inf if k > n); c in the set iff s_c <= q_c; frozen like FROZEN.
  No point -> full domain.
Both write the same annotation table as M6 (p_hat is NaN: there is no class probability), so `store load`
and the PDP use them unchanged.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from typing import Mapping, Optional

import numpy as np
import pandas as pd

from cpsedge.datasets.split import temporal_split

EARTH_M = 6371000.0


def haversine_m(lat1, lon1, lat2, lon2) -> np.ndarray:
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dphi = p2 - p1
    dl = np.radians(np.asarray(lon2) - np.asarray(lon1))
    h = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_M * np.arcsin(np.sqrt(np.clip(h, 0.0, 1.0)))


@dataclass(frozen=True)
class Geofence:
    lat: float
    lon: float
    r_m: float
    n_night: int
    n_cluster: int

    def distance(self, lat, lon) -> np.ndarray:
        return haversine_m(self.lat, self.lon, lat, lon)

    def summary(self) -> dict:
        """What may leave the device in a report: no coordinates."""
        d = asdict(self)
        d.pop("lat")
        d.pop("lon")
        return d


def learn_geofence(lat: np.ndarray, lon: np.ndarray, minute_local: np.ndarray, *, night=(0, 300),
                   eps_m: float = 100.0, min_samples: int = 5, min_r_m: float = 50.0,
                   cap: int = 3000) -> Optional[Geofence]:
    from sklearn.cluster import DBSCAN

    lat, lon, minute_local = (np.asarray(x, dtype=float) for x in (lat, lon, minute_local))
    m = (minute_local >= night[0]) & (minute_local < night[1]) & np.isfinite(lat) & np.isfinite(lon)
    la, lo = lat[m], lon[m]
    if len(la) < min_samples:
        return None
    if len(la) > cap:                                  # deterministic thinning
        idx = np.linspace(0, len(la) - 1, cap).astype(int)
        la, lo = la[idx], lo[idx]
    X = np.radians(np.column_stack([la, lo]))
    labels = DBSCAN(eps=eps_m / EARTH_M, min_samples=min_samples, metric="haversine").fit(X).labels_
    good = labels[labels >= 0]
    if len(good) == 0:
        return None
    big = np.bincount(good).argmax()
    cl = labels == big
    cla, clo = la[cl], lo[cl]
    D = haversine_m(cla[:, None], clo[:, None], cla[None, :], clo[None, :])
    i = int(np.argmin(D.sum(axis=1)))
    r = max(min_r_m, float(np.percentile(D[i], 95)))
    return Geofence(float(cla[i]), float(clo[i]), r, int(m.sum()), int(cl.sum()))


def geofence_sets(d: np.ndarray, acc_m: float, r_m: float) -> list[list[str]]:
    out = []
    for x in np.asarray(d, dtype=float):
        if not math.isfinite(x):
            out.append(["true", "false"])
        elif x + acc_m <= r_m:
            out.append(["true"])
        elif x - acc_m > r_m:
            out.append(["false"])
        else:
            out.append(["true", "false"])
    return out


def conformal_q(scores: np.ndarray, eps: float) -> float:
    s = np.sort(np.asarray(scores, dtype=float))
    n = len(s)
    k = math.ceil((n + 1) * (1 - eps))
    return math.inf if k > n or n == 0 else float(s[k - 1])


def geo_cp_q(d_cal: np.ndarray, y_cal: np.ndarray, eps: Mapping[str, float]) -> dict[str, float]:
    d_cal, y_cal = np.asarray(d_cal, dtype=float), np.asarray(y_cal, dtype=bool)
    ok = np.isfinite(d_cal)
    return {"true": conformal_q(d_cal[ok & y_cal], eps["true"]),
            "false": conformal_q(-d_cal[ok & ~y_cal], eps["false"])}


def geo_cp_sets(d: np.ndarray, q: Mapping[str, float]) -> list[list[str]]:
    out = []
    for x in np.asarray(d, dtype=float):
        if not math.isfinite(x):
            out.append(["true", "false"])
            continue
        s = [c for c, keep in (("true", x <= q["true"]), ("false", -x <= q["false"])) if keep]
        out.append(s or ["true", "false"])
    return out


def _qjson(q: Mapping[str, float]) -> str:
    return json.dumps({k: ("inf" if v == math.inf else v) for k, v in q.items()}, sort_keys=True)


@dataclass
class GeoResult:
    annotations: dict[str, pd.DataFrame]       # method -> annotation table (test part)
    calibration: dict[str, dict]               # method -> calibration json
    coverage: list[dict]


def run_owner_geofence(owner: str, truth: pd.DataFrame, coords: pd.DataFrame, attr: str, eps: Mapping[str, float],
                       split_cfg: Mapping, acc_m: float = 50.0, stream: str = "location",
                       version: str = "geofence-0.1.0") -> GeoResult:
    from cpsedge.predsvc.service import record_id

    if not np.array_equal(truth["t_utc"].to_numpy(), coords["t_utc"].to_numpy()):
        coords = truth[["t_utc"]].merge(coords, on="t_utc", how="left")
    y = truth[f"label_{attr}"].astype("boolean")
    labelled = y.notna().to_numpy()
    sp = temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(), labelled,
                        tuple(split_cfg.get("parts", (0.5, 0.25, 0.25))),
                        int(split_cfg.get("day_boundaries_if_days_ge", 4)), int(split_cfg.get("buffer_min", 30)))
    tr, ca, te = sp.mask("train"), sp.mask("cal") & labelled, sp.mask("test")
    lat, lon = coords["lat"].to_numpy(dtype=float), coords["lon"].to_numpy(dtype=float)
    g = learn_geofence(lat[tr], lon[tr], truth["minute_local"].to_numpy()[tr])
    d = g.distance(lat, lon) if g is not None else np.full(len(truth), np.nan)
    t_test = truth["t_utc"].to_numpy()[te].astype(np.int64)
    y_test = y[te].reset_index(drop=True)
    true_value = [None if v is pd.NA or v is None else ("true" if bool(v) else "false") for v in y_test]
    r = g.r_m if g is not None else math.nan
    q = geo_cp_q(d[ca], y[ca].to_numpy(dtype=bool), eps)
    methods = {
        f"geofence_a{int(acc_m)}": (geofence_sets(d[te], acc_m, r) if g is not None
                                    else [["true", "false"]] * int(te.sum()), json.dumps({}), json.dumps({})),
        "mondrian_geo": (geo_cp_sets(d[te], q), json.dumps(dict(eps), sort_keys=True), _qjson(q)),
    }
    anns, cals, cov = {}, {}, []
    for method, (sets, eps_json, qhat_json) in methods.items():
        anns[method] = pd.DataFrame({
            "record_id": [record_id(owner, int(t), stream) for t in t_test], "t_utc": t_test, "attr": attr,
            "set": pd.Series(sets, dtype=object), "method": method, "eps_json": eps_json, "qhat_json": qhat_json,
            "model_version": f"{version}/{owner}", "p_hat": np.full(len(t_test), np.nan, dtype=np.float32),
            "true_value": true_value})
        hit = [tv is not None and tv in s for s, tv in zip(sets, true_value)]
        lab = [tv is not None for tv in true_value]
        n_true = sum(1 for tv in true_value if tv == "true")
        cov.append({"owner": owner, "method": method, "n_test_labelled": sum(lab),
                    "coverage": (sum(hit) / sum(lab)) if sum(lab) else None,
                    "coverage_true": (sum(h for h, tv in zip(hit, true_value) if tv == "true") / n_true)
                    if n_true else None,
                    "frac_full_domain": sum(1 for s in sets if len(s) == 2) / max(len(sets), 1),
                    "frac_no_point": float(np.mean(~np.isfinite(d[te]))) if te.any() else None})
        cal = {"user": owner, "attr": attr, "method": method, "model": f"{version}/{owner}",
               "geofence": g.summary() if g is not None else None, "acc_m": acc_m,
               "split": {k: sorted(set(truth["date_local"].to_numpy()[sp.mask(k)].tolist()))
                         for k in ("train", "cal", "test")}}
        if method == "mondrian_geo":
            ok = np.isfinite(d[ca])
            yc = y[ca].to_numpy(dtype=bool)
            cal.update({"eps": dict(eps), "q_hat": {k: ("inf" if v == math.inf else v) for k, v in q.items()},
                        "n_cal": {"true": int((ok & yc).sum()), "false": int((ok & ~yc).sum())},
                        "cal_scores": {"true": sorted(float(x) for x in d[ca][ok & yc]),
                                       "false": sorted(float(-x) for x in d[ca][ok & ~yc])}})
        cals[method] = cal
    return GeoResult(anns, cals, cov)


__all__ = ["Geofence", "learn_geofence", "geofence_sets", "geo_cp_q", "geo_cp_sets", "conformal_q", "haversine_m",
           "run_owner_geofence", "GeoResult"]


# --------------------------------------------------------------------------
# Files (data/annotations/geofence_a<acc>/, data/annotations/mondrian_geo/)
# --------------------------------------------------------------------------
def geofence_many(data_root, dataset: str, owners, attr: str, eps: Mapping[str, float], split_cfg: Mapping,
                  acc_m: float = 50.0, results_root="results", version: str = "0.1.0", log=print) -> pd.DataFrame:
    from pathlib import Path

    from cpsedge.predsvc.runner import _read, _write_annotations

    data_root, results_root = Path(data_root), Path(results_root)
    rows = []
    for i, o in enumerate(owners, 1):
        log(f"[{i}/{len(owners)}] {o}")
        tp = data_root / "truth" / dataset / f"{o}.parquet"
        cp = data_root / "features" / dataset / f"{o}.coords.parquet"
        if not cp.exists():
            rows.append({"owner": o, "method": "*", "status": "no_coords"})
            continue
        try:
            res = run_owner_geofence(o, _read(tp), _read(cp), attr, eps, split_cfg, acc_m,
                                     version=f"geofence-{version}")
        except Exception as e:  # one owner failing does not stop the run
            rows.append({"owner": o, "method": "*", "status": f"{type(e).__name__}: {e}"})
            continue
        for method, df in res.annotations.items():
            ann = data_root / "annotations" / method
            _write_annotations(df, ann / f"{o}.parquet")
            (ann / f"{o}.calibration.json").write_text(json.dumps(res.calibration[method], indent=2), encoding="utf-8")
        rows += [{**c, "status": "ok"} for c in res.coverage]
    df = pd.DataFrame(rows)
    out = results_root / "m6" / f"geofence_coverage_a{int(acc_m)}-{version}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    return df


__all__ += ["geofence_many"]
