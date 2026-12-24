"""E06a step 2-3: coverage lists of the four accuracies and reproduction of geofence_a50 / mondrian_geo (spec E06 §3).

    uv run python scripts/explore/e06a_check.py

Exit 4 when a check fails (stop, report to Lâm). Writes results/explore/e06/E06a_prepare_checks.csv.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

ACCS = [20, 50, 100, 200]
EXP = Path("data_explore_geo/annotations")
REF = Path("data/annotations")
COV = Path("results/explore/e06/geo/m6")
OUT = Path("results/explore/e06")


def sets(p: Path) -> pd.Series:
    df = pd.read_parquet(p, columns=["record_id", "set"])
    return df.set_index("record_id")["set"].map(lambda s: tuple(sorted(str(x) for x in s))).sort_index()


def main() -> int:
    from cpsedge.harness import read_owner_file
    owners = read_owner_file(Path("configs/confirm_owners.txt"))
    checks = []

    def ck(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(("ok   " if ok else "FAIL ") + name + f" -> {detail}")

    not_ok = {}
    for a in ACCS:
        cov = sorted(COV.glob(f"geofence_coverage_a{a}-*.csv"))
        if not cov:
            ck(f"a{a}: coverage file", False, "missing")
            continue
        df = pd.read_csv(cov[-1])
        bad = sorted(set(df.loc[df["status"] != "ok", "owner"]))
        not_ok[a] = bad
        ok_owners = sorted(set(df.loc[df["status"] == "ok", "owner"]))
        n_parq = len(list((EXP / f"geofence_a{a}").glob("*.parquet")))
        ck(f"a{a}: parquet files = owners ok", n_parq == len(ok_owners), f"{n_parq} files, {len(ok_owners)} ok, not ok {bad}")
        g = df[(df["status"] == "ok") & (df["method"] == f"geofence_a{a}")]
        if "frac_no_point" in g:
            ck(f"a{a}: mean frac_no_point (info)", True, round(float(g["frac_no_point"].mean()), 4))
        empty = 0
        for o in ok_owners:
            cj = EXP / f"geofence_a{a}" / f"{o}.calibration.json"
            if cj.exists() and json.loads(cj.read_text(encoding="utf-8")).get("geofence") in (None, {}):
                empty += 1
        ck(f"a{a}: owners with no learnt geofence (info)", True, empty)
    if not_ok:
        first = next(iter(not_ok.values()))
        ck("same not-ok owners at every accuracy", all(v == first for v in not_ok.values()), not_ok)
    # reproduction
    for m in ("geofence_a50", "mondrian_geo"):
        diff, missing = [], []
        for o in owners:
            pe, pr = EXP / m / f"{o}.parquet", REF / m / f"{o}.parquet"
            if pe.exists() != pr.exists():
                missing.append(o)
                continue
            if not pe.exists():
                continue
            se, sr = sets(pe), sets(pr)
            if not se.index.equals(sr.index) or not (se == sr).all():
                diff.append(o)
        ck(f"reproduction {m}: sets equal by record_id", not diff and not missing,
           f"differ {diff}, present on one side only {missing}")
    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(checks).to_csv(OUT / "E06a_prepare_checks.csv", index=False, lineterminator="\n")
    return 0 if all(c["ok"] for c in checks) else 4


if __name__ == "__main__":
    sys.exit(main())
