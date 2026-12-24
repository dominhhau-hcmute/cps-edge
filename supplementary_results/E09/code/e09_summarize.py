"""E09: best guess kept in the set. Runs AFTER `e01_summarize.py --exp e09` and adds the E09 columns and checks
(spec E09 §4, §7).

    uv run python scripts/explore/e09_summarize.py

Reads data/annotations/{aci, e09_best_online, e09_best_post}/, results/explore/e09/E09_summary.csv and the confirmatory
RQ1 / RQ3 bundles. Rewrites E09_summary.csv with: variant, L_removed (in L of aci, not in L of the variant), L_new (in L
of the variant, not in L of aci), plus two reference rows (aci = FROZEN, ARGMAX-X) taken from the bundles. Writes
E09_checks_extra.csv. Exit 0 only if every check passes.

best = "true" if round(p, 6) > round(1 - p, 6) else "false" (record_store/load.py rounding, argmax_sigma tie rule).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

ROOT = Path("results/explore/e09")
ANN = Path("data/annotations")
TAGS = {"e09_best_online": "online", "e09_best_post": "post"}
FULL = ["true", "false"]
PAPER_L_REMOVED, PAPER_L = 71, 183


def best_of(p: float) -> str:
    p = float(p)
    return "true" if round(p, 6) > round(1 - p, 6) else "false"


def _sets(df: pd.DataFrame) -> list[list[str]]:
    return [[c for c in FULL if c in {str(x).lower() for x in s}] for s in df["set"]]


def main(argv=None) -> int:
    from cpsedge.harness import read_owner_file

    ap = argparse.ArgumentParser()
    ap.add_argument("--ref-rq1", default="results/bundles/20261126T175219-v0.2.0-rq1-confirm")
    ap.add_argument("--ref-rq3", default="results/bundles/20261126T182250-v0.2.0-rq3-confirm")
    a = ap.parse_args(argv)
    owners = read_owner_file(Path("configs/confirm_owners.txt"))
    checks = []

    def ck(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    agg = {t: {"L": 0, "L_removed": 0, "L_new": 0, "changed": 0} for t in TAGS}
    L_aci_total, post_bad_set, post_bad_L, online_miss, n_owner = 0, [], [], [], 0
    removed_by_best_true = 0
    for o in owners:
        pa = ANN / "aci" / f"{o}.parquet"
        if not pa.exists():
            continue
        n_owner += 1
        aci = pd.read_parquet(pa, columns=["record_id", "true_value", "set", "p_hat"]).set_index("record_id")
        s_aci = dict(zip(aci.index, _sets(aci)))
        home = aci["true_value"].astype(str).str.lower().eq("true")
        best = {r: best_of(p) for r, p in zip(aci.index, aci["p_hat"])}
        L_aci = {r for r in aci.index[home] if "true" not in s_aci[r]}
        L_aci_total += len(L_aci)
        removed_by_best_true += sum(best[r] == "true" for r in L_aci)
        for tag in TAGS:
            v = pd.read_parquet(ANN / tag / f"{o}.parquet", columns=["record_id", "set"]).set_index("record_id")
            s_v = dict(zip(v.index, _sets(v)))
            if set(s_v) != set(s_aci):
                ck(f"{tag} {o}: same record_ids as aci", False, f"{len(s_v)} vs {len(s_aci)}")
                continue
            L_v = {r for r in aci.index[home] if "true" not in s_v[r]}
            agg[tag]["L"] += len(L_v)
            agg[tag]["L_removed"] += len(L_aci - L_v)
            agg[tag]["L_new"] += len(L_v - L_aci)
            agg[tag]["changed"] += sum(s_v[r] != s_aci[r] for r in s_aci)
            if tag == "e09_best_post":
                want = {r: [c for c in FULL if c in set(s_aci[r]) | {best[r]}] for r in s_aci}
                bad = [r for r in s_aci if s_v[r] != want[r]]
                if bad:
                    post_bad_set.append((o, len(bad)))
                if L_v != {r for r in L_aci if best[r] == "false"}:
                    post_bad_L.append(o)
            else:
                miss = sum(best[r] not in s_v[r] for r in s_v)
                if miss:
                    online_miss.append((o, miss))
    ck("owners with aci annotations (info)", True, n_owner)
    ck("e09_best_online: every issued set holds the best guess", not online_miss, online_miss or "all")
    ck("e09_best_post: set == aci set ∪ {best} for every record_id", not post_bad_set, post_bad_set or "all equal")
    ck("e09_best_post: L == {L of aci with best = false} by record_id", not post_bad_L, post_bad_L or "all equal")
    ck(f"aci |L| = {PAPER_L} (paper)", L_aci_total == PAPER_L, L_aci_total)
    ck(f"L records whose best guess is 'true' = {PAPER_L_REMOVED} (paper inv.L)",
       removed_by_best_true == PAPER_L_REMOVED, removed_by_best_true)
    ck("e09_best_post: L_removed = L records with best 'true'",
       agg["e09_best_post"]["L_removed"] == removed_by_best_true, agg["e09_best_post"]["L_removed"])
    ck("e09_best_post: L_new = 0", agg["e09_best_post"]["L_new"] == 0, agg["e09_best_post"]["L_new"])

    sm = pd.read_csv(ROOT / "E09_summary.csv")
    sm = sm[sm["tag"].isin(TAGS)].drop(columns=[c for c in ("variant", "L_removed", "L_new") if c in sm])  # rerun-safe
    sm.insert(1, "variant", sm["tag"].map(TAGS))
    sm["L_removed"] = sm["tag"].map(lambda t: agg[t]["L_removed"])
    sm["L_new"] = sm["tag"].map(lambda t: agg[t]["L_new"])
    for t in TAGS:
        got = int(sm.loc[sm["tag"] == t, "L"].iloc[0])
        ck(f"{t}: L (evidence, pooled) = L recomputed from annotations", got == agg[t]["L"], f"{got} vs {agg[t]['L']}")
    post_added = int(sm.loc[sm["tag"] == "e09_best_post", "added_best_guess"].iloc[0])
    ck("e09_best_post: added_best_guess = records whose set changed", post_added == agg["e09_best_post"]["changed"],
       f"{post_added} vs {agg['e09_best_post']['changed']}")

    # reference rows from the confirmatory bundles (not rerun)
    ex = pd.read_csv(Path(a.ref_rq1) / "results" / "tables" / "exposure.csv", keep_default_na=False)
    tr = pd.read_csv(Path(a.ref_rq3) / "results" / "tables" / "tradeoff.csv", keep_default_na=False)
    tr = tr[(tr["arm"] == "FROZEN") & (tr["acq"] == "COST") & (tr["budget"].astype(str) == "") &
            (pd.to_numeric(tr["eta_test"], errors="coerce").fillna(0) == 0)]
    refs = []
    for arm in ("FROZEN", "ARGMAX-X"):
        e = ex[ex["arm"] == arm]
        r = {"tag": f"confirm_{arm}", "variant": "reference", "L": L_aci_total if arm == "FROZEN" else None}
        for w in ("W1", "W3a"):
            x = e[e["workload"] == w]
            r[f"exp_{w}"] = int(pd.to_numeric(x["exp"]).sum())
            r[f"outside_L_{w}"] = int(pd.to_numeric(x["outside_L"]).sum())
        if arm == "FROZEN":
            ga = pd.to_numeric(tr["gold_allowed"]).sum()
            r["utility_W2_COST"] = pd.to_numeric(tr["returned_allowed"]).sum() / ga if ga else None
        refs.append(r)
    out = pd.concat([pd.DataFrame(refs), sm], ignore_index=True)
    out.to_csv(ROOT / "E09_summary.csv", index=False, lineterminator="\n")
    ckd = pd.DataFrame(checks)
    ckd.to_csv(ROOT / "E09_checks_extra.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    cols = [c for c in ["tag", "variant", "L", "L_removed", "L_new", "added_best_guess", "coverage_true",
                        "false_singleton_share", "exp_W1", "exp_W3a", "outside_L_W1", "outside_L_W3a",
                        "utility_W2_COST", "prompts_W2", "outside_L_unconsented_W2"] if c in out]
    print(out[cols].to_string(index=False))
    failed = ckd[~ckd["ok"]]
    print(f"\nchecks: {len(ckd) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
