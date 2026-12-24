"""Profile the ExtraSensory download before writing the M3 loader.

Usage (from repo root, PowerShell or bash):
    python scripts/inspect_extrasensory.py data/raw/extrasensory data/raw/extrasensory_absloc

Requires: pandas, tzdata (Windows has no IANA time-zone database without it).
    pip install pandas tzdata

Outputs:
    - console summary (columns, label names, users)
    - results/data/es_profile.csv  (one row per user)
    - results/data/es_columns.txt  (every column name of the first file)

The calibration estimate mirrors spec 04 §M6.2 roughly (50/25/25 by time,
day boundaries if >= 4 days, else time quantiles). It ignores the 30-min buffer,
so treat n_cal_home_est as an upper estimate.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pandas as pd

SOURCE_TZ = "America/Los_Angeles"
LABELS_WANTED = {
    "atHome": "label:LOC_home",
    "atWork": "label:LOC_main_workplace",
    "inCar": "label:IN_A_CAR",
    "inMeeting": "label:IN_A_MEETING",
}
N_MIN = 100


def find_ts_col(cols: list[str]) -> str:
    for c in cols:
        if c.lower() in ("timestamp", "time", "t"):
            return c
    raise SystemExit(f"No timestamp column found. First columns: {cols[:5]}")


def split_cal_mask(local: pd.Series) -> tuple[pd.Series, bool]:
    """Return boolean mask of the calibration part and whether fallback was used."""
    dates = local.dt.date
    days = sorted(dates.unique())
    if len(days) >= 4:
        n = len(days)
        a, b = math.floor(n * 0.5), math.floor(n * 0.75)
        cal_days = set(days[a:b])
        return dates.isin(cal_days), False
    q50, q75 = local.quantile(0.5), local.quantile(0.75)
    return (local >= q50) & (local < q75), True


def profile_user(path: Path) -> dict:
    uuid = path.name.split(".")[0]
    df = pd.read_csv(path)
    ts = find_ts_col(list(df.columns))
    t = pd.to_datetime(df[ts], unit="s", utc=True)
    local = t.dt.tz_convert(SOURCE_TZ)
    row = {
        "uuid": uuid,
        "n_examples": len(df),
        "n_dup_ts": int(df[ts].duplicated().sum()),
        "first_local": local.min(),
        "last_local": local.max(),
        "n_days": local.dt.date.nunique(),
    }
    for attr, col in LABELS_WANTED.items():
        if col in df.columns:
            s = df[col]
            row[f"{attr}_labelled"] = int(s.notna().sum())
            row[f"{attr}_true"] = int((s == 1).sum())
        else:
            row[f"{attr}_labelled"] = None
            row[f"{attr}_true"] = None
    if "label_source" in df.columns:
        row["label_source_values"] = ",".join(map(str, sorted(df["label_source"].dropna().unique())))
    home = LABELS_WANTED["atHome"]
    if home in df.columns:
        cal, fallback = split_cal_mask(local)
        row["split_fallback"] = int(fallback)
        row["n_cal_home_est"] = int(((df[home] == 1) & cal).sum())
        row["n_cal_nothome_est"] = int(((df[home] == 0) & cal).sum())
        row["eligible_est"] = int(row["n_cal_home_est"] >= N_MIN)
    return row


def profile_absloc(absdir: Path) -> pd.DataFrame:
    rows = []
    for p in sorted(absdir.glob("*.csv*")):
        df = pd.read_csv(p)
        lat = next((c for c in df.columns if "lat" in c.lower()), None)
        rows.append({
            "uuid": p.name.split(".")[0],
            "absloc_file": p.name,
            "absloc_rows": len(df),
            "absloc_valid": int(df[lat].notna().sum()) if lat else None,
            "absloc_columns": "|".join(df.columns),
        })
    return pd.DataFrame(rows)


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    es_dir = Path(sys.argv[1])
    abs_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    files = sorted(es_dir.glob("*.features_labels.csv*"))
    if not files:
        raise SystemExit(f"No *.features_labels.csv.gz in {es_dir}")

    out = Path("results/data")
    out.mkdir(parents=True, exist_ok=True)

    first = pd.read_csv(files[0], nrows=5)
    cols = list(first.columns)
    (out / "es_columns.txt").write_text("\n".join(cols), encoding="utf-8")
    label_cols = [c for c in cols if c.startswith("label:")]
    feat_cols = [c for c in cols if c not in label_cols and c != find_ts_col(cols) and c != "label_source"]

    print(f"Users (files): {len(files)}")
    print(f"Timestamp column: {find_ts_col(cols)!r}")
    print(f"Feature columns: {len(feat_cols)}   Label columns: {len(label_cols)}")
    print("Sensor groups:", sorted({c.split(':')[0] for c in feat_cols}))
    print("\nWanted labels:")
    for attr, col in LABELS_WANTED.items():
        print(f"  {attr:10s} {col:28s} {'OK' if col in cols else 'MISSING'}")
    print("\nAll label columns:")
    print("  " + ", ".join(c.removeprefix('label:') for c in label_cols))

    rows = []
    for i, f in enumerate(files, 1):
        print(f"\r  profiling {i}/{len(files)}", end="", flush=True)
        rows.append(profile_user(f))
    print()
    prof = pd.DataFrame(rows)
    if abs_dir and abs_dir.exists():
        ab = profile_absloc(abs_dir)
        prof = prof.merge(ab, on="uuid", how="left")
        print(f"\nAbsolute-location files: {len(ab)}; columns of first: {ab['absloc_columns'].iloc[0] if len(ab) else '-'}")
    prof.to_csv(out / "es_profile.csv", index=False)

    print("\nSummary")
    print(f"  examples total       : {prof['n_examples'].sum():,}")
    print(f"  days per user        : median {prof['n_days'].median():.0f}, min {prof['n_days'].min()}, max {prof['n_days'].max()}")
    print(f"  users < 4 days       : {(prof['n_days'] < 4).sum()}  (split_fallback)")
    if "atHome_true" in prof:
        print(f"  atHome=true per user : median {prof['atHome_true'].median():.0f}")
        print(f"  n_cal_home_est >= {N_MIN} : {int(prof['eligible_est'].sum())} / {len(prof)} users  (upper estimate)")
    print(f"\nWrote {out/'es_profile.csv'} and {out/'es_columns.txt'}")


if __name__ == "__main__":
    main()