"""Pilot owner selection, PREREG D3 (spec 08 §M18.4, §M18.6).

Uses owners.csv columns only (data properties), never a result. The rule:
  eligible = included == 1 AND n_days >= min_days AND n_cal_protected >= min_ncal
  pilot    = n owners drawn without replacement from the sorted eligible list,
             numpy.random.default_rng(seed).choice(...), then sorted.
The file records the rule, the seed and the sha256 of owners.csv, so anyone can redo it.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class PilotRule:
    n: int = 10
    min_days: int = 7
    min_ncal: int = 200
    seed: int = 20261106


def eligible_owners(owners: pd.DataFrame, rule: PilotRule) -> list[str]:
    m = (owners["included"] == 1) & (owners["n_days"] >= rule.min_days) & (owners["n_cal_protected"] >= rule.min_ncal)
    return sorted(owners.loc[m, "owner"].tolist())


def select_pilot(owners: pd.DataFrame, rule: PilotRule) -> list[str]:
    pool = eligible_owners(owners, rule)
    if len(pool) < rule.n:
        raise ValueError(f"only {len(pool)} eligible owners for a pilot of {rule.n}")
    idx = np.random.default_rng(rule.seed).choice(len(pool), size=rule.n, replace=False)
    return sorted(pool[i] for i in idx)


def write_pilot_file(path: Path, owners_csv: Path, rule: PilotRule, force: bool = False) -> list[str]:
    if path.exists() and not force:
        raise FileExistsError(f"{path} exists: the pilot set is frozen once drawn (use --force only with a Deviation)")
    owners = pd.read_csv(owners_csv)
    chosen = select_pilot(owners, rule)
    digest = hashlib.sha256(Path(owners_csv).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    lines = [
        "# Pilot owners, PREREG D3. One owner per line; lines starting with # are comments.",
        f"# rule: included==1 and n_days>={rule.min_days} and n_cal_protected>={rule.min_ncal}; "
        f"n={rule.n}; numpy default_rng({rule.seed}).choice over the sorted eligible list",
        f"# eligible: {len(eligible_owners(owners, rule))} of {len(owners)} owners",
        f"# owners.csv sha256: {digest}",
        f"# drawn: {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        *chosen,
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return chosen


def read_owner_file(path: Path) -> list[str]:
    return [ln.strip() for ln in Path(path).read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]
