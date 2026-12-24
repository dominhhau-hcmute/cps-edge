"""E10 step 2-3: merge the count-mode key files, write prompt_count_<alias>.csv and a time estimate.

    uv run python scripts/explore/e10_count.py

Reads results/explore/e10/keys_<alias>.*.jsonl (one per process), dedupes on key, counts per (model, seed).
Estimate: median latency_ms of the rows of the same model already in cache/llm/llm_cache.sqlite (pilot), times the
number of keys not yet cached (serial; Ollama serves one model at a time on this GPU). Writes E10_estimate.json.
No prompt text is read or written.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import statistics
import sys
from pathlib import Path

import pandas as pd

OUT = Path("results/explore/e10")
ALIASES = {"qwen": "qwen2.5:32b", "gptoss": "gpt-oss:20b"}
CACHE = Path("cache/llm/llm_cache.sqlite")


def read_keys(alias: str) -> pd.DataFrame:
    rows = []
    for f in sorted(OUT.glob(f"keys_{alias}.*.jsonl")):
        with f.open(encoding="utf-8") as h:
            rows += [json.loads(x) for x in h if x.strip()]
    df = pd.DataFrame(rows, columns=["key", "model", "seed", "cached"])
    return df


def main() -> int:
    from cpsedge.pdp.evaluators.llm_eval import SYSTEM

    est = {"system_sha256": hashlib.sha256(SYSTEM.encode("utf-8")).hexdigest(), "models": {}}
    con = sqlite3.connect(f"file:{CACHE}?mode=ro", uri=True)
    bad = []
    for alias, model in ALIASES.items():
        df = read_keys(alias)
        if df.empty:
            bad.append(f"{alias}: no key file")
            continue
        incons = df.groupby("key")["cached"].nunique()
        if (incons > 1).any():
            bad.append(f"{alias}: {int((incons > 1).sum())} keys logged both cached and not cached")
        if set(df["model"]) != {model}:
            bad.append(f"{alias}: models {sorted(set(df['model']))}")
        u = df.drop_duplicates("key")
        pc = (u.groupby(["model", "seed"])
                .agg(distinct_prompts=("key", "size"), cached=("cached", "sum")).reset_index())
        pc["cached"] = pc["cached"].astype(int)
        pc["uncached"] = pc["distinct_prompts"] - pc["cached"]
        pc.to_csv(OUT / f"prompt_count_{alias}.csv", index=False, lineterminator="\n")
        lat = [r[0] for r in con.execute("SELECT latency_ms FROM llm WHERE model=? AND latency_ms IS NOT NULL",
                                         (model,))]
        med = statistics.median(lat) if lat else None
        unc = int(pc["uncached"].sum())
        est["models"][model] = {"distinct_prompts": int(pc["distinct_prompts"].sum()), "cached": int(pc["cached"].sum()),
                                "uncached": unc, "pilot_rows": len(lat), "pilot_median_latency_ms": med,
                                "estimate_hours_serial": (med * unc / 3.6e6) if med is not None else None}
        print(pc.to_string(index=False))
    con.close()
    est["note"] = ("serial estimate = pilot median latency x prompts not yet cached; parallel requests to one Ollama "
                   "model do not scale linearly on one GPU")
    (OUT / "E10_estimate.json").write_text(json.dumps(est, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(est, indent=1))
    for b in bad:
        print("FAILED:", b)
    return 4 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
