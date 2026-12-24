"""E06a: GEOFENCE sensitivity to the assumed GPS accuracy (spec E06 §3, Q1).

    uv run python scripts/explore/e06a_summarize.py

Writes results/explore/e06/E06a_summary.csv and E06a_checks.csv. Exit 0 only if every check passes.
n_H, L from the annotations (true_value == "true"; L = home rows whose set lacks "true"); exp_W3a, outside_L_W3a from
exposure.csv (arm GEOFENCE, workload W3a); utility_W2 = sum(returned_allowed) / sum(gold_allowed) of tradeoff.csv
(arm GEOFENCE, acq COST, budget empty, eta_test 0).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ACCS = [20, 50, 100, 200]
ROOT = Path("results/explore/e06")
VER = "0.2.0"
SKIP = {"config_sha256", "evidence_method", "version"}


def _csv(p):
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def compare(new, ref, keys, label):
    m = new.merge(ref, on=keys, how="outer", suffixes=("_new", "_ref"), indicator=True)
    only = m[m["_merge"] != "both"]
    both = m[m["_merge"] == "both"]
    cols = sorted((set(new.columns) & set(ref.columns)) - set(keys) - SKIP)
    bad = {c: int((both[f"{c}_new"] != both[f"{c}_ref"]).sum()) for c in cols}
    bad = {c: v for c, v in bad.items() if v}
    return [{"check": f"{label}: keys on both sides", "ok": only.empty and len(new) > 0,
             "detail": f"{len(new)} new, {len(ref)} ref, {len(only)} unmatched"},
            {"check": f"{label}: equal values", "ok": not bad, "detail": bad or "all equal"}]


def main(argv=None) -> int:
    from cpsedge.harness import read_owner_file
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref-rq1", default="results/bundles/20261126T175219-v0.2.0-rq1-confirm")
    ap.add_argument("--ref-rq3", default="results/bundles/20261126T182250-v0.2.0-rq3-confirm")
    a = ap.parse_args(argv)
    owners = read_owner_file(Path("configs/confirm_owners.txt"))
    rows, checks = [], []
    for acc in ACCS:
        ann = Path("data/annotations") / f"geofence_a{acc}"
        n_test = n_H = L = fs = 0
        per_owner = {}
        k = 0
        for o in owners:
            p = ann / f"{o}.parquet"
            if not p.exists():
                continue
            k += 1
            df = pd.read_parquet(p, columns=["record_id", "true_value", "set"]).drop_duplicates("record_id")
            st = df["set"].map(lambda s: sorted(str(x) for x in s))
            home = df["true_value"].astype(str).str.lower().eq("true")
            nh, l_ = int(home.sum()), int((home & ~st.map(lambda s: "true" in s)).sum())
            per_owner[o] = (nh, l_)
            n_test += len(df)
            n_H += nh
            L += l_
            fs += int(st.map(lambda s: s == ["false"]).sum())
        if acc != 50:                       # file 00 §5.5: the new store holds every owner and every annotated record
            import sqlite3
            db = sqlite3.connect(f"file:store/explore/records_geofence_a{acc}.sqlite?mode=ro", uri=True)
            got = dict(db.execute("SELECT r.owner, COUNT(*) FROM annotations a JOIN records r USING(record_id) "
                                  "WHERE a.attr = 'atHome' GROUP BY r.owner").fetchall())
            db.close()
            want = {o: len(pd.read_parquet(ann / f"{o}.parquet", columns=["record_id"]).drop_duplicates())
                    for o in per_owner}
            bad = {o: (got.get(o), w) for o, w in want.items() if got.get(o) != w}
            checks.append({"check": f"a{acc}: store holds every owner and every annotated record", "ok": not bad,
                           "detail": bad or f"{len(want)} owners"})
        r1 = ROOT / f"rq1_a{acc}" / VER
        ex = _csv(r1 / "exposure.csv")
        g = ex[(ex["arm"] == "GEOFENCE") & (ex["workload"] == "W3a")]
        lp = _csv(r1 / "L_per_owner.csv")
        col = f"L_geofence_a{acc}"
        mism = [o for o, (nh, l_) in per_owner.items()
                if o in set(lp["owner"]) and (int(lp.loc[lp.owner == o, "n_H_all"].iloc[0]) != nh
                                              or col not in lp or int(lp.loc[lp.owner == o, col].iloc[0]) != l_)]
        checks.append({"check": f"a{acc}: n_H and L = L_per_owner.csv", "ok": not mism, "detail": mism or "equal"})
        allL = ex[ex["arm"] == "GEOFENCE"]
        oL = int(pd.to_numeric(allL["outside_L"]).sum())
        checks.append({"check": f"a{acc}: GEOFENCE outside_L = 0 (W1, W3a)", "ok": oL == 0, "detail": oL})
        tr = _csv(ROOT / f"rq3_a{acc}" / VER / "tradeoff.csv")
        t = tr[(tr["arm"] == "GEOFENCE") & (tr["acq"] == "COST") & (tr["budget"] == "") &
               (pd.to_numeric(tr["eta_test"], errors="coerce").fillna(0) == 0)]
        ra, ga = pd.to_numeric(t["returned_allowed"]).sum(), pd.to_numeric(t["gold_allowed"]).sum()
        rows.append({"acc_m": acc, "owners": k, "n_test": n_test, "n_H": n_H, "L": L, "L_rate": L / n_H if n_H else "",
                     "false_singleton_share": fs / n_test if n_test else "",
                     "exp_W3a": int(pd.to_numeric(g["exp"]).sum()), "outside_L_W3a": int(pd.to_numeric(g["outside_L"]).sum()),
                     "utility_W2": ra / ga if ga else "", "utility_cell": "COST"})
        if acc == 50:
            ref1 = _csv(Path(a.ref_rq1) / "results" / "tables" / "exposure.csv")
            ref1 = ref1[(ref1["arm"] == "GEOFENCE") & ref1["workload"].isin(["W1", "W3a"])]
            checks += compare(ex[ex["arm"] == "GEOFENCE"], ref1, ["owner", "arm", "workload", "R"],
                              "a50 RQ1 GEOFENCE vs confirmatory bundle")
            ref3 = _csv(Path(a.ref_rq3) / "results" / "tables" / "tradeoff.csv")
            ref3 = ref3[(ref3["arm"] == "GEOFENCE") & (ref3["acq"] == "COST") & (ref3["budget"] == "")]
            checks += compare(t, ref3, ["owner", "arm", "acq", "budget", "eta_test"],
                              "a50 RQ3 GEOFENCE/COST vs confirmatory bundle")
    ROOT.mkdir(parents=True, exist_ok=True)
    sm = pd.DataFrame(rows)
    sm.to_csv(ROOT / "E06a_summary.csv", index=False, lineterminator="\n")
    ck = pd.DataFrame(checks)
    ck.to_csv(ROOT / "E06a_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 200)
    print(sm.to_string(index=False))
    failed = ck[~ck["ok"]]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
