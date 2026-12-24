"""E08 §7: the old span harness, after adding owner_task(samples=...), reproduces the confirmatory RQ4 gap_attack.csv.

    uv run python scripts/explore/e08_check_spans.py
"""
import sys
from pathlib import Path

import pandas as pd

NEW = Path("results/explore/e08/spans_check/0.2.0/gap_attack.csv")
REF = Path("results/bundles/20261126T213114-v0.2.0-rq4-confirm/results/tables/gap_attack.csv")
KEYS = ["workload", "attacker", "g", "rho"]


def main() -> int:
    n, r = pd.read_csv(NEW), pd.read_csv(REF)
    m = n.merge(r, on=KEYS, how="outer", suffixes=("_new", "_ref"), indicator=True)
    bad_keys = int((m["_merge"] != "both").sum())
    cols = sorted((set(n.columns) & set(r.columns)) - set(KEYS))
    bad = {}
    for c in cols:
        x, y = m[f"{c}_new"], m[f"{c}_ref"]
        if pd.api.types.is_numeric_dtype(x) and pd.api.types.is_numeric_dtype(y):
            diff = ~(((x - y).abs() <= 1e-12) | (x.isna() & y.isna()))
        else:
            diff = x.astype(str) != y.astype(str)
        if int(diff.sum()):
            bad[c] = int(diff.sum())
    print(f"{len(n)} rows new, {len(r)} ref, {bad_keys} unmatched keys, differing columns: {bad or 'none'}")
    return 0 if bad_keys == 0 and not bad else 4


if __name__ == "__main__":
    sys.exit(main())
