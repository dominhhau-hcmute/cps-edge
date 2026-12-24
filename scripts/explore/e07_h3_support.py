"""E07: support tables for H3 on W2 from the existing rq3curves bundle (no rerun). Spec E07.

    uv run python scripts/explore/e07_h3_support.py

Reads <bundle>/results/tables/{curves.csv, h3_owners.csv, h3_summary.json}. Writes results/explore/e07/
E07_flow.csv, E07_owners.csv, E07_reverse.csv, E07_tests.csv, E07_checks.csv (and E07_curves_pooled.png with --plot).
Exit 4 when an input or reproduction check fails.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

TOL = 1e-12
LEAKS = ("exrp", "exrp_unconsented")
FWD = [("THR-TUNED", "FROZEN", "_aci_", "THR-TUNED@main"), ("GEOFENCE", "GEOFENCE-CP", "_mgeo_", "GEOFENCE@main")]
PAPER = {"THR-TUNED": {"owners": 19, "matched": 12, "unmatched": 7, "more": 4, "tie": 6, "less": 2,
                       "p_exact": 0.375, "p_holm": 0.375},
         "GEOFENCE": {"owners": 19, "matched": 19, "p_exact": 0.0625, "p_holm": 0.125}}
SEED = 20261106


def sign_flip_exact(d: Sequence[float], mc_n: int = 200_000, seed: int = SEED, max_exact: int = 20
                    ) -> tuple[Optional[float], str]:
    """Two-sided sign-flip p of |mean(d)|. Exact enumeration of the 2^n signs (no +1) when n <= max_exact
    (zeros dropped first: they do not change the statistic's ordering); Monte Carlo (+1 rule) above."""
    d = np.asarray([x for x in d if x is not None and np.isfinite(x)], dtype=float)
    if len(d) == 0:
        return None, ""
    nz = d[np.abs(d) > 0]
    if len(nz) == 0:
        return 1.0, "exact"
    obs = abs(d.mean())
    if len(nz) <= max_exact:
        signs = np.array(list(itertools.product((-1.0, 1.0), repeat=len(nz))))
        null = np.abs((signs * nz).sum(axis=1) / len(d))
        return float((null >= obs - 1e-15).mean()), "exact"
    rng = np.random.default_rng(seed)
    flips = rng.choice([-1.0, 1.0], size=(mc_n, len(d)))
    null = np.abs((flips * d).mean(axis=1))
    return float((1 + (null >= obs - 1e-15).sum()) / (mc_n + 1)), "monte_carlo"


def _eqf(a, b) -> bool:
    a_na = a is None or (isinstance(a, float) and math.isnan(a)) or (isinstance(a, str) and a == "")
    b_na = b is None or (isinstance(b, float) and math.isnan(b)) or (isinstance(b, str) and b == "")
    if a_na or b_na:
        return a_na and b_na
    if isinstance(a, (bool, np.bool_)) or isinstance(b, (bool, np.bool_)) or str(a) in ("True", "False"):
        return str(a) == str(b)
    return abs(float(a) - float(b)) <= TOL


def main(argv=None) -> int:
    from cpsedge.harness.rq2 import holm
    from cpsedge.harness.rq3_curves import compare, sign_flip_p
    from cpsedge.harness import read_owner_file

    ap = argparse.ArgumentParser(prog="e07_h3_support")
    ap.add_argument("--bundle", default="results/bundles/20261126T211310-v0.2.0-rq3curves-confirm")
    ap.add_argument("--out", default="results/explore/e07")
    ap.add_argument("--plot", action="store_true")
    a = ap.parse_args(argv)
    tab = Path(a.bundle) / "results" / "tables"
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    checks = []

    def ck(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    # ---- input checks
    summ = json.loads((tab / "h3_summary.json").read_text(encoding="utf-8"))
    ck("h3_summary.errors empty", not summ.get("errors"), summ.get("errors"))
    rc = summ.get("reference_check", {}) or {}
    ck("reference_check.records_differing = 0", rc.get("records_differing", 0) == 0, rc.get("records_differing"))
    ck("outside_L_unconsented_nonzero empty", not summ.get("outside_L_unconsented_nonzero"),
       summ.get("outside_L_unconsented_nonzero"))
    rows = pd.read_csv(tab / "curves.csv")
    owners_conf = read_owner_file(Path("configs/confirm_owners.txt"))
    n_own = rows["owner"].nunique()
    ck("curves.csv: 34 owners x 17 points = 578 rows, no duplicate (owner, point)",
       len(rows) == 578 and n_own == 34 and not rows.duplicated(["owner", "point"]).any(),
       f"{len(rows)} rows, {n_own} owners, {int(rows.duplicated(['owner', 'point']).sum())} duplicates")
    if not all(c["ok"] for c in checks):
        pd.DataFrame(checks).to_csv(out / "E07_checks.csv", index=False, lineterminator="\n")
        print("STOP: input checks failed", [c for c in checks if not c["ok"]])
        return 4
    owners_all = sorted(set(rows["owner"]) | {o for o in owners_conf if o in set(rows["owner"])})

    # ---- forward: recompute compare(), match the bundle's h3_owners.csv
    ref = pd.read_csv(tab / "h3_owners.csv")
    fwd, flow, test_rows = [], [], []
    for leak in LEAKS:
        fam = []
        for name, arm, kind, base in FWD:
            df, s = compare(rows, arm, kind, base, leak, SEED)
            df = df.copy()
            assert not (df["matched"] & df["diff"].isna()).any(), "matched with NaN diff"
            fwd.append(df.assign(name=name))
            d = df.loc[df["matched"], "diff"].to_numpy(float)
            p, meth = sign_flip_exact(d)
            fam.append({"comparison": name, "direction": "forward", "leak": leak, "family": f"forward_{leak}",
                        "n_matched": int(df["matched"].sum()), "n_nonzero": int((np.abs(d) > TOL).sum()),
                        "mean_diff": float(d.mean()) if len(d) else "", "median_diff": float(np.median(d)) if len(d) else "",
                        "p_value": p if p is not None else "", "method": meth,
                        "p_mc_check": sign_flip_p(d, n=200_000, seed=SEED) if len(d) else "",
                        "dominated_share": s.get("dominated_share", "")})
            # flow
            b = rows[rows["point"] == base].set_index("owner")
            steps = [("1 confirmatory owners", owners_all, "")]
            s2 = [o for o in owners_all if o in b.index]
            steps.append(("2 baseline row present", s2, "no baseline row"))
            s3 = [o for o in s2 if pd.notna(b.at[o, "n_P_gold"]) and b.at[o, "n_P_gold"] > 0]
            steps.append(("3 n_P_gold > 0", s3, "P* empty under W2"))
            s4 = [o for o in s3 if pd.notna(b.at[o, leak]) and pd.notna(b.at[o, "utility"])]
            steps.append((f"4 {leak} and utility defined", s4, "leak or utility undefined"))
            dm = df.set_index("owner")
            s5 = [o for o in s4 if o in dm.index and bool(dm.at[o, "matched"])]
            steps.append(("5 matched", s5, "no curve point at leak <= baseline leak (counts as baseline wins)"))
            more = [o for o in s5 if dm.at[o, "diff"] < -TOL]
            tie = [o for o in s5 if abs(dm.at[o, "diff"]) <= TOL]
            less = [o for o in s5 if dm.at[o, "diff"] > TOL]
            steps += [("6a baseline returns more", more, ""), ("6b tie", tie, ""), ("6c baseline returns less", less, "")]
            for st, lst, why in steps:
                flow.append({"comparison": name, "direction": "forward", "leak": leak, "step": st, "owners": len(lst),
                             "reason": why})
            if leak == "exrp":
                pp = PAPER[name]
                got = {"owners": len(s4), "matched": len(s5), "unmatched": len(s4) - len(s5), "more": len(more),
                       "tie": len(tie), "less": len(less)}
                diffs = {k: (got[k], v) for k, v in pp.items() if k in got and got[k] != v}
                ck(f"{name} exrp flow = paper numbers", not diffs, diffs or "equal")
        adj = holm([r["p_value"] if r["p_value"] != "" else None for r in fam])
        for r, h in zip(fam, adj):
            r["p_holm"] = h if h is not None else ""
        test_rows += fam
    fw = pd.concat(fwd, ignore_index=True)
    # reproduction of h3_owners.csv
    key = ["comparison", "leak", "owner"]
    m = fw.drop(columns=["name"]).merge(ref, on=key, how="outer", suffixes=("_new", "_ref"), indicator=True)
    unmatched_keys = int((m["_merge"] != "both").sum())
    both = m[m["_merge"] == "both"]
    cols = [c for c in ref.columns if c not in key]
    bad = {c: int(sum(not _eqf(x, y) for x, y in zip(both[f"{c}_new"], both[f"{c}_ref"]))) for c in cols}
    bad = {c: v for c, v in bad.items() if v}
    ck("compare() from curves.csv = h3_owners.csv of the bundle", unmatched_keys == 0 and not bad,
       f"{unmatched_keys} unmatched keys, {bad or 'all equal'}")
    for r in test_rows:
        if r["leak"] == "exrp":
            pp = PAPER[r["comparison"]]
            ck(f"{r['comparison']} exrp p_exact = {pp['p_exact']}, p_holm = {pp['p_holm']}",
               r["p_value"] != "" and abs(r["p_value"] - pp["p_exact"]) < 1e-9 and abs(r["p_holm"] - pp["p_holm"]) < 1e-9,
               f"{r['p_value']}, {r['p_holm']}")
        if r["p_value"] != "" and r["p_mc_check"] != "":
            ck(f"{r['comparison']} {r['leak']}: |p_exact - p_MC| < 0.01", abs(r["p_value"] - r["p_mc_check"]) < 0.01,
               f"{r['p_value']} vs {r['p_mc_check']}")
    # owners table with reasons
    own = fw.rename(columns={"name": "comparison_short"})
    own["tie"] = own["matched"] & (own["diff"].abs() <= TOL)
    own["excluded_reason"] = np.where(~own["matched"], "unmatched (baseline wins in the H3 rule)", "")
    own.to_csv(out / "E07_owners.csv", index=False, lineterminator="\n")

    # ---- reverse: frozen operating point vs the competitor's curve
    rev, rev_tests = [], []
    for leak in LEAKS:
        fam = []
        df, _ = compare(rows, "THR-TUNED", "_thr_", "curve_aci_e0.01", leak, SEED)
        d = df.loc[df["matched"], "diff"].to_numpy(float)
        p, meth = sign_flip_exact(d)
        rev.append(df.assign(name="THR-TUNED", kind="curve_thr vs FROZEN e0.01"))
        fam.append({"comparison": "THR-TUNED", "direction": "reverse", "leak": leak, "family": f"reverse_{leak}",
                    "n_matched": int(df["matched"].sum()), "n_nonzero": int((np.abs(d) > TOL).sum()),
                    "mean_diff": float(d.mean()) if len(d) else "", "median_diff": float(np.median(d)) if len(d) else "",
                    "p_value": p if p is not None else "", "method": meth,
                    "dominated_share": float(df["dominated"].mean()) if len(df) else ""})
        # GEOFENCE: direct comparison curve_mgeo_e0.01 vs GEOFENCE@main
        fz = rows[rows["point"] == "curve_mgeo_e0.01"].set_index("owner")
        gb = rows[rows["point"] == "GEOFENCE@main"].set_index("owner")
        g_rows = []
        for o in fz.index:
            if o not in gb.index or pd.isna(fz.at[o, leak]) or pd.isna(fz.at[o, "utility"]):
                continue
            ok = pd.notna(gb.at[o, leak]) and pd.notna(gb.at[o, "utility"]) and gb.at[o, leak] <= fz.at[o, leak] + TOL
            uc = float(gb.at[o, "utility"]) if ok else None
            g_rows.append({"comparison": "curve_mgeo_e0.01 vs GEOFENCE@main (direct)", "leak": leak, "owner": o,
                           "baseline_leak": float(fz.at[o, leak]), "baseline_utility": float(fz.at[o, "utility"]),
                           "curve_utility_at_leak": uc, "matched": ok,
                           "dominated": (not ok) or (float(fz.at[o, "utility"]) > uc + TOL),
                           "diff": (uc - float(fz.at[o, "utility"])) if ok else None})
        gdf = pd.DataFrame(g_rows)
        rev.append(gdf.assign(name="GEOFENCE", kind="direct"))
        d = gdf.loc[gdf["matched"], "diff"].to_numpy(float) if len(gdf) else np.array([])
        p, meth = sign_flip_exact(d)
        fam.append({"comparison": "GEOFENCE", "direction": "reverse", "leak": leak, "family": f"reverse_{leak}",
                    "n_matched": int(gdf["matched"].sum()) if len(gdf) else 0, "n_nonzero": int((np.abs(d) > TOL).sum()),
                    "mean_diff": float(d.mean()) if len(d) else "", "median_diff": float(np.median(d)) if len(d) else "",
                    "p_value": p if p is not None else "", "method": meth,
                    "dominated_share": float(gdf["dominated"].mean()) if len(gdf) else ""})
        adj = holm([r["p_value"] if r["p_value"] != "" else None for r in fam])
        for r, h in zip(fam, adj):
            r["p_holm"] = h if h is not None else ""
        rev_tests += fam
        # descriptive: FROZEN e0.01 vs THR-TUNED@main directly (no family)
        tb = rows[rows["point"] == "THR-TUNED@main"].set_index("owner")
        fa = rows[rows["point"] == "curve_aci_e0.01"].set_index("owner")
        dd = []
        for o in fa.index:
            if o in tb.index and pd.notna(fa.at[o, leak]) and pd.notna(tb.at[o, leak]) and pd.notna(tb.at[o, "utility"]) \
                    and pd.notna(fa.at[o, "utility"]) and tb.at[o, leak] <= fa.at[o, leak] + TOL:
                dd.append(float(tb.at[o, "utility"]) - float(fa.at[o, "utility"]))
        dd = np.array(dd)
        p, meth = sign_flip_exact(dd)
        rev_tests.append({"comparison": "THR-TUNED@main vs FROZEN e0.01 (direct)", "direction": "reverse", "leak": leak,
                          "family": "descriptive", "n_matched": len(dd), "n_nonzero": int((np.abs(dd) > TOL).sum()),
                          "mean_diff": float(dd.mean()) if len(dd) else "",
                          "median_diff": float(np.median(dd)) if len(dd) else "",
                          "p_value": p if p is not None else "", "method": meth, "p_holm": ""})
    rv = pd.concat(rev, ignore_index=True)
    with (out / "E07_reverse.csv").open("w", encoding="utf-8", newline="\n") as f:
        f.write("# reverse direction: baseline_* = frozen operating point (curve_aci_e0.01 / curve_mgeo_e0.01); "
                "curve_utility_at_leak = best competitor point at leak <= that; diff > 0 means THR / GEOFENCE returns more\n")
        rv.to_csv(f, index=False, lineterminator="\n")
    tests = pd.DataFrame(test_rows + rev_tests)
    tests.to_csv(out / "E07_tests.csv", index=False, lineterminator="\n")
    pd.DataFrame(flow).to_csv(out / "E07_flow.csv", index=False, lineterminator="\n")

    if a.plot:
        try:
            import matplotlib
            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            r = rows.copy()
            r["leak_unc"] = r["exp"] - r["exp_consented"]
            g = r.groupby("point").agg(ra=("returned_allowed", "sum"), ga=("gold_allowed", "sum"),
                                       lu=("leak_unc", "sum"), npg=("n_P_gold", "sum")).reset_index()
            g["u"], g["x"] = g["ra"] / g["ga"], g["lu"] / g["npg"]
            fig, ax = plt.subplots(figsize=(5, 3.4))
            for pre, lab, mk in (("curve_aci_", "FROZEN (ε curve)", "o-"), ("curve_thr_", "THR-TUNED (τ curve)", "s--"),
                                 ("curve_mgeo_", "GEOFENCE-CP (ε curve)", "^-")):
                s = g[g["point"].str.startswith(pre)].sort_values("x")
                ax.plot(s["x"], s["u"], mk, label=lab, ms=4)
            for p_, mk in (("THR-TUNED@main", "kx"), ("GEOFENCE@main", "k+")):
                s = g[g["point"] == p_]
                ax.plot(s["x"], s["u"], mk, ms=8, label=p_)
            ax.set_xlabel("pooled leak without consent (exposed / |P*|)")
            ax.set_ylabel("pooled utility (returned / allowed)")
            ax.legend(fontsize=7)
            fig.tight_layout()
            fig.savefig(out / "E07_curves_pooled.png", dpi=200)
        except Exception as e:
            ck("plot (optional)", True, f"skipped: {e}")

    ckd = pd.DataFrame(checks)
    ckd.to_csv(out / "E07_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    print(pd.DataFrame(flow)[lambda x: x.leak == "exrp"].to_string(index=False))
    print()
    print(tests.drop(columns=[c for c in ("p_mc_check",) if c in tests]).to_string(index=False))
    failed = ckd[~ckd["ok"]]
    print(f"\nchecks: {len(ckd) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
