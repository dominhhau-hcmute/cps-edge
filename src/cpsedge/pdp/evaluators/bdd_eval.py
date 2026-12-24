"""`bdd` evaluator (arm BDD). Needs the `dd` package."""
from __future__ import annotations

import json
from typing import Any, Mapping

from cpsedge.compiler.ir import Node
from cpsedge.compiler.schema_check import KSpec
from cpsedge.pdp.evaluators.base import KeyDecision


class BddKeyEvaluator:
    name = "bdd"

    def __init__(self, schema, k: KSpec | None = None):
        self.schema = schema
        self.k = k or KSpec()
        self._cache: dict[str, Any] = {}

    def decide(self, node: Node, sigma: Mapping[str, list], **_: Any) -> KeyDecision:
        from cpsedge.compiler.bdd import BddEvaluator

        key = json.dumps(node, sort_keys=True)
        ev = self._cache.get(key)
        if ev is None:
            ev = self._cache[key] = BddEvaluator(node, self.schema, self.k)
        out = ev.outcome(sigma)
        if out == "inconsistent":
            return KeyDecision("redact", "bdd", reason="inconsistent_evidence")
        if out == "withhold":            # name what is unknown, so M14 knows what to ask
            from cpsedge.pdp.evaluators.exact import unknown_attrs

            return KeyDecision(out, "bdd", unknown=unknown_attrs(node, sigma))
        return KeyDecision(out, "bdd")
