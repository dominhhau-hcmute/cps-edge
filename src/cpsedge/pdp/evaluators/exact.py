"""`exact` (Kleene prefilter, then Z3) and `kleene` evaluators (spec 06 §M13 step 3)."""
from __future__ import annotations

from typing import Any, Mapping

from cpsedge.compiler import kleene
from cpsedge.compiler.ir import Node
from cpsedge.compiler.schema_check import KSpec
from cpsedge.compiler.ir import attributes, values_of
from cpsedge.pdp.evaluators.base import KeyDecision


def unknown_attrs(node: Node, sigma: Mapping[str, list]) -> list[str]:
    """Attributes read by phi whose evidence is not a singleton (no z3 needed)."""
    out = []
    for a in sorted(attributes(node)):
        vals = values_of(sigma, a)
        if vals is None or len(vals) != 1:
            out.append(a)
    return out


class ExactEvaluator:
    """Algorithm 1: Kleene T/F decides; otherwise two Z3 calls.

    W_K(sigma) empty -> redact (inconsistent_evidence); solver timeout -> redact.
    When K has extra constraints the prefilter is skipped: Kleene cannot see them.
    """

    name = "exact"

    def __init__(self, schema, k: KSpec | None = None, timeout_ms: int = 2000, deciding_sets: bool = True):
        from cpsedge.compiler.z3enc import Z3Encoder

        self.k = k or KSpec()
        self.enc = Z3Encoder(schema, self.k)
        self.timeout_ms = timeout_ms
        self.with_deciding_sets = deciding_sets

    def decide(self, node: Node, sigma: Mapping[str, list], **_: Any) -> KeyDecision:
        from cpsedge.compiler.z3enc import exact_outcome

        if not self.k.extra and all(len(v) > 0 for v in sigma.values()):
            tv = kleene(node, sigma)
            if tv == "T":
                return KeyDecision("release", "kleene", prefilter=True)
            if tv == "F":
                return KeyDecision("redact", "kleene", prefilter=True)
        r = exact_outcome(node, sigma, self.enc, self.timeout_ms, self.with_deciding_sets)
        if r.outcome == "timeout":
            return KeyDecision("redact", "smt", reason="solver_timeout", smt_calls=r.smt_calls, timeout=True)
        if r.outcome == "inconsistent":
            return KeyDecision("redact", "smt", reason="inconsistent_evidence", smt_calls=r.smt_calls)
        if r.outcome == "withhold":
            return KeyDecision("withhold", "smt", unknown=r.unknown, deciding_sets=r.deciding_sets,
                               smt_calls=r.smt_calls)
        return KeyDecision(r.outcome, "smt", smt_calls=r.smt_calls)


class KleeneEvaluator:
    """Arms KLEENE and REQ: U -> withhold."""

    name = "kleene"

    def decide(self, node: Node, sigma: Mapping[str, list], **_: Any) -> KeyDecision:
        tv = kleene(node, sigma)
        if tv == "T":
            return KeyDecision("release", "kleene", prefilter=True)
        if tv == "F":
            return KeyDecision("redact", "kleene", prefilter=True)
        return KeyDecision("withhold", "kleene", unknown=unknown_attrs(node, sigma))
