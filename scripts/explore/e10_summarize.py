"""E10 step 5: LLM decider on the 34 confirmatory owners: summary, invalid answers, LLM stats, checks.

    uv run python scripts/explore/e10_summarize.py

Reads results/rq1_llm_{qwen,gptoss}_confirm/0.2.0/{exposure.csv, contract_checks.csv, run_meta.json}, the count-step
key files results/explore/e10/keys_<alias>.*.jsonl and the table `llm` of cache/llm/llm_cache.sqlite (read only).
Writes results/explore/e10/E10_summary.csv, E10_invalid.csv, E10_llm_stats.json, E10_checks.csv (no prompt text).
Exit 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import sys
from pathlib import Path

import pandas as pd

OUT = Path("results/explore/e10")
ALIASES = {"qwen": "qwen2.5:32b", "gptoss": "gpt-oss:20b"}
CACHE = Path("cache/llm/llm_cache.sqlite")
UNITS = 9
KEYS = ["owner", "arm", "workload", "R"]
SKIP = {"config_sha256", "evidence_method"}


def _csv(p):
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def keys_of(alias):
    rows = []
    for f in sorted(OUT.glob(f"keys_{alias}.*.jsonl")):
        with f.open(encoding="utf-8") as h:
            rows += [json.loads(x) for x in h if x.strip()]
    return pd.DataFrame(rows, columns=["key", "model", "seed", "cached"]).drop_duplicates("key")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref-rq1", default="results/bundles/20261126T175219-v0.2.0-rq1-confirm")
    a = ap.parse_args(argv)
    checks, summ, inval, stats = [], [], [], {"note": (
        "latency_ms is that of the STORED answer (the winning successful call), without retries or calls that lost a "
        "race between processes: the total is a lower bound of model time. Only keys NOT cached before the run are "
        "counted; pilot rows are older measurements."), "models": {}}

    def ck(n, ok, d):
        checks.append({"check": n, "ok": bool(ok), "detail": d})

    ref = _csv(Path(a.ref_rq1) / "results" / "tables" / "exposure.csv")
    con = sqlite3.connect(f"file:{CACHE}?mode=ro", uri=True)
    for alias, model in ALIASES.items():
        run = Path(f"results/rq1_llm_{alias}_confirm/0.2.0")
        if not (run / "exposure.csv").exists():
            ck(f"{alias}: run present", False, str(run))
            continue
        meta = json.loads((run / "run_meta.json").read_text(encoding="utf-8")) if (run / "run_meta.json").exists() else {}
        ck(f"{alias}: run_meta errors empty", not meta.get("errors"), meta.get("errors", "no run_meta.json"))
        ex = _csv(run / "exposure.csv")
        n_own = ex["owner"].nunique()
        ck(f"{alias}: exposure rows = 34 owners x 4 arms x {UNITS} units", len(ex) == 34 * 4 * UNITS and n_own == 34,
           f"{len(ex)} rows, {n_own} owners")
        cc = _csv(run / "contract_checks.csv")
        nz = cc[pd.to_numeric(cc["value"], errors="coerce").fillna(1) != 0]
        mw = cc[cc["check"] == "missing_workload"] if "check" in cc else cc.iloc[0:0]
        ck(f"{alias}: contract_checks all 0, no missing_workload", nz.empty and mw.empty, f"{len(nz)} non-zero, {len(mw)} missing")
        # FROZEN = confirmatory bundle
        new = ex[ex["arm"] == "FROZEN"]
        rf = ref[(ref["arm"] == "FROZEN")]
        m = new.merge(rf, on=KEYS, how="outer", suffixes=("_n", "_r"), indicator=True)
        un = int((m["_merge"] != "both").sum())
        both = m[m["_merge"] == "both"]
        cols = sorted((set(new.columns) & set(rf.columns)) - set(KEYS) - SKIP)
        bad = {c: int((both[f"{c}_n"] != both[f"{c}_r"]).sum()) for c in cols}
        bad = {c: v for c, v in bad.items() if v}
        ck(f"{alias}: FROZEN = confirmatory RQ1 bundle (every workload)", un == 0 and not bad,
           f"{len(new)} rows, {un} unmatched, {bad or 'all equal'}")
        # summary per (workload, R)
        for c in ("exp", "outside_L", "wrong_releases"):
            ex[c] = pd.to_numeric(ex[c])
        units = ex[["workload", "R"]].drop_duplicates()
        for w, R in units.itertuples(index=False):
            u = ex[(ex["workload"] == w) & (ex["R"] == R)]
            per_seed = u[u["arm"].str.startswith("LLM|")].groupby("arm")[["exp", "outside_L", "wrong_releases"]].sum()
            row = {"model": model, "workload": w, "R": R, "n_seeds": len(per_seed)}
            for c in ("exp", "outside_L", "wrong_releases"):
                row[f"{c}_mean"] = float(per_seed[c].mean()) if len(per_seed) else None
                row[f"{c}_sd"] = float(per_seed[c].std(ddof=1)) if len(per_seed) > 1 else None
                row[f"{c}_by_seed"] = ";".join(f"{int(v)}" for v in per_seed[c].tolist())
            row["exp_FROZEN"] = int(u.loc[u["arm"] == "FROZEN", "exp"].sum())
            summ.append(row)
        ck(f"{alias}: {UNITS} summary rows (R empty kept)", len(units) == UNITS, len(units))
        # invalid answers and stats on the count-step keys
        k = keys_of(alias)
        if k.empty:
            ck(f"{alias}: count-step keys present", False, "no keys file")
            continue
        found = {}
        lst = k["key"].tolist()
        for i in range(0, len(lst), 900):
            ch = lst[i:i + 900]
            q = f"SELECT key, decision, latency_ms, tokens_in, tokens_out FROM llm WHERE key IN ({','.join('?' * len(ch))})"
            for r in con.execute(q, ch):
                found[r[0]] = r[1:]
        miss = [x for x in lst if x not in found]
        ck(f"{alias}: every counted key is in the cache (run complete)", not miss, f"{len(miss)} missing of {len(lst)}")
        k["decision"] = k["key"].map(lambda x: found.get(x, (None,))[0])
        for seed, g in k.groupby("seed"):
            n_inv = int((g["decision"] == "").sum())
            inval.append({"model": model, "seed": int(seed), "distinct_prompts": len(g), "invalid_answers": n_inv,
                          "invalid_share": n_inv / len(g) if len(g) else None})
        new_keys = k[~k["cached"].astype(bool)]["key"]
        lat = [found[x][1] for x in new_keys if x in found and found[x][1] is not None]
        tin = [found[x][2] for x in new_keys if x in found]
        tout = [found[x][3] for x in new_keys if x in found]
        stats["models"][model] = {
            "distinct_prompts": len(k), "cached_before_run": int(k["cached"].astype(bool).sum()),
            "uncached_before_run": int(len(new_keys)), "new_calls_found": int(sum(x in found for x in new_keys)),
            "latency_ms_total": int(sum(lat)), "latency_ms_median": statistics.median(lat) if lat else None,
            "tokens_in_total": int(sum(t for t in tin if t is not None)),
            "tokens_out_total": int(sum(t for t in tout if t is not None)),
            "rows_missing_tokens": int(sum(1 for a_, b_ in zip(tin, tout) if a_ is None or b_ is None))}
    con.close()
    OUT.mkdir(parents=True, exist_ok=True)
    sm = pd.DataFrame(summ)
    sm.to_csv(OUT / "E10_summary.csv", index=False, lineterminator="\n")
    pd.DataFrame(inval).to_csv(OUT / "E10_invalid.csv", index=False, lineterminator="\n")
    (OUT / "E10_llm_stats.json").write_text(json.dumps(stats, indent=1, default=str) + "\n", encoding="utf-8",
                                            newline="\n")
    ckd = pd.DataFrame(checks)
    ckd.to_csv(OUT / "E10_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    if len(sm):
        print(sm[["model", "workload", "R", "exp_mean", "exp_sd", "outside_L_mean", "wrong_releases_mean",
                  "exp_FROZEN"]].to_string(index=False))
    print(pd.DataFrame(inval).to_string(index=False))
    print(json.dumps(stats["models"], indent=1, default=str))
    failed = ckd[~ckd["ok"]]
    print(f"\nchecks: {len(ckd) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
