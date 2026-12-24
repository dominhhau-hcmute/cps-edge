"""Evaluator interface (spec 06 §M13 "Bộ đánh giá")."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional, Protocol

from cpsedge.compiler.ir import Node


@dataclass
class KeyDecision:
    outcome: str                                   # release | redact | withhold
    via: str                                       # kleene | smt | bdd | cedar | conflict | veto | ...
    reason: Optional[str] = None                   # internal only (C5), never public
    unknown: Optional[list[str]] = None
    deciding_sets: Optional[list[list[str]]] = None
    smt_calls: int = 0
    prefilter: bool = False
    timeout: bool = False


class Evaluator(Protocol):
    name: str

    def decide(self, node: Node, sigma: Mapping[str, list], **request_info: Any) -> KeyDecision:
        """Outcome for one key. `request_info` carries pctx, version, grant, req for Cedar arms."""
        ...
