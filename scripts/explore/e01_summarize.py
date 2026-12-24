"""E01 / E09: pool evidence.csv with the RQ1 and RQ3 runs of every tag and run the checks of E01 §8.

    uv run python scripts/explore/e01_summarize.py \
        --ref-rq1 results/bundles/20261126T175219-v0.2.0-rq1-confirm \
        --ref-rq3 results/bundles/20261126T182250-v0.2.0-rq3-confirm
    uv run python scripts/explore/e01_summarize.py --exp e09          (no reference comparison for E09)

Writes results/explore/<exp>/E01_summary.csv (E09_summary.csv), <exp>_owners.csv and <exp>_checks.csv.
Exit code 0 only if every check passes (bound_ok everywhere, outside_L = 0 on W1/W3a, outside_L_unconsented = 0 on
W2, L of evidence.csv = L_size of each tag's RQ1 run, and, for E01, e01_delay60_goff = the confirmatory FROZEN rows).
`within_bound_d60` may be False: it is a result, counted per tag.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SKIP_COLS = {"config_sha256", "evidence_method"}
KEYS = {"exposure": ["owner", "arm", "workload", "R"], "tradeoff": ["owner", "arm", "acq", "budget", "eta_test"]}


def _csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", np.nan), errors="coerce")


def compare_rows(new: pd.DataFrame, ref: pd.DataFrame, keys: list[str], label: str) -> list[dict]:
    """E01 §8 / file 00 §5.2: compare by column name and key, every key exactly once on each side."""
    out = []
    for side, df in (("new", new), ("ref", ref)):
        dup = df.duplicated(keys).sum()
        if dup:
            out.append({"check": f"{label}: duplicated keys ({side})", "ok": False, "detail": int(dup)})
    m = new.merge(ref, on=keys, how="outer", suffixes=("_new", "_ref"), indicator=True)
    only = m[m["_merge"] != "both"]
    out.append({"check": f"{label}: keys on both sides", "ok": only.empty,
                "detail": f"{len(new)} new, {len(ref)} ref, {len(only)} unmatched"})
    cols = sorted((set(new.columns) & set(ref.columns)) - set(keys) - SKIP_COLS)
    both = m[m["_merge"] == "both"]
    bad = {c: int((both[f"{c}_new"] != both[f"{c}_ref"]).sum()) for c in cols}
    bad = {c: v for c, v in bad.items() if v}
    out.append({"check": f"{label}: equal values (version included)", "ok": not bad, "detail": bad or "all equal"})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="e01_summarize")
    ap.add_argument("--exp", choices=["e01", "e09"], default="e01")
    ap.add_argument("--ref-rq1", help="confirmatory RQ1 bundle dir (E01 reproduction check)")
    ap.add_argument("--ref-rq3", help="confirmatory RQ3 bundle dir (E01 reproduction check)")
    a = ap.parse_args(argv)
    root = Path("results/explore") / a.exp
    ev = _csv(root / "evidence.csv")
    checks: list[dict] = []
    owner_rows, summ = [], []
    for tag, e in ev.groupby("tag", sort=False):
        rq1 = root / "rq1" / tag / "0.2.0"
        rq3 = root / "rq3" / tag / "0.2.0"
        ex = _csv(rq1 / "exposure.csv")
        ex = ex[ex["arm"] == "FROZEN"]
        Lp = _csv(rq1 / "L_per_owner.csv")
        tr = _csv(rq3 / "tradeoff.csv")
        tr = tr[(tr["arm"] == "FROZEN") & (tr["acq"] == "COST") & (tr["budget"] == "") &
                (_num(tr["eta_test"]).fillna(0) == 0)]
        bu = _csv(rq3 / "burden.csv")
        bu = bu[(bu["arm"] == "FROZEN") & (bu["acq"] == "COST") & (bu["budget"] == "") &
                (_num(bu["eta_test"]).fillna(0) == 0)]
        owners = list(e["owner"])
        # ---- checks
        for w in ("W1", "W3a"):
            x = ex[ex["workload"] == w]
            checks.append({"check": f"{tag}: {w} rows = owners", "ok": len(x) == len(owners), "detail": len(x)})
            o = int(_num(x["outside_L"]).sum())
            checks.append({"check": f"{tag}: {w} outside_L = 0", "ok": o == 0, "detail": o})
        checks.append({"check": f"{tag}: W2 rows = owners", "ok": len(tr) == len(owners), "detail": len(tr)})
        o = int(_num(tr["outside_L_unconsented"]).sum())
        checks.append({"check": f"{tag}: W2 outside_L_unconsented = 0", "ok": o == 0, "detail": o})
        lm = e[["owner", "L"]].merge(Lp[["owner", "L_size"]], on="owner", how="left")
        diff = lm[lm["L"] != lm["L_size"]]
        checks.append({"check": f"{tag}: L (evidence) = L_size (RQ1 L_per_owner)", "ok": diff.empty,
                       "detail": diff.to_dict("records") if not diff.empty else "all equal"})
        bok = (e["bound_ok"] == "True").all()
        checks.append({"check": f"{tag}: bound_ok everywhere", "ok": bool(bok),
                       "detail": list(e.loc[e["bound_ok"] != "True", "owner"])})
        # ---- per owner
        per = e.copy()
        for w in ("W1", "W3a"):
            x = ex[ex["workload"] == w][["owner", "exp", "outside_L"]].rename(
                columns={"exp": f"exp_{w}", "outside_L": f"outside_L_{w}"})
            per = per.merge(x, on="owner", how="left")
        t2 = tr[["owner", "returned_allowed", "gold_allowed", "utility", "withhold_rate", "requested", "exp",
                 "exp_consented", "outside_L_unconsented"]].rename(
            columns={c: f"{c}_W2" for c in ("returned_allowed", "gold_allowed", "utility", "withhold_rate",
                                            "requested", "exp", "exp_consented", "outside_L_unconsented")})
        per = per.merge(t2, on="owner", how="left").merge(
            bu[["owner", "prompts"]].rename(columns={"prompts": "prompts_W2"}), on="owner", how="left")
        owner_rows.append(per)
        # ---- pooled row (E01 §5)
        n = lambda c: _num(e[c])                                     # noqa: E731
        nt, nh = n("n_test").sum(), n("n_H").sum()
        cov = n("coverage_true") * n("n_H")
        row = {"tag": tag, "schedule": e["schedule"].iloc[0], "guard_d": e["guard_d"].iloc[0],
               "guard_mode": e["guard_mode"].iloc[0], "owners": len(e)}
        for c in ("n_test", "n_test_days", "n_H", "n_labels_used", "L", "guard_records", "guard_forced_false",
                  "guard_forced_true", "pending_end", "pending_unlabelled_end", "n_two_valued", "n_withheld_eligible",
                  "n_withheld_labelled", "added_best_guess"):
            row[c] = n(c).sum(min_count=1)
        row["labels_per_day"] = row["n_labels_used"] / row["n_test_days"]
        row["L_rate"] = row["L"] / nh if nh else None
        row["d_L"] = n("d_L").max()
        row["bound_ok"] = bool(bok)
        row["within_bound_d60"] = int((e["within_bound_d60"] == "True").sum())
        row["owners_guard_fired"] = int((e["first_guard_t_utc"] != "").sum())
        row["guard_share"] = row["guard_records"] / nt if nt else None
        row["false_singleton_share"] = (n("false_singleton_share") * n("n_test")).sum() / nt if nt else None
        row["coverage_true"] = cov.sum() / n("n_H")[cov.notna()].sum() if cov.notna().any() else None
        row["exp_W1"] = _num(ex.loc[ex["workload"] == "W1", "exp"]).sum()
        row["exp_W3a"] = _num(ex.loc[ex["workload"] == "W3a", "exp"]).sum()
        row["outside_L_W1"] = _num(ex.loc[ex["workload"] == "W1", "outside_L"]).sum()
        row["outside_L_W3a"] = _num(ex.loc[ex["workload"] == "W3a", "outside_L"]).sum()
        ga = _num(tr["gold_allowed"]).sum()
        row["utility_W2_COST"] = _num(tr["returned_allowed"]).sum() / ga if ga else None
        rq = _num(tr["requested"])
        row["withhold_rate_W2_weighted"] = (_num(tr["withhold_rate"]) * rq).sum() / rq.sum() if rq.sum() else None
        row["prompts_W2"] = _num(bu["prompts"]).sum()
        row["exp_W2"] = _num(tr["exp"]).sum()
        row["exp_consented_W2"] = _num(tr["exp_consented"]).sum()
        row["outside_L_unconsented_W2"] = _num(tr["outside_L_unconsented"]).sum()
        summ.append(row)

    # ---- reproduction against the confirmatory bundles (E01 only)
    if a.exp == "e01":
        if not (a.ref_rq1 and a.ref_rq3):
            checks.append({"check": "reference bundles given", "ok": False, "detail": "pass --ref-rq1 and --ref-rq3"})
        else:
            tag = "e01_delay60_goff"
            new1 = _csv(root / "rq1" / tag / "0.2.0" / "exposure.csv")
            ref1 = _csv(Path(a.ref_rq1) / "results" / "tables" / "exposure.csv")
            sel = lambda d: d[(d["arm"] == "FROZEN") & d["workload"].isin(["W1", "W3a"])]   # noqa: E731
            checks += compare_rows(sel(new1), sel(ref1), KEYS["exposure"], f"{tag} RQ1 vs confirm")
            new3 = _csv(root / "rq3" / tag / "0.2.0" / "tradeoff.csv")
            ref3 = _csv(Path(a.ref_rq3) / "results" / "tables" / "tradeoff.csv")
            sel3 = lambda d: d[(d["arm"] == "FROZEN") & (d["acq"] == "COST") & (d["budget"] == "") &  # noqa: E731
                               (_num(d["eta_test"]).fillna(0) == 0)]
            checks += compare_rows(sel3(new3), sel3(ref3), KEYS["tradeoff"], f"{tag} RQ3 vs confirm")

    name = "E01" if a.exp == "e01" else "E09"
    pd.DataFrame(summ).to_csv(root / f"{name}_summary.csv", index=False, lineterminator="\n")
    pd.concat(owner_rows, ignore_index=True).to_csv(root / f"{name}_owners.csv", index=False, lineterminator="\n")
    ck = pd.DataFrame(checks)
    ck.to_csv(root / f"{name}_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 200)
    print(pd.DataFrame(summ)[["tag", "L", "d_L", "within_bound_d60", "owners_guard_fired", "guard_share",
                              "exp_W1", "exp_W3a", "utility_W2_COST", "prompts_W2"]].to_string(index=False))
    failed = ck[~ck["ok"].astype(bool)]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
