"""`cpsedge data prepare --dataset extrasensory` (spec 03 §M3).

Writes, for every participant:
  data/truth/extrasensory/<owner>.parquet
  data/features/extrasensory/<owner>.parquet          (+ <owner>.coords.parquet, device-only)
  data/features/extrasensory/feature_names.json
and once:
  results/data/owners.csv
  results/data/prepare-extrasensory-<version>.jsonl   (one event per dropped row)

Owners: id "es_<first 8 hex of the UUID, lower case>". Time zone: Asia/Ho_Chi_Minh,
except `dst_test_owners.count` owners chosen by seed who get Europe/Rome and are
anchored over a DST change (alternately 2026-03-29 and 2026-10-25).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Mapping, Optional

import pandas as pd

from cpsedge.contracts.config import CommonConfig, read_yaml
from cpsedge.datasets.extrasensory import DEFAULT_LABELS, list_users, prepare_user
from cpsedge.datasets.split import temporal_split

DST_COVER_DATES = (date(2026, 3, 29), date(2026, 10, 25))
OWNERS_COLUMNS = [
    "owner", "dataset", "user", "time_zone", "n_minutes", "n_labelled", "n_cal_protected", "included", "reason",
    # extra report columns (spec 03 §M3 step 4)
    "n_days", "frac_label_missing", "label_delay_min", "n_coords_valid", "split_fallback",
    "anchor_first_day", "compacted_gaps", "dst_covered", "dropped_duplicate", "dropped_dst_gap",
    "rows_without_any_label", "n_protected_true", "negatives_without_location",
]


@dataclass
class PrepareConfig:
    raw_root: Path
    absloc_root: Optional[Path]
    data_root: Path
    results_root: Path
    common: CommonConfig
    labels: Mapping[str, str]
    version: str = "0.1.0"
    strict_location_negative: bool = False


def owner_id(user: str) -> str:
    return "es_" + user.split("-")[0][:8].lower()


def assign_zones(users: list[str], seed: int, default_zone: str, dst_count: int, dst_zone: str
                 ) -> dict[str, tuple[str, Optional[date]]]:
    """Deterministic: the dst_count users with the smallest sha256(seed|user) go to dst_zone."""
    ranked = sorted(users, key=lambda u: hashlib.sha256(f"{seed}|{u}".encode()).hexdigest())
    plan = {u: (default_zone, None) for u in users}
    for i, u in enumerate(sorted(ranked[:dst_count])):
        plan[u] = (dst_zone, DST_COVER_DATES[i % len(DST_COVER_DATES)])
    return plan


def load_label_map(path: Path, dataset: str = "extrasensory") -> dict[str, str]:
    d = read_yaml(path)[dataset]
    return dict(d["labels"]) if "labels" in d else {k: v for k, v in d.items() if isinstance(v, str) and ":" in v}


def _write_parquet(df: pd.DataFrame, path: Path, schema) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from cpsedge.contracts.parquet_schemas import check_table

    table = pa.Table.from_pandas(df, schema=schema, preserve_index=False)
    check_table(table, schema)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd")


def prepare_extrasensory(cfg: PrepareConfig) -> pd.DataFrame:
    import pyarrow as pa
    from cpsedge.contracts.parquet_schemas import features_schema, truth_schema

    common = cfg.common
    split_cfg = common.conformal.get("split", {})
    parts = tuple(split_cfg.get("parts", (0.5, 0.25, 0.25)))
    days_ge = int(split_cfg.get("day_boundaries_if_days_ge", 4))
    buffer_min = int(split_cfg.get("buffer_min", 30))
    n_min = common.owners.n_min_protected_calibration
    protected = common.protected_attribute
    if protected not in cfg.labels:
        raise ValueError(f"protected attribute {protected!r} has no label in the label map")

    users = list_users(cfg.raw_root)
    if not users:
        raise FileNotFoundError(f"no *.features_labels.csv.gz in {cfg.raw_root}")
    plan = assign_zones(users, common.seed, common.time_zone_default,
                        common.dst_test_owners.count, common.dst_test_owners.time_zone)

    truth_dir = cfg.data_root / "truth" / "extrasensory"
    feat_dir = cfg.data_root / "features" / "extrasensory"
    cfg.results_root.mkdir(parents=True, exist_ok=True)
    truth_dir.mkdir(parents=True, exist_ok=True)
    feat_dir.mkdir(parents=True, exist_ok=True)
    log_path = cfg.results_root / f"prepare-extrasensory-{cfg.version}.jsonl"
    rows, names_written = [], False
    label_names = tuple(cfg.labels)

    with open(log_path, "w", encoding="utf-8", newline="\n") as log:
        for user in users:
            zone, cover = plan[user]
            owner = owner_id(user)
            truth, feats, coords, rep, names = prepare_user(
                cfg.raw_root, user, zone, common.year, cfg.labels, cfg.absloc_root, cover=cover,
                strict_location_negative=cfg.strict_location_negative)
            for ev in rep.events:
                log.write(json.dumps({"owner": owner, **ev}, sort_keys=True) + "\n")

            _write_parquet(truth, truth_dir / f"{owner}.parquet", truth_schema(label_names))
            n_feat = sum(1 for c in feats.columns if c.startswith("f_"))
            n_mask = sum(1 for c in feats.columns if c.startswith("mask_"))
            _write_parquet(feats, feat_dir / f"{owner}.parquet", features_schema(n_feat, n_mask))
            if coords is not None:
                cschema = pa.schema([pa.field("t_utc", pa.int64(), nullable=False),
                                     pa.field("lat", pa.float64()), pa.field("lon", pa.float64())])
                _write_parquet(coords, feat_dir / f"{owner}.coords.parquet", cschema)
            if not names_written:
                (feat_dir / "feature_names.json").write_text(
                    json.dumps(names, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
                names_written = True

            lab = truth[f"label_{protected}"]
            sp = temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(),
                                lab.notna().to_numpy(), parts, days_ge, buffer_min)
            is_prot = (lab == True).fillna(False).to_numpy(dtype=bool)  # noqa: E712
            n_cal_prot = int((is_prot & sp.mask("cal")).sum())
            n_days = int(truth["date_local"].nunique())
            if n_days < 2:
                included, reason = 0, "too_short"
            elif not bool((lab == True).any()):  # noqa: E712
                included, reason = 0, "no_protected_label"
            elif n_cal_prot < n_min:
                included, reason = 0, f"n_cal_protected<{n_min}"
            else:
                included, reason = 1, ""
            rows.append({
                "owner": owner, "dataset": "extrasensory", "user": user, "time_zone": zone,
                "n_minutes": len(truth), "n_labelled": int(lab.notna().sum()), "n_cal_protected": n_cal_prot,
                "included": included, "reason": reason,
                "n_days": n_days, "frac_label_missing": round(float(lab.isna().mean()), 6),
                "label_delay_min": "",  # self-reported labels: delay not derivable from the release
                "n_coords_valid": int(coords["lat"].notna().sum()) if coords is not None else 0,
                "split_fallback": int(sp.fallback),
                "anchor_first_day": rep.anchor_first_day, "compacted_gaps": rep.compacted_gaps,
                "dst_covered": "" if rep.dst_covered is None else int(rep.dst_covered),
                "dropped_duplicate": rep.dropped_duplicate, "dropped_dst_gap": rep.dropped_dst_gap,
                "rows_without_any_label": rep.rows_without_any_label,
                "n_protected_true": int((lab == True).sum()),  # noqa: E712
                "negatives_without_location": rep.negatives_without_location,
            })

    owners = pd.DataFrame(rows, columns=OWNERS_COLUMNS).sort_values("owner").reset_index(drop=True)
    owners.to_csv(cfg.results_root / "owners.csv", index=False, lineterminator="\n")
    return owners
