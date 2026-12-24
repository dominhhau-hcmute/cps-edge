"""Where do the protected-class misses happen? (pilot diagnostic, spec 08 §M18.6 question 2)

For one or more owners, reads the frozen annotations and the truth/features of the
test part and prints, for the minutes truly at home:
  - per test day: minutes at home, misses (home not in the set), miss rate;
  - per hour of the day: misses;
  - misses vs missing sensor groups (mask_*) and vs p_hat;
  - the calibration day(s) vs the test day(s) at home: share of each sensor group missing.

    uv run python scripts/diagnose_coverage.py es_b09e373f es_0e6184e1 es_136562b6
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

DATA = Path("data")
METHOD = "mondrian"
DS = "extrasensory"


def main(owners: list[str]) -> None:
    names = json.loads((DATA / "features" / DS / "feature_names.json").read_text(encoding="utf-8"))["masks"]
    for owner in owners:
        ann = pq.read_table(DATA / "annotations" / METHOD / f"{owner}.parquet").to_pandas()
        truth = pq.read_table(DATA / "truth" / DS / f"{owner}.parquet").to_pandas()
        feats = pq.read_table(DATA / "features" / DS / f"{owner}.parquet").to_pandas()
        cal = json.loads((DATA / "annotations" / METHOD / f"{owner}.calibration.json").read_text(encoding="utf-8"))
        masks = [c for c in feats.columns if c.startswith("mask_")]
        df = ann.merge(truth[["t_utc", "date_local", "minute_local"]], on="t_utc").merge(
            feats[["t_utc", *masks]], on="t_utc")
        home = df[df.true_value == "true"].copy()
        home["miss"] = home["set"].map(lambda s: "true" not in list(s))
        print(f"\n=== {owner}  model={cal.get('model')}  q_hat={cal.get('q_hat')}  "
              f"cal days={cal['split']['cal']}  test days={cal['split']['test']}")
        print(f"home minutes in test: {len(home)}, misses: {int(home.miss.sum())} "
              f"({home.miss.mean():.3%})")
        print("\nper test day:")
        print(home.groupby("date_local").agg(home=("miss", "size"), misses=("miss", "sum"),
                                             miss_rate=("miss", "mean")).round(3).to_string())
        print("\nmisses per hour (local):")
        h = home.assign(hour=home.minute_local // 60).groupby("hour").miss.agg(["size", "sum"])
        print(h[h["sum"] > 0].to_string())
        print("\np_hat of home minutes: hits vs misses")
        print(home.groupby("miss").p_hat.describe().round(3).to_string())

        # sensor groups missing: calibration-day home minutes vs test-day home minutes
        tr = truth.merge(feats[["t_utc", *masks]], on="t_utc")
        cal_home = tr[tr.date_local.isin(cal["split"]["cal"]) & (tr.label_atHome == True)]  # noqa: E712
        rows = []
        for m in masks:
            rows.append({"group": names.get(m, m), "cal_home_missing": cal_home[m].mean(),
                         "test_home_missing": home[m].mean(),
                         "test_miss_missing": home.loc[home.miss, m].mean() if home.miss.any() else float("nan")})
        print("\nshare of minutes with the sensor group missing (home minutes):")
        print(pd.DataFrame(rows).round(3).to_string(index=False))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    main(sys.argv[1:])
