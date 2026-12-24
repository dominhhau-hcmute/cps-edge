"""Temporal train / calibration / test split per user (spec 04 §M6.2 step 1, C05).

Shared by M3 (to count n_cal_protected for owners.csv) and M6 (to fit and
calibrate), so both see exactly the same calibration minutes.

- >= `day_boundaries_if_days_ge` local days: cut at local day boundaries; the
  number of days per part is floor of the cumulative fractions (each part >= 1 day);
- otherwise: cut at time quantiles of the labelled minutes; `fallback=True`
  (owners.csv / calibration.json: split_fallback = 1, reported separately);
- the first `buffer_min` minutes after each cut are marked "buffer" and belong
  to no part, so no feature window overlaps two parts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np


@dataclass(frozen=True)
class SplitResult:
    part: np.ndarray            # "train" | "cal" | "test" | "buffer", one per row
    fallback: bool
    cuts_utc: tuple[int, int]   # epoch seconds where cal and test start
    days: dict                  # {"train": [...], "cal": [...], "test": [...]} local dates (day split only)

    def mask(self, name: str) -> np.ndarray:
        return self.part == name


def _day_counts(n_days: int, parts: Sequence[float]) -> tuple[int, int]:
    a = max(1, math.floor(n_days * parts[0]))
    b = max(a + 1, math.floor(n_days * (parts[0] + parts[1])))
    b = min(b, n_days - 1)
    return a, b


def temporal_split(
    t_utc: np.ndarray,
    date_local: np.ndarray,
    labelled: np.ndarray,
    parts: Sequence[float] = (0.5, 0.25, 0.25),
    day_boundaries_if_days_ge: int = 4,
    buffer_min: int = 30,
) -> SplitResult:
    t_utc = np.asarray(t_utc, dtype=np.int64)
    date_local = np.asarray(date_local).astype(str)
    labelled = np.asarray(labelled, dtype=bool)
    if len(t_utc) == 0:
        return SplitResult(np.array([], dtype=object), True, (0, 0), {})
    if np.any(np.diff(t_utc) < 0):
        raise ValueError("rows must be sorted by t_utc")

    days = sorted(set(date_local.tolist()))
    part = np.empty(len(t_utc), dtype=object)
    if len(days) >= day_boundaries_if_days_ge:
        a, b = _day_counts(len(days), parts)
        groups = {"train": days[:a], "cal": days[a:b], "test": days[b:]}
        for name, ds in groups.items():
            part[np.isin(date_local, ds)] = name
        cal_start = int(t_utc[part == "cal"].min())
        test_start = int(t_utc[part == "test"].min())
        fallback = False
    else:
        src = t_utc[labelled] if labelled.any() else t_utc
        cal_start = int(np.quantile(src, parts[0], method="lower"))
        test_start = int(np.quantile(src, parts[0] + parts[1], method="lower"))
        part[:] = "train"
        part[t_utc >= cal_start] = "cal"
        part[t_utc >= test_start] = "test"
        groups = {}
        fallback = True

    buf = buffer_min * 60
    for cut in (cal_start, test_start):
        part[(t_utc >= cut) & (t_utc < cut + buf)] = "buffer"
    return SplitResult(part, fallback, (cal_start, test_start), groups)
