"""M6.6 RefreshEvidence: sets recomputed at access time, ONLY for the baseline arms REFRESH-* (spec 04 §M6.6).

Never written to M7: the sets live for one evaluation. They let RQ1 measure attack A3.

REFRESH-ROLL  the calibration state of the latest 6-hour recalibration before t_a, applied to every record,
              old ones included. States are taken from the forward-only ACI trajectory of M6 (only labels
              available before the boundary) at boundaries anchor + k * every_h, anchor = first record of the
              trace (the same boundaries as workload W3e). The same states drive the veto of FRESH-VETO.
REFRESH-RAND  randomised conformal p-value p(c) = (#{s_i > s_c} + U (#{s_i = s_c} + 1)) / (n_c + 1) against the
              calibration scores of class c, with U ~ Uniform(0, 1) drawn afresh for each evaluation
              (key = seed, request_id, record_id); c is in the set iff p(c) > alpha_c, alpha_c of the SAME
              6-hour state as REFRESH-ROLL, so RAND and ROLL differ only by randomisation (spec 07 §7.2: report
              randomness within a state apart from recalibration across states).
REFRESH-PIN   (E05, exploratory) the state of the FIRST boundary at or after the record's time
              (k_r = ceil((t_r - anchor) / every_h)), fixed for ever whatever t_access; the set rule of ROLL.
              Whether that boundary has come yet is decided by the caller (context/assemble.py), which uses the
              frozen set before it.
An empty set becomes the full domain (as for the frozen sets of M6).
Each evaluation can be logged as {record_id, t_access, state_id, set} (raw/refresh_<arm>.jsonl).
"""
from __future__ import annotations

import bisect
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Optional

from cpsedge.enterprise_sim.rng import uniform

UTC = timezone.utc
CLASSES = ("true", "false")


def _num(v) -> float:
    if isinstance(v, str):
        return {"inf": math.inf, "Infinity": math.inf, "-inf": -math.inf, "-Infinity": -math.inf}.get(v, float(v))
    return float(v)


def _class_set(classes: list[str]) -> list[bool]:
    return [c == "true" for c in (classes or list(CLASSES))]


@dataclass
class RefreshEvidence:
    mode: Literal["roll", "rand", "pin"]
    times: list[int]                      # epoch seconds of the annotated minutes, sorted
    q_rows: list[dict]                    # q_hat in force at each minute (ACI trajectory)
    a_rows: list[dict]                    # alpha in force at each minute
    cal_sorted: dict[str, list[float]]    # sorted calibration scores per class
    attr: str = "atHome"
    every_h: float = 6.0
    seed: int = 0
    log: Optional[list] = field(default=None)

    @classmethod
    def load(cls, ann_path: str | Path, calibration_path: str | Path, mode: str, *, attr: str = "atHome",
             every_h: float = 6.0, seed: int = 0, keep_log: bool = False) -> "RefreshEvidence":
        import pandas as pd

        df = pd.read_parquet(ann_path, columns=["t_utc", "attr", "qhat_json", "eps_json"])
        df = df[df["attr"] == attr]
        rows = sorted((int(t) if not hasattr(t, "timestamp") else int(t.timestamp()), q, a)
                      for t, q, a in zip(df["t_utc"], df["qhat_json"], df["eps_json"]))
        cj = json.loads(Path(calibration_path).read_text(encoding="utf-8"))
        if "cal_scores" not in cj:
            raise ValueError(f"{calibration_path}: no cal_scores (rerun `cpsedge device calibrate`)")
        return cls(mode=mode, times=[r[0] for r in rows],
                   q_rows=[{c: _num(v) for c, v in json.loads(r[1]).items()} for r in rows],
                   a_rows=[{c: _num(v) for c, v in json.loads(r[2]).items()} for r in rows],
                   cal_sorted={c: sorted(float(x) for x in cj["cal_scores"][c]) for c in CLASSES},
                   attr=attr, every_h=every_h, seed=seed, log=[] if keep_log else None)

    # ------------------------------------------------------------------ states
    @property
    def anchor(self) -> int:
        return self.times[0]

    def boundary(self, t_access: datetime) -> tuple[int, int]:
        """(state index k, boundary epoch) of the latest every_h boundary at or before t_access."""
        step = int(self.every_h * 3600)
        k = max((int(t_access.timestamp()) - self.anchor) // step, 0)
        return k, self.anchor + k * step

    def pin_boundary(self, t_record: datetime) -> tuple[int, int]:
        """(k_r, boundary epoch) of the first every_h boundary at or after the record's time (E05, REFRESH-PIN)."""
        step = int(self.every_h * 3600)
        k = max(math.ceil((int(t_record.timestamp()) - self.anchor) / step), 0)
        return k, self.anchor + k * step

    def _row_at(self, epoch: int) -> Optional[int]:
        i = bisect.bisect_right(self.times, epoch) - 1
        return i if i >= 0 else None

    def roll_state(self, t_access: datetime) -> tuple[str, Optional[dict], Optional[dict]]:
        """(state_id, q_hat, alpha) of REFRESH-ROLL at t_access (None before the first minute)."""
        k, b = self.boundary(t_access)
        i = self._row_at(b)
        return f"roll-{k}", (self.q_rows[i] if i is not None else None), (self.a_rows[i] if i is not None else None)

    # ------------------------------------------------------------------ sets
    def set_for(self, p_true: float, t_access: datetime, request_id: str, record_id: str,
                t_record: Optional[datetime] = None) -> list[bool]:
        if self.mode == "pin":
            if t_record is None:
                raise ValueError("REFRESH-PIN needs t_record")
            k_r, b = self.pin_boundary(t_record)
            i = self._row_at(b)
            sid, q, a = f"pin-{k_r}", (self.q_rows[i] if i is not None else None), None
        else:
            sid, q, a = self.roll_state(t_access)
        if q is None:
            out = [True, False]
        elif self.mode in ("roll", "pin"):
            out = _class_set([c for c, m in (("true", (1.0 - p_true) <= q["true"]),
                                               ("false", p_true <= q["false"])) if m])
        else:
            alpha = a                                   # same 6-hour state as ROLL: only the tie-breaking differs
            u = uniform(self.seed, "refresh-rand", request_id, record_id)
            keep = []
            for c in CLASSES:
                s_c = (1.0 - p_true) if c == "true" else p_true
                xs = self.cal_sorted[c]
                gt = len(xs) - bisect.bisect_right(xs, s_c)
                eq = bisect.bisect_right(xs, s_c) - bisect.bisect_left(xs, s_c)
                p = (gt + u * (eq + 1)) / (len(xs) + 1)
                if p > alpha[c]:
                    keep.append(c)
            out = _class_set(keep)
        if self.log is not None:
            self.log.append({"record_id": record_id, "t_access": t_access.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             "state_id": sid, "set": out})
        return out

    def evidence(self, rec_p_hat: dict, t_access: datetime, request_id: str, record_id: str,
                 t_record: Optional[datetime] = None) -> Optional[list[bool]]:
        """Set of the protected attribute for a stored record (p_hat from M7), or None without scores."""
        ph = rec_p_hat.get(self.attr) if rec_p_hat else None
        if not ph or "true" not in ph:
            return None
        return self.set_for(float(ph["true"]), t_access, request_id, record_id, t_record=t_record)


__all__ = ["RefreshEvidence"]
