"""Per-record veto (spec 06 §M13 step 5, Corollary 2 "Anchoring suffices").

The veto recomputes the set of an estimated attribute from the record's own
stored scores and the CURRENT calibration state, and may only turn a release
into a withhold. It never vetoes per key: two records with the same frozen set
can have different scores.
"""
from __future__ import annotations

from typing import Callable, Mapping, Optional

from cpsedge.pdp.keys import label_value
from cpsedge.pdp.types import RecordEvidence


def mondrian_labels(scores: Mapping[str, float], q_hat: Mapping[str, float]) -> list[str]:
    """Gamma(x) = {c : 1 - p(c|x) <= q_c}; empty -> every label (spec 04 §M6.2 step 4)."""
    labels = sorted(scores)
    out = [c for c in labels if 1.0 - scores[c] <= q_hat[c]]
    return out if out else labels


def veto_from_scores(schema, q_hat_now: Mapping[str, Mapping[str, float]]
                     ) -> Callable[[RecordEvidence], Optional[dict[str, list]]]:
    """Build `DecideContext.veto_sets` for a calibration state {attr: {label: q_hat}}."""

    def fresh(rec: RecordEvidence) -> Optional[dict[str, list]]:
        out: dict[str, list] = {}
        for attr, q in q_hat_now.items():
            scores = rec.p_hat.get(attr)
            if not scores:
                continue  # no stored scores: cannot veto this record (e.g. outside retention)
            spec = schema.attributes[attr]
            out[attr] = [label_value(spec, c) for c in mondrian_labels(scores, q)]
        return out or None

    return fresh
