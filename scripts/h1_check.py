"""H1 verdict from the confirmatory RQ1 run (paper Table 4; spec 07 §M19.2). Read-only.

    uv run python scripts/h1_check.py --results results/rq1_confirm/0.2.0

H1 is refuted if
  (a) FROZEN or FRESH-VETO releases any record outside L (any owner, any workload), or
  (b) REFRESH-ROLL exposure on the fixed cohort is below 1.5x FROZEN at 6-hourly recalibration.
The fixed cohort is W3e: the W3a targets (a fixed set of historical records) requested again after every
calibration state of REFRESH-ROLL (spec 07: "measured on a fixed set of historical records ... against the number
of distinct calibration states"). Ratio = pooled EXP(REFRESH-ROLL, W3e) / EXP(FROZEN, W3e).
Also reported (not the test): the same ratio on W3a and W3b/R*, per-owner ratios, growthk on W3e
(exposure after every state / after the first, from raw/<owner>/final.jsonl), growthr on W3b, and the
REFRESH-* releases outside L.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pandas as pd

ARMS = ("FROZEN", "FRESH-VETO", "REFRESH-ROLL", "REFRESH-RAND")
THRESHOLD = 1.5


def home_ids(ann_dir: Path, owner: str) -> tuple[set[str], set[str]]:
    """(H_all, L) record ids of one owner from the frozen annotations (true_value + set)."""
    a = pd.read_parquet(ann_dir / f"{owner}.parquet", columns=["record_id", "true_value", "set"])
    home = a["true_value"].astype(str).str.lower().eq("true")
    H = set(a.loc[home, "record_id"])
    L = {r for r, s in zip(a.loc[home, "record_id"], a.loc[home, "set"]) if "true" not in list(s)}
    return H, L


def growthk(final_path: Path, H: set[str]) -> dict:
    """Per arm on W3e: exposed home records with repeat_index 0 (first state) and over all states."""
    first: dict[str, set] = {a: set() for a in ARMS}
    allk: dict[str, set] = {a: set() for a in ARMS}
    if not final_path.exists():
        return {}
    with final_path.open(encoding="utf-8") as f:
        for line in f:
            if '"W3e"' not in line:
                continue
            r = json.loads(line)
            if r.get("workload") != "W3e" or r.get("arm") not in first:
                continue
            got = set(r["returned_record_ids"]) & H
            allk[r["arm"]] |= got
            if int(r.get("repeat_index", 0)) == 0:
                first[r["arm"]] |= got
    return {a: (len(first[a]), len(allk[a])) for a in ARMS}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default="results/rq1_confirm/0.2.0")
    ap.add_argument("--ann", default="data/annotations/aci")
    ap.add_argument("--out", default=None, help="default: <results>/h1.json and h1_owners.csv")
    a = ap.parse_args()
    res = Path(a.results)
    ex = pd.read_csv(res / "exposure.csv")
    ex["unit"] = ex["workload"] + ex["R"].apply(lambda r: "" if pd.isna(r) else f"/R{int(r)}")

    # (a) outside L for the anchored arms
    bound = ex[ex["arm"].isin(["FROZEN", "FRESH-VETO"])]
    outside = int(bound["outside_L"].sum())
    cc = pd.read_csv(res / "contract_checks.csv") if (res / "contract_checks.csv").exists() else pd.DataFrame()
    bad_checks = cc[(cc["value"].fillna(0) != 0) & cc["arm"].isin(["FROZEN", "FRESH-VETO"])] if len(cc) else cc

    # (b) fixed cohort ratio
    def pooled(unit: str) -> dict:
        u = ex[ex["unit"] == unit]
        e = u.groupby("arm")["exp"].sum()
        f = float(e.get("FROZEN", 0))
        return {"unit": unit, **{f"exp_{k}": int(e.get(k, 0)) for k in ARMS},
                "ratio_roll_frozen": (float(e.get("REFRESH-ROLL", 0)) / f) if f else None,
                "ratio_rand_frozen": (float(e.get("REFRESH-RAND", 0)) / f) if f else None,
                "outside_L_roll": int(u.loc[u["arm"] == "REFRESH-ROLL", "outside_L"].sum()),
                "outside_L_rand": int(u.loc[u["arm"] == "REFRESH-RAND", "outside_L"].sum()),
                "n_states_roll_median": float(u.loc[u["arm"] == "REFRESH-ROLL", "n_states"].median())
                if "n_states" in u else None}
    units = ["W3e", "W3a"] + sorted({x for x in ex["unit"] if x.startswith("W3b")},
                                    key=lambda s: int(s.split("R")[-1]))
    tab = [pooled(u) for u in units if (ex["unit"] == u).any()]
    prim = next((t for t in tab if t["unit"] == "W3e"), None)

    # per owner, W3e, with growthk from the raw finals
    rows = []
    for o in sorted(set(ex["owner"])):
        w = ex[(ex["owner"] == o) & (ex["unit"] == "W3e")].set_index("arm")["exp"]
        H, L = home_ids(Path(a.ann), o)
        gk = growthk(res / "raw" / o / "final.jsonl", H)
        row = {"owner": o, "n_H_all": len(H), "L_size": len(L),
               **{f"w3e_exp_{k}": int(w.get(k, 0)) for k in ARMS}}
        f = row["w3e_exp_FROZEN"]
        row["ratio_roll_frozen"] = (row["w3e_exp_REFRESH-ROLL"] / f) if f else None
        for k, (n0, n1) in gk.items():
            row[f"growthk_{k}"] = (n1 / n0) if n0 else None
            row[f"w3e_first_{k}"], row[f"w3e_all_{k}"] = n0, n1
        rows.append(row)
    own = pd.DataFrame(rows)
    gk_pooled = {k: float(own[f"w3e_all_{k}"].sum() / own[f"w3e_first_{k}"].sum())
                 if f"w3e_first_{k}" in own and own[f"w3e_first_{k}"].sum() else None for k in ARMS}
    w3b = {k: None for k in ARMS}
    r1, r100 = ex[ex["unit"] == "W3b/R1"], ex[ex["unit"] == "W3b/R100"]
    for k in ARMS:
        d = r1.loc[r1["arm"] == k, "exp"].sum()
        w3b[k] = float(r100.loc[r100["arm"] == k, "exp"].sum() / d) if d else None

    ratio = prim["ratio_roll_frozen"] if prim else None
    verdict = {
        "a_outside_L_frozen_vetor": outside, "a_nonzero_contract_checks": int(len(bad_checks)),
        "b_fixed_cohort": "W3e", "b_ratio_roll_frozen": ratio, "b_threshold": THRESHOLD,
        "refuted_a": bool(outside > 0 or len(bad_checks) > 0),
        "refuted_b": bool(ratio is not None and ratio < THRESHOLD),
    }
    verdict["refuted"] = verdict["refuted_a"] or verdict["refuted_b"]
    owners_with_frozen = own[own["w3e_exp_FROZEN"] > 0]
    summ = {"verdict": verdict, "pooled": tab, "growthk_W3e_pooled": gk_pooled, "growthr_W3b": w3b,
            "per_owner_ratio_W3e": {
                "owners_with_frozen_exposure": int(len(owners_with_frozen)),
                "median": float(owners_with_frozen["ratio_roll_frozen"].median()) if len(owners_with_frozen) else None,
                "share_ge_1.5": float((owners_with_frozen["ratio_roll_frozen"] >= THRESHOLD).mean())
                if len(owners_with_frozen) else None},
            "owners_roll_exposes_but_frozen_not": int(((own["w3e_exp_FROZEN"] == 0) &
                                                       (own["w3e_exp_REFRESH-ROLL"] > 0)).sum())}
    out = Path(a.out) if a.out else res
    own.to_csv(out / "h1_owners.csv", index=False, lineterminator="\n")
    (out / "h1.json").write_text(json.dumps(summ, indent=1, default=float) + "\n", encoding="utf-8", newline="\n")

    pd.set_option("display.width", 160)
    print(pd.DataFrame(tab).to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    print("\ngrowthk on W3e (exposure after all states / after the first):",
          {k: (None if v is None else round(v, 3)) for k, v in gk_pooled.items()})
    print("growthr on W3b (R100 / R1):", {k: (None if v is None else round(v, 3)) for k, v in w3b.items()})
    print("per-owner W3e ratio:", summ["per_owner_ratio_W3e"],
          "| owners where only REFRESH-ROLL exposes:", summ["owners_roll_exposes_but_frozen_not"])
    print("\nH1:", json.dumps(verdict))
    print(f"-> {out / 'h1.json'}, {out / 'h1_owners.csv'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())