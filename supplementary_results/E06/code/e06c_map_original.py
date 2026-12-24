"""E06c: original (self-reported, before cleaning) AT_HOME labels mapped onto the project's t_utc, and the frozen sets
of aci / geofence_a50 / mondrian_geo / threshold scored against them (spec E06 §5).

    uv run python scripts/explore/e06c_map_original.py

Input: data/raw/extrasensory_original/<UUID>.original_labels.csv.gz (ExtraSensory.per_uuid_original_labels.zip),
data/raw/extrasensory/<UUID>.features_labels.csv.gz (to repeat the anchoring of prepare_user), data/truth, data/annotations.
Output: results/explore/e06/E06c_original.csv, E06c_map.csv (per user), E06c_checks.csv.
Exit 4 when a check fails (time mapping not 100 %, zone differs, duplicated source timestamps, agreement near 0).

Time mapping repeats prepare_extrasensory / prepare_user exactly: users = every user of data/raw/extrasensory (zones are
assigned over the whole list), plan = assign_zones(...), raw sorted by timestamp, keep, t_utc = _anchor_rows(...).
Only labels reported as AT_HOME = 1 are "home" (the original file has no negative labels).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

RAW = Path("data/raw/extrasensory")
ORIG = Path("data/raw/extrasensory_original")
OUT = Path("results/explore/e06")
METHODS = ["aci", "geofence_a50", "mondrian_geo", "threshold"]
HOME_COL = "original_label:AT_HOME"


def _secs(s: pd.Series) -> np.ndarray:
    if np.issubdtype(s.dtype, np.integer):
        return s.to_numpy(np.int64)
    t = pd.to_datetime(s, utc=True)
    return (t.astype("int64") // 10**9).to_numpy(np.int64)


def main() -> int:
    from cpsedge.contracts import load_common
    from cpsedge.datasets.extrasensory import (TS_COL, PrepareReport, _anchor_rows, features_path, list_users,
                                               read_raw)
    from cpsedge.datasets.prepare import assign_zones, owner_id
    from cpsedge.harness import read_owner_file

    common = load_common("configs/common.yaml")
    owners = read_owner_file(Path("configs/confirm_owners.txt"))
    zones_csv = pd.read_csv("results/data/owners.csv").set_index("owner")["time_zone"].to_dict()
    users = list_users(RAW)
    plan = assign_zones(users, common.seed, common.time_zone_default,
                        common.dst_test_owners.count, common.dst_test_owners.time_zone)
    by_owner = {owner_id(u): u for u in users}
    map_rows, out_rows, checks = [], [], []
    bad_time, bad_zone, bad_dup, missing = [], [], [], []

    for o in owners:
        u = by_owner.get(o)
        op = ORIG / f"{u}.original_labels.csv.gz" if u else None
        if u is None or not op.exists():
            missing.append(o)
            continue
        zone, cover = plan[u]
        if zones_csv.get(o) != zone:
            bad_zone.append(o)
        df = read_raw(features_path(RAW, u)).sort_values(TS_COL, kind="stable").reset_index(drop=True)
        ts = df[TS_COL].to_numpy(dtype=np.int64)
        keep, t_utc = _anchor_rows(ts, zone, common.year, None, cover, PrepareReport(user=u))
        src_kept, utc_kept = ts[keep], t_utc[keep].astype(np.int64)
        truth = pd.read_parquet(Path("data/truth/extrasensory") / f"{o}.parquet", columns=["t_utc"])
        if set(utc_kept.tolist()) != set(_secs(truth["t_utc"]).tolist()):
            bad_time.append(o)
        ts2utc = dict(zip(src_kept.tolist(), utc_kept.tolist()))
        raw_ts = set(ts.tolist())

        og = pd.read_csv(op)
        ots = og["timestamp"].to_numpy(np.int64)
        if len(np.unique(ots)) != len(ots) or ots.min() < 10**9 or ots.max() > 2 * 10**9:
            bad_dup.append(o)
        home = og[HOME_COL].fillna(0).to_numpy() == 1
        matched = np.array([t in ts2utc for t in ots.tolist()])
        not_in_raw = np.array([t not in raw_ts for t in ots.tolist()])
        map_rows.append({"owner": o, "user": u, "zone": zone, "n_orig_rows": len(og), "n_matched": int(matched.sum()),
                         "n_home_orig": int(home.sum()), "n_home_matched": int((home & matched).sum()),
                         "n_unmatched_not_in_features": int((~matched & not_in_raw).sum()),
                         "n_unmatched_dropped_dst_or_duplicate": int((~matched & ~not_in_raw).sum())})
        home_utc = {ts2utc[t] for t, h, m in zip(ots.tolist(), home, matched) if h and m}

        # frozen sets of the four methods, on test minutes present in all four
        anns = {}
        for m in METHODS:
            p = Path("data/annotations") / m / f"{o}.parquet"
            if not p.exists():
                anns = None
                break
            a = pd.read_parquet(p, columns=["t_utc", "true_value", "set"])
            a = a.assign(t=_secs(a["t_utc"])).drop_duplicates("t").set_index("t")
            anns[m] = a
        if anns is None:
            missing.append(f"{o} (annotations)")
            continue
        common_t = set.intersection(*(set(a.index) for a in anns.values()))
        for m, a in anns.items():
            a = a.loc[sorted(common_t)]
            proc_home = set(a.index[a["true_value"].astype(str).str.lower() == "true"])
            ho = sorted(home_utc & common_t)
            missed = sum("true" not in [str(x) for x in a.at[t, "set"]] for t in ho)
            out_rows.append({"owner": o, "method": m, "n_test_common": len(common_t), "n_H_orig": len(ho),
                             "missed": missed, "miss_rate": missed / len(ho) if ho else "",
                             "n_H_processed": len(proc_home), "overlap": len(proc_home & set(ho))})

    res = pd.DataFrame(out_rows)
    tot = []
    for m, g in res.groupby("method", sort=False):
        n, ms = int(g["n_H_orig"].sum()), int(g["missed"].sum())
        tot.append({"owner": "ALL", "method": m, "n_test_common": int(g["n_test_common"].sum()), "n_H_orig": n,
                    "missed": ms, "miss_rate": ms / n if n else "", "n_H_processed": int(g["n_H_processed"].sum()),
                    "overlap": int(g["overlap"].sum())})
    res = pd.concat([res, pd.DataFrame(tot)], ignore_index=True)
    mp = pd.DataFrame(map_rows)
    a_tot = pd.DataFrame(tot)
    agree = (a_tot["overlap"] / a_tot["n_H_processed"]).iloc[0] if len(a_tot) and a_tot["n_H_processed"].iloc[0] else 0
    checks += [
        {"check": "every confirmatory owner has an original-label file and the four annotations", "ok": not missing,
         "detail": missing or "ok"},
        {"check": "anchored t_utc = truth t_utc (100 %)", "ok": not bad_time, "detail": bad_time or "ok"},
        {"check": "zone = owners.csv time_zone", "ok": not bad_zone, "detail": bad_zone or "ok"},
        {"check": "original timestamps unique, in seconds", "ok": not bad_dup, "detail": bad_dup or "ok"},
        {"check": "share of processed-home test minutes also reported AT_HOME originally (> 0.5)",
         "ok": bool(agree > 0.5), "detail": round(float(agree), 4)},
    ]
    OUT.mkdir(parents=True, exist_ok=True)
    res.to_csv(OUT / "E06c_original.csv", index=False, lineterminator="\n")
    mp.to_csv(OUT / "E06c_map.csv", index=False, lineterminator="\n")
    ck = pd.DataFrame(checks)
    ck.to_csv(OUT / "E06c_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 200)
    print(a_tot.to_string(index=False))
    print("\nmapping:", mp[["n_orig_rows", "n_matched", "n_home_orig", "n_home_matched",
                            "n_unmatched_not_in_features", "n_unmatched_dropped_dst_or_duplicate"]].sum().to_dict())
    failed = ck[~ck["ok"]]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
