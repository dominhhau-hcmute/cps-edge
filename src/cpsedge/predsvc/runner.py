"""`cpsedge device calibrate` (spec 04 §M6.1, §M6.4).

Reads   data/truth/<ds>/<owner>.parquet, data/features/<ds>/<owner>.parquet, results/data/owners.csv
Writes  data/annotations/<method>/<owner>.parquet            (C2 rows of the test part)
        data/annotations/<method>/<owner>.calibration.json
        results/rq2/raw/coverage_<method>_<owner>.jsonl      (one line per class)
        results/m6/coverage_<method>-<version>.csv          (one row per owner and class, quick look)
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import pandas as pd

from cpsedge.predsvc.service import OwnerResult, binomial_ci, run_owner


@dataclass
class CalibrateConfig:
    data_root: Path
    results_root: Path
    dataset: str
    method: str
    attr: str
    eps: dict
    split_cfg: dict
    model_kind: str = "hgb_select"
    seed: int = 0
    version: str = "0.1.0"
    aci_gamma: float = 0.005
    label_delay_min: int = 60
    rolling_every_h: float = 6.0


def _read(path: Path) -> pd.DataFrame:
    import pyarrow.parquet as pq
    return pq.read_table(path).to_pandas()


def _write_annotations(df: pd.DataFrame, path: Path) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq
    from cpsedge.contracts.parquet_schemas import ANNOTATIONS, check_table

    table = pa.Table.from_pandas(df, schema=ANNOTATIONS, preserve_index=False)
    check_table(table, ANNOTATIONS)
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path, compression="zstd")


def select_owners(owners_csv: Path, only: Optional[list[str]] = None, limit: Optional[int] = None) -> list[str]:
    o = pd.read_csv(owners_csv)
    if only:
        missing = sorted(set(only) - set(o.owner))
        if missing:
            raise ValueError(f"unknown owners {missing}")
        return list(only)
    chosen = o[o.included == 1].sort_values("owner").owner.tolist()
    return chosen[:limit] if limit else chosen


def calibrate_owner(cfg: CalibrateConfig, owner: str) -> OwnerResult:
    truth = _read(cfg.data_root / "truth" / cfg.dataset / f"{owner}.parquet")
    feats = _read(cfg.data_root / "features" / cfg.dataset / f"{owner}.parquet")
    res = run_owner(owner, truth, feats, cfg.attr, cfg.method, cfg.eps, cfg.split_cfg,
                    cfg.model_kind, cfg.seed, f"predsvc-{cfg.version}", aci_gamma=cfg.aci_gamma,
                    label_delay_min=cfg.label_delay_min, rolling_every_h=cfg.rolling_every_h)

    out = cfg.data_root / "annotations" / cfg.method
    _write_annotations(res.annotations, out / f"{owner}.parquet")
    (out / f"{owner}.calibration.json").write_text(
        json.dumps(res.calibration_json, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8", newline="\n")
    raw = cfg.results_root / "rq2" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    with open(raw / f"coverage_{cfg.method}_{owner}.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for row in res.coverage:
            f.write(json.dumps({"owner": owner, "attr": cfg.attr, "method": cfg.method, **row}, sort_keys=True) + "\n")
    return res


def coverage_csv_path(cfg: CalibrateConfig) -> Path:
    tag = f"{cfg.method}-g{cfg.aci_gamma}" if cfg.method == "aci" else cfg.method
    return cfg.results_root / "m6" / f"coverage_{tag}-{cfg.version}.csv"


def owner_outputs(cfg: CalibrateConfig, owner: str) -> dict[str, Path]:
    """Files written by calibrate_owner for one owner (for result bundles)."""
    ann = cfg.data_root / "annotations" / cfg.method
    return {"annotations": ann / f"{owner}.parquet", "calibration": ann / f"{owner}.calibration.json",
            "raw": cfg.results_root / "rq2" / "raw" / f"coverage_{cfg.method}_{owner}.jsonl"}


def owner_inputs(cfg: CalibrateConfig, owner: str) -> list[Path]:
    d = cfg.data_root
    return [d / "truth" / cfg.dataset / f"{owner}.parquet", d / "features" / cfg.dataset / f"{owner}.parquet",
            d / "features" / cfg.dataset / f"{owner}.coords.parquet"]


def calibrate_many(cfg: CalibrateConfig, owners: list[str]) -> pd.DataFrame:
    """Calibrate every owner; one owner failing does not stop the run (its error is a row)."""
    import sys
    import traceback

    rows = []
    for i, owner in enumerate(owners, 1):
        print(f"[{i}/{len(owners)}] {owner}", file=sys.stderr, flush=True)
        try:
            res = calibrate_owner(cfg, owner)
        except Exception as e:  # noqa: BLE001 - recorded, reported, the run goes on
            traceback.print_exc()
            rows.append({"owner": owner, "attr": cfg.attr, "method": cfg.method, "class": "error",
                         "status": f"{type(e).__name__}: {e}"})
            continue
        cal = res.calibration
        status = "ok" if sum(c["n_test"] for c in res.coverage) else "no_test_rows"
        for c in res.coverage:
            lo, hi = binomial_ci(c["covered"], c["n_test"])
            target = (1 - cfg.eps.get(c["class"], float("nan"))
                      if cfg.method in ("mondrian", "marginal", "aci", "rolling") else None)
            rows.append({
                "owner": owner, "attr": cfg.attr, "method": cfg.method, "class": c["class"],
                "n_cal": cal.n_c.get(c["class"], cal.n_c.get("all")),
                "q_hat": cal.q_hat.get(c["class"]),
                "n_test": c["n_test"], "covered": c["covered"], "coverage": c["coverage"],
                "ci_lo": lo, "ci_hi": hi, "target": target,
                "frac_full_domain": c["frac_full_domain"],
                "longest_miss_run_min": c["longest_miss_run_min"],
                "split_fallback": int(res.split.fallback), "model": res.model.kind,
                "selected": (res.model.selection or {}).get("chosen"), "status": status,
            })
    df = pd.DataFrame(rows)
    path = coverage_csv_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, lineterminator="\n")
    return df
