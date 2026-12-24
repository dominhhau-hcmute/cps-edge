"""Forward-only adaptive calibration: `aci` and `rolling` (spec 04 §M6.2 table).

Both start from the Mondrian calibration and process the test minutes in time
order. The set of a minute is computed with the state of that moment and frozen
(it is the C2 of that record). A label of minute r becomes usable only at
t_r + label_delay; it can change the sets of LATER minutes only (test_forward_only).

aci      per class c: alpha_c <- alpha_c + gamma * (eps_c - err), err = 1 when the
         true class c of a labelled minute was not in its issued set;
         q_c = k-th smallest calibration score, k = ceil((n_c+1)(1-alpha_c))
         (alpha_c <= 0 -> +inf, k <= 0 -> -inf).
rolling  every `every_h` hours, q_c is recomputed on the most recent n_c labelled
         scores of class c available at that time (calibration + delayed test labels).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from cpsedge.predsvc.conformal import CLASSES, nonconformity, quantile_threshold


@dataclass
class OnlineResult:
    sets: list[list[str]]
    q_rows: list[dict]            # q_hat used for each row
    eps_rows: list[dict]          # alpha (aci) / eps (rolling) used for each row
    updates: int = 0
    trajectory: dict = field(default_factory=dict)


def _q_from_alpha(sorted_scores: np.ndarray, alpha: float) -> float:
    n = len(sorted_scores)
    if alpha <= 0:
        return math.inf
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        return math.inf
    if k <= 0:
        return -math.inf
    return float(sorted_scores[k - 1])


def _set_of(p: float, q: dict) -> list[str]:
    s = [c for c, m in (("true", (1.0 - p) <= q["true"]), ("false", p <= q["false"])) if m]
    return s if s else list(CLASSES)


def online_sets(
    method: str,
    p_test: np.ndarray,
    t_test: np.ndarray,
    y_test: list[Optional[bool]],
    p_cal: np.ndarray,
    y_cal: np.ndarray,
    t_cal: np.ndarray,
    eps: dict,
    gamma: float = 0.005,
    label_delay_s: int = 3600,
    every_h: float = 6.0,
) -> OnlineResult:
    p_test = np.asarray(p_test, dtype=float)
    t_test = np.asarray(t_test, dtype=np.int64)
    y_cal = np.asarray(y_cal, dtype=bool)
    s_cal = nonconformity(p_cal, y_cal)
    cal_sorted = {c: np.sort(s_cal[y_cal if c == "true" else ~y_cal]) for c in CLASSES}
    n_c = {c: len(cal_sorted[c]) for c in CLASSES}

    # labelled test minutes become feedback at t + delay, in time order
    fb = [(int(t_test[i]) + label_delay_s, i) for i in range(len(t_test)) if y_test[i] is not None]
    fb.sort()
    j = 0
    sets: list[list[str]] = [None] * len(p_test)  # type: ignore[list-item]
    q_rows, eps_rows = [], []
    updates = 0

    if method == "aci":
        alpha = {c: float(eps[c]) for c in CLASSES}
        q = {c: _q_from_alpha(cal_sorted[c], alpha[c]) for c in CLASSES}
        a_min = dict(alpha)
        a_max = dict(alpha)
        for i in range(len(p_test)):
            while j < len(fb) and fb[j][0] <= t_test[i]:
                r = fb[j][1]
                c = "true" if y_test[r] else "false"
                err = 0.0 if c in sets[r] else 1.0
                alpha[c] += gamma * (eps[c] - err)
                q[c] = _q_from_alpha(cal_sorted[c], alpha[c])
                a_min[c], a_max[c] = min(a_min[c], alpha[c]), max(a_max[c], alpha[c])
                updates += 1
                j += 1
            sets[i] = _set_of(p_test[i], q)
            q_rows.append(dict(q))
            eps_rows.append({c: round(alpha[c], 8) for c in CLASSES})
        traj = {"gamma": gamma, "alpha_final": alpha, "alpha_min": a_min, "alpha_max": a_max}
        return OnlineResult(sets, q_rows, eps_rows, updates, traj)

    if method == "rolling":
        # pools of (time, score) per class, cal first
        pools = {c: list(zip(np.asarray(t_cal, dtype=np.int64)[y_cal if c == "true" else ~y_cal].tolist(),
                             s_cal[y_cal if c == "true" else ~y_cal].tolist())) for c in CLASSES}
        q = {c: quantile_threshold(cal_sorted[c], eps[c])[0] for c in CLASSES}
        step = int(every_h * 3600)
        next_recompute = int(t_test[0]) + step if len(t_test) else 0
        recomputes = 0
        for i in range(len(p_test)):
            while len(t_test) and t_test[i] >= next_recompute:
                while j < len(fb) and fb[j][0] <= next_recompute:
                    r = fb[j][1]
                    c = "true" if y_test[r] else "false"
                    pools[c].append((int(t_test[r]), float(nonconformity(np.array([p_test[r]]),
                                                                         np.array([c == "true"]))[0])))
                    updates += 1
                    j += 1
                for c in CLASSES:
                    recent = sorted(pools[c])[-n_c[c]:] if n_c[c] else []
                    q[c] = quantile_threshold(np.array([s for _, s in recent]), eps[c])[0] if recent else math.inf
                recomputes += 1
                next_recompute += step
            sets[i] = _set_of(p_test[i], q)
            q_rows.append(dict(q))
            eps_rows.append(dict(eps))
        return OnlineResult(sets, q_rows, eps_rows, updates, {"every_h": every_h, "recomputes": recomputes})

    raise ValueError(f"unknown online method {method!r}")
