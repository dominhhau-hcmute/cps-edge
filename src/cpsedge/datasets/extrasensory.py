"""ExtraSensory adapter (spec 03 §M3).

Input (one file per participant, verified on the download, see notes/):
  data/raw/extrasensory/<UUID>.features_labels.csv.gz
      timestamp (Unix s) | 225 features "<group>:<name>" | 51 "label:<NAME>" (1/0/NaN) | label_source
  data/raw/extrasensory_absloc/<UUID>.absolute_locations.csv.gz
      timestamp | latitude | longitude   (NaN: no fix, or every fix worse than 200 m)

Output per owner (spec 02 §2.2):
  truth:    t_utc, date_local, weekday, minute_local, label_<attr>..., label_source="self_report"
  features: t_utc, f_0..f_{F-1} (float32), mask_0..mask_{G-1} (True = whole sensor group missing)
  coords:   t_utc, lat, lon  -- device-only data (D1), read by M6.9 only, never uploaded

Labels: NaN stays null. Never imputed. Two ExtraSensory specifics (checked on the
download, notes/extrasensory-profile.md):
- 0 means "the participant labelled this minute but did not pick this label" (a weak
  negative); NaN almost never occurs.
- A row with NO positive label at all carries no information: every label of that row
  becomes null (always on).
- Optional `strict_location_negative`: atHome/atWork = 0 counts as False only when another
  location label of that row is 1; otherwise null (sensitivity analysis; default off).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Mapping, Optional

import numpy as np
import pandas as pd

from cpsedge.datasets.anchor import anchor_days, local_to_utc
from cpsedge.timecore import to_local

SOURCE_ZONE = "America/Los_Angeles"
TS_COL = "timestamp"
# Labels that say WHERE the participant is (used by strict_location_negative).
LOCATION_LABELS = (
    "label:LOC_home", "label:LOC_main_workplace", "label:AT_SCHOOL", "label:IN_CLASS", "label:IN_A_CAR",
    "label:ON_A_BUS", "label:OR_outside", "label:LOC_beach", "label:AT_A_BAR", "label:AT_A_PARTY",
    "label:AT_THE_GYM", "label:FIX_restaurant", "label:SHOPPING", "label:IN_A_MEETING",
    "label:DRIVE_-_I_M_THE_DRIVER", "label:DRIVE_-_I_M_A_PASSENGER",
)
LOCATION_ATTRS = ("atHome", "atWork")

DEFAULT_LABELS = {
    "atHome": "label:LOC_home",
    "atWork": "label:LOC_main_workplace",
    "inCar": "label:IN_A_CAR",
    "inMeeting": "label:IN_A_MEETING",
}


@dataclass
class PrepareReport:
    user: str
    rows_raw: int = 0
    dropped_duplicate: int = 0
    dropped_dst_gap: int = 0
    rows_without_any_label: int = 0
    negatives_without_location: int = 0   # atHome=0 rows with no other location label
    anchor_first_day: str = ""
    compacted_gaps: int = 0
    dst_covered: Optional[bool] = None
    events: list[dict] = field(default_factory=list)


def features_path(root: Path, user: str) -> Path:
    return Path(root) / f"{user}.features_labels.csv.gz"


def absloc_path(root: Path, user: str) -> Path:
    return Path(root) / f"{user}.absolute_locations.csv.gz"


def list_users(root: Path) -> list[str]:
    return sorted(p.name.split(".")[0] for p in Path(root).glob("*.features_labels.csv*"))


def read_raw(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    if TS_COL not in df.columns:
        raise ValueError(f"{path}: no {TS_COL!r} column (columns start {list(df.columns)[:3]})")
    return df


def feature_columns(columns) -> list[str]:
    return [c for c in columns if c != TS_COL and not c.startswith("label:") and c != "label_source"]


def sensor_groups(feat_cols: list[str]) -> list[str]:
    seen: list[str] = []
    for c in feat_cols:
        g = c.split(":", 1)[0]
        if g not in seen:
            seen.append(g)
    return seen


def _anchor_rows(ts: np.ndarray, zone: str, year: int, start: Optional[date], cover: Optional[date],
                 report: PrepareReport) -> tuple[np.ndarray, np.ndarray]:
    """Map source timestamps to anchored UTC seconds. Returns (keep_mask, t_utc)."""
    src = [to_local(pd.Timestamp(int(t), unit="s", tz="UTC").to_pydatetime(), SOURCE_ZONE) for t in ts]
    plan = anchor_days({v.date for v in src}, year, start=start, cover=cover)
    report.anchor_first_day = plan.first_anchor.isoformat()
    report.compacted_gaps = plan.compacted_gaps
    report.dst_covered = plan.covered

    keep = np.zeros(len(ts), dtype=bool)
    out = np.zeros(len(ts), dtype=np.int64)
    seen: set[int] = set()
    for i, v in enumerate(src):
        u = local_to_utc(plan.mapping[v.date], v.minute, zone, fold=v.fold)
        if u is None:
            report.dropped_dst_gap += 1
            report.events.append({"event": "dst_gap", "row": i, "source_ts": int(ts[i])})
            continue
        s = int(u.timestamp())
        if s in seen:
            report.dropped_duplicate += 1
            report.events.append({"event": "duplicate_t_utc", "row": i, "source_ts": int(ts[i]), "t_utc": s})
            continue
        seen.add(s)
        keep[i] = True
        out[i] = s
    return keep, out


def prepare_user(
    raw_root: Path,
    user: str,
    target_zone: str,
    year: int = 2026,
    labels: Mapping[str, str] = DEFAULT_LABELS,
    absloc_root: Optional[Path] = None,
    start: Optional[date] = None,
    cover: Optional[date] = None,
    strict_location_negative: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame, Optional[pd.DataFrame], PrepareReport, dict]:
    """Truth, features, coords, report and the feature-name map for one participant."""
    df = read_raw(features_path(raw_root, user)).sort_values(TS_COL, kind="stable").reset_index(drop=True)
    report = PrepareReport(user=user, rows_raw=len(df))
    missing = [c for c in labels.values() if c not in df.columns]
    if missing:
        raise ValueError(f"{user}: label columns missing {missing}; fix schema/label_map.yaml")

    ts = df[TS_COL].to_numpy(dtype=np.int64)
    keep, t_utc = _anchor_rows(ts, target_zone, year, start, cover, report)
    df = df.loc[keep].reset_index(drop=True)
    t_utc = t_utc[keep]
    order = np.argsort(t_utc, kind="stable")
    df, t_utc = df.iloc[order].reset_index(drop=True), t_utc[order]

    views = [to_local(pd.Timestamp(int(s), unit="s", tz="UTC").to_pydatetime(), target_zone) for s in t_utc]
    truth = pd.DataFrame({
        "t_utc": t_utc.astype(np.int64),
        "date_local": [v.date.isoformat() for v in views],
        "weekday": np.array([v.weekday for v in views], dtype=np.int8),
        "minute_local": np.array([v.minute for v in views], dtype=np.int16),
    })
    label_cols = [c for c in df.columns if c.startswith("label:")]
    any_pos = (df[label_cols].fillna(0).to_numpy() == 1).any(axis=1)
    report.rows_without_any_label = int((~any_pos).sum())
    loc_cols = [c for c in LOCATION_LABELS if c in df.columns]
    for attr, col in labels.items():
        x = df[col].to_numpy(dtype=float)
        lab = np.where(np.isnan(x) | ~any_pos, np.nan, x)
        if attr in LOCATION_ATTRS:
            others = [c for c in loc_cols if c != col]
            other_pos = (df[others].fillna(0).to_numpy() == 1).any(axis=1) if others else np.zeros(len(df), bool)
            weak_neg = (lab == 0) & ~other_pos
            if attr == "atHome":
                report.negatives_without_location = int(weak_neg.sum())
            if strict_location_negative:
                lab = np.where(weak_neg, np.nan, lab)
        truth[f"label_{attr}"] = pd.array([None if np.isnan(v) else bool(v == 1) for v in lab], dtype="boolean")
    truth["label_source"] = "self_report"

    feat_cols = feature_columns(df.columns)
    groups = sensor_groups(feat_cols)
    fvals = df[feat_cols].to_numpy(dtype=np.float32)
    cols_out: dict[str, np.ndarray] = {"t_utc": t_utc.astype(np.int64)}
    for i in range(len(feat_cols)):
        cols_out[f"f_{i}"] = fvals[:, i]
    for j, g in enumerate(groups):
        idx = [i for i, c in enumerate(feat_cols) if c.split(":", 1)[0] == g]
        cols_out[f"mask_{j}"] = np.isnan(fvals[:, idx]).all(axis=1)
    feats = pd.DataFrame(cols_out)  # built at once: no fragmentation warning
    names = {"features": {f"f_{i}": c for i, c in enumerate(feat_cols)},
             "masks": {f"mask_{j}": g for j, g in enumerate(groups)},
             "labels": dict(labels), "source_zone": SOURCE_ZONE}

    coords = None
    if absloc_root is not None and absloc_path(absloc_root, user).exists():
        coords = _coords(absloc_path(absloc_root, user), ts[keep][order], t_utc)
    return truth, feats, coords, report, names


def _coords(path: Path, src_ts_kept: np.ndarray, t_utc: np.ndarray) -> pd.DataFrame:
    """Absolute coordinates re-keyed to anchored t_utc (joined on the source timestamp)."""
    a = pd.read_csv(path)
    lat = next(c for c in a.columns if "lat" in c.lower())
    lon = next(c for c in a.columns if "lon" in c.lower())
    a = a.drop_duplicates(TS_COL, keep="first").set_index(TS_COL)
    m = pd.DataFrame({"src": src_ts_kept, "t_utc": t_utc})
    m["lat"] = m["src"].map(a[lat]).astype("float64")
    m["lon"] = m["src"].map(a[lon]).astype("float64")
    return m[["t_utc", "lat", "lon"]].reset_index(drop=True)


def load_extrasensory(root: Path, user: str, target_zone: str, year: int = 2026
                      ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Spec 03 §M3 interface: (truth, features) of one participant."""
    truth, feats, _, _, _ = prepare_user(Path(root), user, target_zone, year)
    return truth, feats
