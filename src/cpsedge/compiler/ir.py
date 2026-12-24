"""Intermediate representation of a policy (spec 05 §M10).

A node is a plain dict, so IR is JSON as-is:

    {"op": "and" | "or", "args": [node, ...]}
    {"op": "not", "arg": node}
    {"op": "cmp", "attr": a, "rel": "<"|"<="|">"|">="|"!="|"==", "val": int}   # int attributes
    {"op": "eq",  "attr": a, "val": str|bool|int}                               # enum / bool / int
    {"op": "bool", "attr": a}                                                   # bool attribute is true
    {"op": "in_role", "role": r}                                                # principal in Role::r
    {"op": "const", "val": true|false}

A rule is {"id", "effect": "permit"|"forbid", "target": node, "cond": node,
"action": str|None, "resource": {"type","id"}|None}. Policies combine by
Definition 3: default deny, forbid wins.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterator, Literal, Mapping, Optional

from cpsedge.timecore import compare

Node = dict[str, Any]
ROLE_ATTR = "role"  # `in_role(r)` is the atom `role == r` on the access-scope attribute


class CompileError(Exception):
    """Policy or schema outside the supported fragment. `code` is a fixed word."""

    CODES = ("UNSUPPORTED_SYNTAX", "TYPE_ERROR", "UNKNOWN_ATTRIBUTE", "K_LINKS_PROTECTED", "PARSE_ERROR")

    def __init__(self, code: str, detail: str):
        assert code in self.CODES, code
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------------
# Node constructors (flattening, light constant folding)
# --------------------------------------------------------------------------
TRUE: Node = {"op": "const", "val": True}
FALSE: Node = {"op": "const", "val": False}


def const(v: bool) -> Node:
    return dict(TRUE) if v else dict(FALSE)


def and_(*args: Node) -> Node:
    flat: list[Node] = []
    for a in args:
        if a["op"] == "const":
            if a["val"] is False:
                return const(False)
            continue
        flat.extend(a["args"] if a["op"] == "and" else [a])
    if not flat:
        return const(True)
    return flat[0] if len(flat) == 1 else {"op": "and", "args": flat}


def or_(*args: Node) -> Node:
    flat: list[Node] = []
    for a in args:
        if a["op"] == "const":
            if a["val"] is True:
                return const(True)
            continue
        flat.extend(a["args"] if a["op"] == "or" else [a])
    if not flat:
        return const(False)
    return flat[0] if len(flat) == 1 else {"op": "or", "args": flat}


def not_(a: Node) -> Node:
    if a["op"] == "const":
        return const(not a["val"])
    if a["op"] == "not":
        return a["arg"]
    return {"op": "not", "arg": a}


def atoms(node: Node) -> Iterator[Node]:
    """Every atomic node (cmp, eq, bool, in_role) in the tree."""
    op = node["op"]
    if op in ("and", "or"):
        for a in node["args"]:
            yield from atoms(a)
    elif op == "not":
        yield from atoms(node["arg"])
    elif op != "const":
        yield node


def atom_attr(atom: Node) -> str:
    return ROLE_ATTR if atom["op"] == "in_role" else atom["attr"]


def attributes(node: Node) -> set[str]:
    return {atom_attr(a) for a in atoms(node)}


def int_comparisons(node: Node, attr: str) -> list[tuple[str, int]]:
    """(rel, c) of every comparison on an integer attribute (input to M1 `cells`)."""
    out: list[tuple[str, int]] = []
    for a in atoms(node):
        if a.get("attr") != attr:
            continue
        if a["op"] == "cmp":
            out.append((a["rel"], a["val"]))
        elif a["op"] == "eq" and isinstance(a["val"], int) and not isinstance(a["val"], bool):
            out.append(("==", a["val"]))
    return out


# --------------------------------------------------------------------------
# Rules and policies
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Rule:
    id: str
    effect: Literal["permit", "forbid"]
    target: Node
    cond: Node
    action: Optional[str] = None          # None = any action
    resource: Optional[dict] = None       # None = any resource; else {"type", "id"}

    def applies(self, action: Optional[str], resource: Optional[dict]) -> bool:
        if self.action is not None and action is not None and self.action != action:
            return False
        if self.resource is not None and resource is not None and self.resource != resource:
            return False
        return True

    def guard(self) -> Node:
        return and_(self.target, self.cond)

    def to_json(self) -> dict:
        return {"id": self.id, "effect": self.effect, "target": self.target, "cond": self.cond,
                "action": self.action, "resource": self.resource}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "Rule":
        return cls(d["id"], d["effect"], d["target"], d["cond"], d.get("action"), d.get("resource"))


@dataclass(frozen=True)
class PolicyIR:
    rules: tuple[Rule, ...] = field(default_factory=tuple)

    def formula(self, action: Optional[str] = "read", resource: Optional[dict] = None) -> Node:
        """phi for one request: (OR permit guards) AND NOT (OR forbid guards). Definition 3."""
        live = [r for r in self.rules if r.applies(action, resource)]
        permits = or_(*[r.guard() for r in live if r.effect == "permit"])
        forbids = or_(*[r.guard() for r in live if r.effect == "forbid"])
        return and_(permits, not_(forbids))

    def forbid_guard(self, action: Optional[str] = "read", resource: Optional[dict] = None) -> Node:
        """OR of forbid guards: M12 uses this for mandatory rules (M_j)."""
        return or_(*[r.guard() for r in self.rules
                     if r.effect == "forbid" and r.applies(action, resource)])

    def to_json(self) -> dict:
        return {"rules": [r.to_json() for r in self.rules]}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> "PolicyIR":
        return cls(tuple(Rule.from_json(r) for r in d["rules"]))

    def canonical(self) -> str:
        return json.dumps(self.to_json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def sha256(self) -> str:
        return "sha256:" + hashlib.sha256(self.canonical().encode("utf-8")).hexdigest()

    def attributes(self) -> set[str]:
        out: set[str] = set()
        for r in self.rules:
            out |= attributes(r.target) | attributes(r.cond)
        return out


# --------------------------------------------------------------------------
# Evidence access shared by Kleene, Z3 and BDD
# --------------------------------------------------------------------------
Sigma = Mapping[str, Any]  # attr -> EvidenceItem | Sequence of values


def values_of(sigma: Sigma, attr: str) -> Optional[list]:
    """Possible values of `attr` in sigma, or None when sigma says nothing about it."""
    if attr not in sigma:
        return None
    v = sigma[attr]
    if hasattr(v, "set_"):          # contracts.EvidenceItem / Annotation
        return list(v.set_)
    if isinstance(v, (list, tuple, set, frozenset)):
        return list(v)
    return [v]                      # a bare known value


def eval_atom(atom: Node, value: Any) -> bool:
    """Classical truth of an atom given the value of its attribute."""
    op = atom["op"]
    if op == "in_role":
        return value == atom["role"]
    if op == "bool":
        return value is True
    if op == "eq":
        return _same(value, atom["val"])
    if op == "cmp":
        return isinstance(value, int) and not isinstance(value, bool) and compare(value, atom["rel"], atom["val"])
    raise CompileError("UNSUPPORTED_SYNTAX", f"unknown atom {op!r}")


def _same(a: Any, b: Any) -> bool:
    # True == 1 in Python; evidence keeps types apart.
    return type(a) is type(b) and a == b


def node_size(node: Node) -> int:
    if node["op"] in ("and", "or"):
        return 1 + sum(node_size(a) for a in node["args"])
    if node["op"] == "not":
        return 1 + node_size(node["arg"])
    return 1


__all__ = [
    "Node", "CompileError", "TRUE", "FALSE", "const", "and_", "or_", "not_", "atoms", "atom_attr",
    "attributes", "int_comparisons", "Rule", "PolicyIR", "Sigma", "values_of", "eval_atom",
    "node_size", "ROLE_ATTR",
]
