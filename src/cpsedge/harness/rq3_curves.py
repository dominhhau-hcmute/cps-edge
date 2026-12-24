"""RQ3 leak-utility curves and the H3 test (PREREG v1.0 §4 RQ3, paper Table 4 H3).

    uv run python -m cpsedge.harness.rq3_curves --config configs/rq3/confirm.yaml --jobs 10

Reads the `curves` block of the (frozen) RQ3 config:
    curves: {acq: COST, eps_true: [...], eps_arms: [FROZEN, GEOFENCE-CP], tau: [...], tau_arms: [THR-TUNED]}

1. BUILD. For every curve point, new frozen sets are computed from what M6 already stored, without refitting:
     FROZEN       ACI (gamma, label delay as calibrated) at eps_true = e, from the stored test scores p_hat and the
                  calibration scores of data/annotations/<aci>/<owner>.calibration.json
     GEOFENCE-CP  Mondrian on the distance to home at eps_true = e: calibration distances from
                  data/annotations/mondrian_geo/<owner>.calibration.json, test distances recomputed with the same
                  geofence (learned again on the same train days: deterministic)
     THR-TUNED    the threshold rule at every tau of the grid, on the stored p_hat
   Each point gets data/annotations/curve_<...>/ and store/curves/records_curve_<...>.sqlite.
   Reference check: the point at the operating eps (0.01) must reproduce the stored sets (build_check.csv).
2. RUN. Every point is one RQ3 cell (arm x curves.acq, unlimited budget, eta_test 0) with the unchanged RQ3 code,
   plus the two baseline operating points as run in the main RQ3 cells: THR-TUNED with its tuned tau, GEOFENCE.
3. H3 (within each score source, per owner):
     classifier scores: THR-TUNED (tuned tau)  vs the FROZEN curve
     distance scores:   GEOFENCE                vs the GEOFENCE-CP curve
   leak axis EXR_{P*} (column exrp of RQ3; the unconsented variant is reported as a sensitivity analysis).
   For an owner, the curve's utility at the baseline's leak is the best utility among curve points whose leak is
   at most the baseline's. The baseline DOMINATES the owner if it returns more allowed records than that, or if
   no curve point reaches its leak ("unmatched", counted against FROZEN). H3 is refuted if a baseline dominates
   more than half of the owners with a defined leak. Paired sign-flip permutation test on the per-owner difference
   (curve utility - baseline utility, matched owners), Holm across the two comparisons.
Outputs: results/rq3_curves/<version>/{curves.csv, h3_owners.csv, h3_tau.csv, h3_summary.json, build_check.csv}
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

ROW_COLS = ["point", "arm", "param", "owner", "utility", "exrp", "exrp_unconsented", "exrh", "exp", "exp_consented",
            "wrong_releases", "n_P_gold", "n_H_all", "L_size", "outside_L_unconsented", "prompts", "ppd",
            "returned_allowed", "gold_allowed"]
PERMUTATIONS = 20000


@dataclass(frozen=True)
class Point:
    tag: str             # annotation dir / store name; "" for a baseline run on its main store
    arm: str
    source: str          # method whose stored data the point is rebuilt from
    kind: str            # "eps" | "tau" | "baseline"
    value: Optional[float]

    @property
    def name(self) -> str:
        return self.tag or f"{self.arm}@main"


def curve_points(cfg, curves: dict) -> list[Point]:
    pts = []
    for arm in curves.get("eps_arms", []):
        src = cfg.method_of(arm)
        short = "aci" if arm == "FROZEN" else ("mgeo" if src == "mondrian_geo" else src)
        for e in curves.get("eps_true", []):
            pts.append(Point(f"curve_{short}_e{e:g}", arm, src, "eps", float(e)))
    for arm in curves.get("tau_arms", []):
        for t in curves.get("tau", []):
            pts.append(Point(f"curve_thr_t{t:g}", arm, cfg.method_of(arm), "tau", float(t)))
    for arm in ("THR-TUNED", "GEOFENCE"):
        if arm in cfg.arms:
            pts.append(Point("", arm, cfg.method_of(arm), "baseline", None))
    return pts


# ------------------------------------------------------------------------------------------- build
def _read(p: Path) -> pd.DataFrame:
    return pd.read_parquet(p)


def _labels(true_value) -> list[Optional[bool]]:
    out = []
    for v in true_value:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out.append(None)
        else:
            out.append(v == "true" or v is True)
    return out


def sets_aci(ann: pd.DataFrame, cal: dict, eps: dict) -> tuple[list, list[str]]:
    from cpsedge.predsvc.online import online_sets
    from cpsedge.predsvc.service import _qjson

    st = np.asarray(cal["cal_scores"]["true"], dtype=float)
    sf = np.asarray(cal["cal_scores"]["false"], dtype=float)
    # scores s = 1 - pi(y): class true -> pi_true = 1 - s, class false -> pi_true = s (exactly the same scores)
    p_cal = np.concatenate([1.0 - st, sf])
    y_cal = np.concatenate([np.ones(len(st), bool), np.zeros(len(sf), bool)])
    on = cal.get("online") or {}
    r = online_sets("aci", ann["p_hat"].to_numpy(dtype=float), ann["t_utc"].to_numpy(dtype=np.int64),
                    _labels(ann["true_value"]), p_cal, y_cal, np.zeros(len(y_cal), np.int64), dict(eps),
                    gamma=float(on.get("gamma", 0.005)), label_delay_s=int(on.get("label_delay_min", 60)) * 60)
    return r.sets, [_qjson(q) for q in r.q_rows]


def geo_distances(owner: str, ann: pd.DataFrame, data_root: Path, dataset: str, split_cfg: dict) -> np.ndarray:
    from cpsedge.datasets.split import temporal_split
    from cpsedge.predsvc.geofence import learn_geofence

    truth = _read(data_root / "truth" / dataset / f"{owner}.parquet")
    cp = data_root / "features" / dataset / f"{owner}.coords.parquet"
    if not cp.exists():
        return np.full(len(ann), np.nan)
    coords = _read(cp)
    if not np.array_equal(truth["t_utc"].to_numpy(), coords["t_utc"].to_numpy()):
        coords = truth[["t_utc"]].merge(coords, on="t_utc", how="left")
    y = truth["label_atHome"].astype("boolean")
    sp = temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(), y.notna().to_numpy(),
                        tuple(split_cfg.get("parts", (0.5, 0.25, 0.25))),
                        int(split_cfg.get("day_boundaries_if_days_ge", 4)), int(split_cfg.get("buffer_min", 30)))
    lat, lon = coords["lat"].to_numpy(dtype=float), coords["lon"].to_numpy(dtype=float)
    tr = sp.mask("train")
    g = learn_geofence(lat[tr], lon[tr], truth["minute_local"].to_numpy()[tr])
    d_all = g.distance(lat, lon) if g is not None else np.full(len(truth), np.nan)
    d = pd.Series(d_all, index=truth["t_utc"].to_numpy(dtype=np.int64))
    return d.reindex(ann["t_utc"].to_numpy(dtype=np.int64)).to_numpy(dtype=float)


def sets_geo(d_test: np.ndarray, cal: dict, eps: dict) -> tuple[list, list[str]]:
    from cpsedge.predsvc.geofence import _qjson, conformal_q, geo_cp_sets

    sc = cal.get("cal_scores") or {"true": [], "false": []}
    q = {"true": conformal_q(np.asarray(sc["true"], float), eps["true"]),
         "false": conformal_q(np.asarray(sc["false"], float), eps["false"])}
    return geo_cp_sets(d_test, q), [_qjson(q)] * len(d_test)


def build_point(cfg, pt: Point, owners: Sequence[str], eps_false: float, split_cfg: dict, ref_eps: float) -> dict:
    """Write data/annotations/<tag>/ and store/curves/records_<tag>.sqlite for one point."""
    from cpsedge.contracts import load_attributes, load_sources
    from cpsedge.predsvc.runner import _write_annotations
    from cpsedge.predsvc.threshold import threshold_sets
    from cpsedge.record_store import RecordStore
    from cpsedge.record_store.load import load_owner

    t0 = time.time()
    data = Path(cfg.data_root)
    out = data / "annotations" / pt.tag
    out.mkdir(parents=True, exist_ok=True)
    store_path = Path("store/curves") / f"records_{pt.tag}.sqlite"
    store_path.parent.mkdir(parents=True, exist_ok=True)
    if store_path.exists():
        store_path.unlink()
    store = RecordStore(store_path, load_attributes(cfg.attributes_path), load_sources(cfg.sources_path),
                        role="device")
    eps = {"true": float(pt.value), "false": eps_false} if pt.kind == "eps" else {}
    checks = []
    for o in owners:
        src_dir = data / "annotations" / pt.source
        ann = _read(src_dir / f"{o}.parquet")
        if pt.kind == "tau":
            sets, qj, ej = threshold_sets(ann["p_hat"].to_numpy(dtype=float), pt.value), ["{}"] * len(ann), "{}"
        else:
            cal = json.loads((src_dir / f"{o}.calibration.json").read_text(encoding="utf-8"))
            if pt.source == "mondrian_geo":
                sets, qj = sets_geo(geo_distances(o, ann, data, cfg.dataset, split_cfg), cal, eps)
            else:
                sets, qj = sets_aci(ann, cal, eps)
            ej = json.dumps(eps, sort_keys=True)
        new = ann.copy()
        new["set"] = pd.Series([list(s) for s in sets], dtype=object)
        new["qhat_json"] = qj
        new["eps_json"] = ej
        _write_annotations(new, out / f"{o}.parquet")
        load_owner(store, out / f"{o}.parquet", o, eps or {"true": 0.0, "false": 0.0})
        if (pt.kind == "eps" and abs(pt.value - ref_eps) < 1e-12) or pt.kind == "tau":
            old = [sorted(s) for s in ann["set"]]
            diff = sum(sorted(a) != b for a, b in zip(sets, old))
            checks.append({"point": pt.name, "owner": o, "records": len(ann), "differ_from_stored": int(diff),
                           "note": "must be 0 at the operating eps" if pt.kind == "eps" else
                           "0 only at the owner's tuned tau"})
    return {"point": pt.name, "checks": checks, "seconds": round(time.time() - t0, 1)}


# ------------------------------------------------------------------------------------------- run
def point_cfg(cfg, pt: Point, acq: str, out_root: Path):
    am, ast = dict(cfg.arm_methods), dict(cfg.arm_stores)
    if pt.tag:
        am[pt.arm] = pt.tag
        ast[pt.tag] = str(Path("store/curves") / f"records_{pt.tag}.sqlite")
    return dataclasses.replace(cfg, arms=[pt.arm], acq=[acq], budgets=[], eta_tests=[], arm_methods=am,
                               arm_stores=ast, out_dir=str(out_root / "points" / pt.name))


def run_point_owner(cfg, pt: Point, acq: str, out_root: Path, owner: str) -> dict:
    from cpsedge.harness.rq3 import run_owner

    res = run_owner(point_cfg(cfg, pt, acq, out_root), owner)
    r = res["rows"][0]
    n_p = r.get("n_P_gold") or 0
    row = {k: r.get(k) for k in ROW_COLS if k in r}
    row.update({"point": pt.name, "arm": pt.arm, "param": pt.value, "owner": owner,
                "exrp_unconsented": ((r["exp"] - r["exp_consented"]) / n_p) if n_p else None})
    return {"row": row, "checks": res["checks"], "seconds": res["seconds"]}


# ------------------------------------------------------------------------------------------- H3
def best_at(curve: pd.DataFrame, leak: float, leak_col: str) -> Optional[float]:
    ok = curve[curve[leak_col].notna() & (curve[leak_col] <= leak + 1e-12)]
    return None if ok.empty else float(ok["utility"].max())


def sign_flip_p(d: np.ndarray, n: int = PERMUTATIONS, seed: int = 0) -> Optional[float]:
    d = np.asarray(d, dtype=float)
    d = d[np.isfinite(d)]
    if len(d) == 0:
        return None
    obs = abs(d.mean())
    rng = np.random.default_rng(seed)
    flips = rng.choice([-1.0, 1.0], size=(n, len(d)))
    null = np.abs((flips * d).mean(axis=1))
    return float((1 + (null >= obs - 1e-15).sum()) / (n + 1))


def compare(rows: pd.DataFrame, curve_arm: str, curve_kind: str, base: str, leak_col: str, seed: int) -> tuple:
    cur = rows[(rows["arm"] == curve_arm) & (rows["point"].str.startswith("curve_"))]
    if curve_kind:
        cur = cur[cur["point"].str.contains(curve_kind)]
    b = rows[rows["point"] == base]
    out = []
    for _, r in b.iterrows():
        if r["utility"] is None or pd.isna(r[leak_col]) or pd.isna(r["utility"]):
            continue
        uc = best_at(cur[cur["owner"] == r["owner"]], float(r[leak_col]), leak_col)
        out.append({"comparison": f"{base} vs {curve_arm} curve", "leak": leak_col, "owner": r["owner"],
                    "baseline_leak": float(r[leak_col]), "baseline_utility": float(r["utility"]),
                    "curve_utility_at_leak": uc, "matched": uc is not None,
                    "dominated": (uc is None) or (float(r["utility"]) > uc + 1e-12),
                    "diff": (uc - float(r["utility"])) if uc is not None else None})
    df = pd.DataFrame(out)
    if df.empty:
        return df, {"comparison": f"{base} vs {curve_arm} curve", "leak": leak_col, "owners": 0}
    d = df.loc[df["matched"], "diff"].to_numpy(dtype=float)
    s = {"comparison": f"{base} vs {curve_arm} curve", "leak": leak_col, "owners": int(len(df)),
         "matched": int(df["matched"].sum()), "unmatched": int((~df["matched"]).sum()),
         "dominated_owners": int(df["dominated"].sum()), "dominated_share": float(df["dominated"].mean()),
         "mean_diff": float(d.mean()) if len(d) else None, "median_diff": float(np.median(d)) if len(d) else None,
         "p_signflip": sign_flip_p(d, seed=seed)}
    s["refutes_H3"] = bool(s["dominated_share"] > 0.5)
    return df, s


def h3(rows: pd.DataFrame, seed: int) -> dict:
    from cpsedge.harness.rq2 import holm

    comps = [("FROZEN", "_aci_", "THR-TUNED@main"), ("GEOFENCE-CP", "_mgeo_", "GEOFENCE@main")]
    owners, summ = [], {}
    for leak in ("exrp", "exrp_unconsented"):
        res = []
        for arm, kind, base in comps:
            if base not in set(rows["point"]):
                continue
            df, s = compare(rows, arm, kind, base, leak, seed)
            owners.append(df)
            res.append(s)
        adj = holm([r.get("p_signflip") for r in res])
        for r, a in zip(res, adj):
            r["p_holm"] = a
        summ[leak] = res
    prim = summ.get("exrp", [])
    verdict = {"primary_leak": "exrp", "refuted": any(r.get("refutes_H3") for r in prim),
               "rule": "refuted if a tuned or geofence baseline dominates more than half of the owners "
                       "(more allowed records at equal or lower EXR_{P*}); paper Table 4"}
    # secondary: every tau of the grid against the FROZEN curve
    tau_rows = []
    for p in sorted(set(rows.loc[rows["point"].str.startswith("curve_thr_"), "point"])):
        df, s = compare(rows, "FROZEN", "_aci_", p, "exrp", seed)
        tau_rows.append({**s, "tau_point": p})
    return {"verdict": verdict, "comparisons": summ, "tau": tau_rows,
            "owners_table": pd.concat(owners, ignore_index=True) if owners else pd.DataFrame()}


# ------------------------------------------------------------------------------------------- main
def run_curves(cfg, curves: dict, jobs: int, out_root: Path, skip_build: bool, log=print) -> dict:
    from cpsedge.contracts import load_common

    common = load_common(cfg.common_path)
    eps0 = (common.conformal.get("eps", {}).get(common.protected_attribute) or {})
    eps_false, ref_eps = float(eps0.get("false", 0.05)), float(eps0.get("true", 0.01))
    split_cfg = dict(common.conformal.get("split", {}))
    pts = curve_points(cfg, curves)
    acq = str(curves.get("acq", "COST"))
    out_root.mkdir(parents=True, exist_ok=True)
    checks, rows, run_checks, errors = [], [], [], {}
    pool = ProcessPoolExecutor(max_workers=jobs) if jobs > 1 else None

    def submit(fn, *a):
        if pool:
            return pool.submit(fn, *a)

        class F:
            def __init__(self):
                try:
                    self.v, self.e = fn(*a), None
                except Exception as e:  # noqa: BLE001
                    self.v, self.e = None, e

            def result(self):
                if self.e:
                    raise self.e
                return self.v
        return F()

    try:
        if not skip_build:
            futs = {submit(build_point, cfg, p, cfg.owners, eps_false, split_cfg, ref_eps): p for p in pts if p.tag}
            for fu in (as_completed(futs) if pool else futs):
                p = futs[fu]
                try:
                    r = fu.result()
                    checks += r["checks"]
                    log(f"built {p.name} in {r['seconds']} s")
                except Exception as e:  # noqa: BLE001
                    errors[f"build {p.name}"] = f"{type(e).__name__}: {e}"
                    log(f"build {p.name} FAILED: {errors[f'build {p.name}']}")
        futs = {submit(run_point_owner, cfg, p, acq, out_root, o): (p, o) for p in pts for o in cfg.owners
                if f"build {p.name}" not in errors}
        n = len(futs)
        for i, fu in enumerate(as_completed(futs) if pool else futs, 1):
            p, o = futs[fu]
            try:
                r = fu.result()
                rows.append(r["row"])
                run_checks += [{**c, "point": p.name} for c in r["checks"]]
                if i % 25 == 0 or i == n:
                    log(f"[{i}/{n}] cells done")
            except Exception as e:  # noqa: BLE001
                errors[f"{p.name} {o}"] = f"{type(e).__name__}: {e}"
                log(f"{p.name} {o} FAILED: {errors[f'{p.name} {o}']}")
    finally:
        if pool:
            pool.shutdown()
    df = pd.DataFrame(rows, columns=ROW_COLS).sort_values(["arm", "point", "owner"]).reset_index(drop=True)
    paths = {"curves": out_root / "curves.csv", "build_check": out_root / "build_check.csv",
             "h3_owners": out_root / "h3_owners.csv", "h3_tau": out_root / "h3_tau.csv",
             "summary": out_root / "h3_summary.json"}
    df.to_csv(paths["curves"], index=False, lineterminator="\n")
    pd.DataFrame(checks).to_csv(paths["build_check"], index=False, lineterminator="\n")
    res = h3(df, common.seed) if len(df) else {"verdict": None, "comparisons": {}, "tau": [],
                                                "owners_table": pd.DataFrame()}
    res["owners_table"].to_csv(paths["h3_owners"], index=False, lineterminator="\n")
    pd.DataFrame(res["tau"]).to_csv(paths["h3_tau"], index=False, lineterminator="\n")
    bad_ref = [c for c in checks if c["note"].startswith("must") and c["differ_from_stored"]]
    outside = [c for c in run_checks if c.get("value")]
    pooled = (df.groupby(["arm", "point", "param"], dropna=False)
              .agg(owners=("owner", "nunique"), returned=("returned_allowed", "sum"), allowed=("gold_allowed", "sum"),
                   exp=("exp", "sum"), consented=("exp_consented", "sum"), wrong=("wrong_releases", "sum"),
                   P=("n_P_gold", "sum"), prompts=("prompts", "sum")).reset_index())
    pooled["utility_pooled"] = pooled["returned"] / pooled["allowed"]
    pooled["exrp_pooled"] = pooled["exp"] / pooled["P"]
    summary = {"verdict": res["verdict"], "comparisons": res["comparisons"],
               "reference_check": {"records_differing": int(sum(c["differ_from_stored"] for c in bad_ref)),
                                   "owners": sorted({c["owner"] for c in bad_ref})},
               "outside_L_unconsented_nonzero": outside, "errors": errors,
               "points": [dataclasses.asdict(p) for p in pts], "pooled": pooled.to_dict(orient="records"),
               "config_sha256": cfg.config_sha256, "version": cfg.version, "owners": cfg.owners}
    paths["summary"].write_text(json.dumps(summary, indent=1, default=str) + "\n", encoding="utf-8", newline="\n")
    return {"paths": paths, "summary": summary, "errors": errors, "pooled": pooled}


def print_summary(res: dict) -> None:
    pd.set_option("display.width", 160)
    p = res["pooled"][["arm", "point", "owners", "utility_pooled", "exrp_pooled", "exp", "consented", "wrong",
                       "prompts"]]
    print(p.to_string(index=False, float_format=lambda x: f"{x:.4f}"))
    s = res["summary"]
    for leak, comps in s["comparisons"].items():
        for c in comps:
            print(f"[{leak}] {c['comparison']}: dominated {c.get('dominated_owners')}/{c.get('owners')} "
                  f"(unmatched {c.get('unmatched')}), mean diff {c.get('mean_diff')}, p {c.get('p_signflip')}, "
                  f"Holm {c.get('p_holm')}")
    print("H3:", s["verdict"])
    print("reference check:", s["reference_check"])
    if s["outside_L_unconsented_nonzero"]:
        print("CONTRACT: outside_L_unconsented > 0 in", len(s["outside_L_unconsented_nonzero"]), "cells")
    if s["errors"]:
        print("errors:", s["errors"])


def main(argv=None) -> int:
    from cpsedge.contracts.config import read_yaml
    from cpsedge.harness.rq3 import load_rq3_config

    ap = argparse.ArgumentParser(prog="cpsedge.harness.rq3_curves")
    ap.add_argument("--config", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--owners", default=None, help="comma-separated subset (smoke test)")
    ap.add_argument("--skip-build", action="store_true", help="reuse data/annotations/curve_* and store/curves/")
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--purpose", default="")
    a = ap.parse_args(argv)
    cfg = load_rq3_config(a.config, owners_override=a.owners.split(",") if a.owners else None)
    curves = read_yaml(a.config).get("curves")
    if not curves:
        print(f"{a.config}: no curves block", file=sys.stderr)
        return 2
    out_root = Path(cfg.out_dir + "_curves" + ("_subset" if a.owners else "")) / cfg.version
    if a.no_bundle:
        res = run_curves(cfg, curves, a.jobs, out_root, a.skip_build)
        print_summary(res)
        return 4 if res["errors"] else 0
    from cpsedge.harness import RunBundle

    kind = f"rq3curves-{cfg.stage}" + ("-subset" if a.owners else "")
    with RunBundle(kind, cfg.version, argv=["python", "-m", "cpsedge.harness.rq3_curves", *sys.argv[1:]],
                   purpose=a.purpose) as b:
        for c in (a.config, cfg.common_path, "configs/PREREG_v1.0.md", "configs/FROZEN.sha256"):
            if Path(c).exists():
                b.add_config(c)
        b.add_input(cfg.owners_csv)
        res = run_curves(cfg, curves, a.jobs, out_root, a.skip_build)
        print_summary(res)
        for pth in res["paths"].values():
            b.add_result(pth, "tables")
        for k, e in res["errors"].items():
            b.skip(k, e)
        b.meta.update({"stage": f"rq3curves.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners,
                       "curves": curves})
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 4 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
