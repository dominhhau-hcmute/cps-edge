"""Conformal calibration and prediction sets (spec 04 §M6.2 step 3-4, §M6.3).

Score of a calibration point with true class y: s = 1 - p(y | x).
- mondrian (default): per true class c, n_c points, k = ceil((n_c+1)(1-eps_c)),
  q_c = s_(k) (k-th smallest), or +inf when k > n_c;
- marginal: one threshold over all calibration points, shared by every class;
- argmax: the singleton {argmax p} (arms REQ, ARGMAX, STRICT, LLM).
Prediction: Gamma(x) = {c : 1 - p(c|x) <= q_c}; an empty set becomes the full domain.

Classes are the strings "true" / "false" (the keys of eps and q_hat in C2).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Sequence

import numpy as np

CLASSES = ("true", "false")


@dataclass(frozen=True)
class Calibration:
    method: str
    eps: dict[str, float]
    n_c: dict[str, int]
    k_c: dict[str, int]
    q_hat: dict[str, float]
    extra: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        def f(x: float):
            return "inf" if math.isinf(x) else round(float(x), 10)
        return {"method": self.method, "eps": dict(self.eps), "n_c": dict(self.n_c), "k_c": dict(self.k_c),
                "q_hat": {c: f(v) for c, v in self.q_hat.items()}, **self.extra}


def conformal_rank(n: int, eps: float) -> int:
    return math.ceil((n + 1) * (1 - eps))


def quantile_threshold(scores: np.ndarray, eps: float) -> tuple[float, int]:
    """(q_hat, k): k-th smallest score, +inf when k > n (spec M6.3 `mondrian_qhat`)."""
    s = np.sort(np.asarray(scores, dtype=float))
    n = len(s)
    k = conformal_rank(n, eps)
    return (math.inf if k > n else float(s[k - 1])), k


def nonconformity(p_true: np.ndarray, y_true: np.ndarray) -> np.ndarray:
    """s_i = 1 - p(y_i | x_i) for binary labels (y=True -> class 'true')."""
    p_true = np.asarray(p_true, dtype=float)
    y = np.asarray(y_true, dtype=bool)
    return np.where(y, 1.0 - p_true, p_true)


def calibrate(p_true_cal: np.ndarray, y_cal: np.ndarray, method: str, eps: Mapping[str, float]) -> Calibration:
    y = np.asarray(y_cal, dtype=bool)
    s = nonconformity(p_true_cal, y)
    if method == "mondrian":
        q, k, n = {}, {}, {}
        for c, mask in (("true", y), ("false", ~y)):
            q[c], k[c] = quantile_threshold(s[mask], eps[c])
            n[c] = int(mask.sum())
        return Calibration("mondrian", dict(eps), n, k, q)
    if method == "marginal":
        e = min(eps.values())   # one level for all points: the strictest requested
        qv, kv = quantile_threshold(s, e)
        return Calibration("marginal", {c: e for c in CLASSES}, {"all": int(len(s))}, {"all": kv},
                           {c: qv for c in CLASSES})
    if method == "argmax":
        return Calibration("argmax", {}, {}, {}, {})
    raise ValueError(f"method {method!r}: use online.online_sets for aci/rolling; threshold, geofence come next")


def predict_sets(p_true: np.ndarray, cal: Calibration) -> list[list[str]]:
    """Prediction set per row, as class labels in the order ['true', 'false']."""
    p = np.asarray(p_true, dtype=float)
    if cal.method == "argmax":
        return [["true"] if x > 0.5 else ["false"] for x in p]   # tie 0.5 -> 'false' (not home)
    in_true = (1.0 - p) <= cal.q_hat["true"]
    in_false = p <= cal.q_hat["false"]           # 1 - p(false) = p(true)
    out = []
    for a, b in zip(in_true, in_false):
        s = [c for c, m in (("true", a), ("false", b)) if m]
        out.append(s if s else list(CLASSES))
    return out


def predict_set(p: Mapping[str, float], q: Mapping[str, float], domain: Sequence[str] = CLASSES) -> list[str]:
    """Spec M6.3 reference form: S = {c : 1 - p[c] <= q[c]}, empty -> domain."""
    s = [c for c in domain if 1 - p[c] <= q[c]]
    return s if s else list(domain)
