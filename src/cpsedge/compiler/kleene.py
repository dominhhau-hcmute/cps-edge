"""Strong Kleene evaluation (prefilter) and classical evaluation (spec 05 §M10 step 3).

An atom is T/F when every attribute it reads has a singleton set, otherwise U.
Connectives follow strong Kleene logic. Proposition 1: whenever this returns T/F,
exact evaluation (Z3) agrees.
"""
from __future__ import annotations

from typing import Any, Literal, Mapping, Union

from cpsedge.compiler.ir import CompileError, Node, PolicyIR, Sigma, atom_attr, eval_atom, values_of

TV = Literal["T", "F", "U"]
T: TV = "T"
F: TV = "F"
U: TV = "U"


def _as_node(x: Union[Node, PolicyIR], action: str = "read") -> Node:
    return x.formula(action) if isinstance(x, PolicyIR) else x


def kleene(x: Union[Node, PolicyIR], sigma: Sigma, action: str = "read") -> TV:
    return _k(_as_node(x, action), sigma)


def _k(node: Node, sigma: Sigma) -> TV:
    op = node["op"]
    if op == "const":
        return T if node["val"] else F
    if op == "and":
        vals = [_k(a, sigma) for a in node["args"]]
        if F in vals:
            return F
        return T if all(v == T for v in vals) else U
    if op == "or":
        vals = [_k(a, sigma) for a in node["args"]]
        if T in vals:
            return T
        return F if all(v == F for v in vals) else U
    if op == "not":
        v = _k(node["arg"], sigma)
        return {T: F, F: T, U: U}[v]
    vals = values_of(sigma, atom_attr(node))
    if vals is None or len(vals) != 1:
        return U
    return T if eval_atom(node, vals[0]) else F


def classical(x: Union[Node, PolicyIR], world: Mapping[str, Any], action: str = "read") -> bool:
    """Two-valued evaluation in one complete world (attr -> value)."""
    return _c(_as_node(x, action), world)


def _c(node: Node, world: Mapping[str, Any]) -> bool:
    op = node["op"]
    if op == "const":
        return bool(node["val"])
    if op == "and":
        return all(_c(a, world) for a in node["args"])
    if op == "or":
        return any(_c(a, world) for a in node["args"])
    if op == "not":
        return not _c(node["arg"], world)
    attr = atom_attr(node)
    if attr not in world:
        raise CompileError("UNKNOWN_ATTRIBUTE", f"world has no value for {attr!r}")
    return eval_atom(node, world[attr])


def outcome_of(tv: TV) -> str:
    """Kleene value -> release / redact / withhold (arms KLEENE, REQ)."""
    return {T: "release", F: "redact", U: "withhold"}[tv]
