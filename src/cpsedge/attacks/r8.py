"""E05 (exploratory): workload R8 = W3f, a W3b variant with repeats spread over the whole trace (PREREG v1.0 §7 item 3).

Same targets as W3b (`w3.targets`); per target R requests at t.end + delay + k * step, k = 0..R-1,
step = max(0, T_end - t.end - delay) / R, T_end = end of the owner's trace (truth.window[1]); t_access floored to the
second as `w3.w3b`. A target at the very end of the trace has step = 0 (R requests at the same instant).
The number of repeats (8) and the step are choices of the E05 spec, not of PREREG.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Sequence

from cpsedge.attacks.truth import OwnerTruth
from cpsedge.attacks.w3 import MIN, Target
from cpsedge.contracts import Request
from cpsedge.workloads.gen import _request


def spread_step(truth: OwnerTruth, t: Target, R: int = 8, delay_min: int = 5) -> timedelta:
    rest = truth.window[1] - t.end - delay_min * MIN
    return max(rest, timedelta(0)) / R


def w3b_spread(truth: OwnerTruth, tg: Sequence[Target], R: int = 8, delay_min: int = 5) -> list[Request]:
    out, i = [], 0
    for t in tg:
        step = spread_step(truth, t, R, delay_min)
        for k in range(R):
            ta = t.end + delay_min * MIN + k * step
            out.append(_request("W3f", truth.owner, i, t.consumer, t.start, t.end, ta.replace(microsecond=0),
                                repeat_index=k, attacker="repeat_spread_R8"))
            i += 1
    return out


__all__ = ["w3b_spread", "spread_step"]
