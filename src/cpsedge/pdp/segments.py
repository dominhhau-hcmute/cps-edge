"""Merge per-record outcomes into segments (spec 06 §M13 step 6)."""
from __future__ import annotations

from datetime import timedelta
from typing import Sequence

from cpsedge.contracts import Segment
from cpsedge.pdp.evaluators.base import KeyDecision
from cpsedge.pdp.types import RecordOutcome


def merge_segments(outcomes: Sequence[RecordOutcome], key_decisions: Sequence[KeyDecision],
                   period_s: int, veto_vias: dict[str, KeyDecision] | None = None) -> list[Segment]:
    """Consecutive records with the same outcome and no time gap form one segment.

    `via` / `reason` of a segment are those of its records when they agree, else "mixed".
    Withhold segments carry the union of their keys' unknown attributes and deciding sets.
    """
    step = timedelta(seconds=period_s)
    segments: list[Segment] = []
    run: list[RecordOutcome] = []

    def flush() -> None:
        if not run:
            return
        vias = {r.via for r in run}
        kds = [key_decisions[r.key] for r in run if r.via != "veto"]
        reasons = {kd.reason for kd in kds if kd.reason}
        seg = {
            "from": run[0].t_utc,
            "to": run[-1].t_utc + step,
            "n": len(run),
            "outcome": run[0].outcome,
            "via": vias.pop() if len(vias) == 1 else "mixed",
        }
        if len(reasons) == 1 and run[0].outcome == "redact":
            seg["reason"] = reasons.pop()
        if run[0].outcome == "withhold":
            unknown = sorted({a for kd in kds for a in (kd.unknown or [])})
            dsets: list[list[str]] = []
            for kd in kds:
                for d in kd.deciding_sets or []:
                    if d not in dsets:
                        dsets.append(d)
            if any(r.via == "veto" for r in run):
                seg["reason"] = "veto"
            if unknown:
                seg["unknown"] = unknown
            if dsets:
                seg["deciding_sets"] = dsets
        segments.append(Segment.model_validate(seg))

    for r in outcomes:
        if run and (r.outcome != run[-1].outcome or r.t_utc != run[-1].t_utc + step):
            flush()
            run = []
        run.append(r)
    flush()
    return segments


def expand_segments(segments: Sequence[Segment], period_s: int) -> list[tuple]:
    """(t_utc, outcome) for every record slot a segment covers (tests and the PEP)."""
    step = timedelta(seconds=period_s)
    out = []
    for s in segments:
        t = s.from_
        for _ in range(s.n):
            out.append((t, s.outcome))
            t += step
    return out
