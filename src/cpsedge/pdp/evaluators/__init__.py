"""Pluggable evaluators selected by the arm configuration."""
from __future__ import annotations

from cpsedge.pdp.evaluators.base import Evaluator, KeyDecision


def make_evaluator(name: str, schema, k=None, timeout_ms: int = 2000, arm=None) -> Evaluator:
    if name == "exact":
        from cpsedge.pdp.evaluators.exact import ExactEvaluator
        return ExactEvaluator(schema, k, timeout_ms)
    if name == "kleene":
        from cpsedge.pdp.evaluators.exact import KleeneEvaluator
        return KleeneEvaluator()
    if name == "bdd":
        from cpsedge.pdp.evaluators.bdd_eval import BddKeyEvaluator
        return BddKeyEvaluator(schema, k)
    if name in ("cedar_default", "cedar_strict", "cedar_partial"):
        from cpsedge.pdp.evaluators.cedar_eval import CedarEvaluator
        return CedarEvaluator(schema, name.split("_", 1)[1])
    if name == "llm":
        from cpsedge.pdp.evaluators.llm_eval import LlmEvaluator
        return LlmEvaluator(schema, getattr(arm, "llm_model", None), getattr(arm, "llm_seed", 0))
    raise ValueError(f"unknown evaluator {name!r}")


__all__ = ["Evaluator", "KeyDecision", "make_evaluator"]
