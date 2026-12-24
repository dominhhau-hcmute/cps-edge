"""E06b: strict vs lenient labels, recalibrated ACI (spec E06 §4).

    uv run python scripts/explore/e06b_compare.py

Compares data/annotations/aci (strict) with data_lenient/annotations/aci (lenient) per owner. Writes
results/explore/e06/E06b_lenient.csv and E06b_checks.csv. Exit 4 when the test parts or the positive minutes differ
(data_lenient not built from the same source), or the strict L total differs from the confirmatory bundle.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

OUT = Path("results/explore/e06")


def load(p: Path) -> pd.DataFrame:
    df = pd.read_parquet(p, columns=["record_id", "t_utc", "true_value", "set"]).drop_duplicates("record_id")
    tv = df["true_value"].astype(str).str.lower()
    df["lab"] = tv.where(tv.isin(["true", "false"]), "")
    df["st"] = df["set"].map(lambda s: tuple(sorted(str(x) for x in s)))
    return df.set_index("record_id")


def stats(df: pd.DataFrame) -> dict:
    home = df["lab"] == "true"
    has_true = df["st"].map(lambda s: "true" in s)
    n_H = int(home.sum())
    L = int((home & ~has_true).sum())
    return {"n_test": len(df), "n_H": n_H, "L": L, "L_rate": L / n_H if n_H else "",
            "coverage_true": float(has_true[home].mean()) if n_H else "",
            "false_singleton_share": float((df["st"] == ("false",)).mean()) if len(df) else ""}


def main(argv=None) -> int:
    from cpsedge.harness import read_owner_file
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref-rq1", default="results/bundles/20261126T175219-v0.2.0-rq1-confirm")
    a = ap.parse_args(argv)
    owners = read_owner_file(Path("configs/confirm_owners.txt"))
    rows, checks, bad_split, bad_pos, missing = [], [], [], [], []
    for o in owners:
        ps, pl = Path("data/annotations/aci") / f"{o}.parquet", Path("data_lenient/annotations/aci") / f"{o}.parquet"
        if not ps.exists():
            continue
        if not pl.exists():
            missing.append(o)
            continue
        s, l = load(ps), load(pl)
        if set(s["t_utc"]) != set(l["t_utc"]):
            bad_split.append(o)
        common = s.index.intersection(l.index)
        if set(s.index[s["lab"] == "true"]) != set(l.index[l["lab"] == "true"]):
            bad_pos.append(o)
        new_neg = common[(l.loc[common, "lab"] == "false") & (s.loc[common, "lab"] == "")]
        both_neg = common[(l.loc[common, "lab"] == "false") & (s.loc[common, "lab"] == "false")]
        for rule, df in (("strict", s), ("lenient", l)):
            r = {"owner": o, "label_rule": rule, **stats(df), "n_common_test": len(common), "n_new_neg": len(new_neg),
                 "false_singleton_new_neg": int((df.loc[new_neg, "st"] == ("false",)).sum()),
                 "n_both_neg": len(both_neg),
                 "false_singleton_both_neg": int((df.loc[both_neg, "st"] == ("false",)).sum()),
                 "coverage_true_on_strict_pos": stats(df.loc[s.index[s["lab"] == "true"].intersection(df.index)])["coverage_true"]}
            rows.append(r)
    checks.append({"check": "every strict owner has a lenient annotation", "ok": not missing, "detail": missing or "ok"})
    checks.append({"check": "test minutes (t_utc) identical", "ok": not bad_split, "detail": bad_split or "ok"})
    checks.append({"check": "positive minutes identical", "ok": not bad_pos, "detail": bad_pos or "ok"})
    df = pd.DataFrame(rows)
    tot = []
    for rule, g in df.groupby("label_rule", sort=False):
        n_H, L, n_test = g["n_H"].sum(), g["L"].sum(), g["n_test"].sum()
        tot.append({"owner": "ALL", "label_rule": rule, "n_test": n_test, "n_H": n_H, "L": L,
                    "L_rate": L / n_H if n_H else "", "n_common_test": g["n_common_test"].sum(),
                    "n_new_neg": g["n_new_neg"].sum(), "false_singleton_new_neg": g["false_singleton_new_neg"].sum(),
                    "n_both_neg": g["n_both_neg"].sum(), "false_singleton_both_neg": g["false_singleton_both_neg"].sum()})
    lp = pd.read_csv(Path(a.ref_rq1) / "results" / "tables" / "L_per_owner.csv")
    sL = int(df.loc[df.label_rule == "strict", "L"].sum())
    sH = int(df.loc[df.label_rule == "strict", "n_H"].sum())
    checks.append({"check": "strict L total = L_size of the confirmatory RQ1 bundle (183 of 19,988)",
                   "ok": sL == int(lp["L_size"].sum()) and sH == int(lp["n_H_all"].sum()),
                   "detail": f"L {sL} vs {int(lp['L_size'].sum())}, n_H {sH} vs {int(lp['n_H_all'].sum())}"})
    out = pd.concat([df, pd.DataFrame(tot)], ignore_index=True)
    OUT.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT / "E06b_lenient.csv", index=False, lineterminator="\n")
    ck = pd.DataFrame(checks)
    ck.to_csv(OUT / "E06b_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    print(pd.DataFrame(tot).to_string(index=False))
    failed = ck[~ck["ok"]]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
