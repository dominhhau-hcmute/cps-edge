"""Type checking against schema/attributes.yaml, the constraint set K, int cells.

K = domain constraints generated from `domain` + optional extra constraints.
Theorem 4 needs estimated attributes to appear in K only through their domain:
an extra constraint that mentions one is flagged K_LINKS_PROTECTED and rejected
when reject_k_links=True (default). Only the counterexample harness sets False.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from cpsedge.compiler.ir import CompileError, Node, PolicyIR, atom_attr, atoms, attributes


def typecheck_node(node: Node, schema) -> None:
    for a in atoms(node):
        attr = atom_attr(a)
        if attr not in schema.attributes:
            raise CompileError("UNKNOWN_ATTRIBUTE", f"attribute {attr!r} is not in the schema")
        spec = schema.attributes[attr]
        op = a["op"]
        if op == "in_role":
            if spec.type != "enum" or a["role"] not in spec.domain:
                raise CompileError("TYPE_ERROR", f"role {a['role']!r} is not in the role domain")
        elif op == "bool":
            if spec.type != "bool":
                raise CompileError("TYPE_ERROR", f"{attr!r} is {spec.type}, used as a boolean")
        elif op == "cmp":
            if spec.type != "int":
                raise CompileError("TYPE_ERROR", f"{attr!r} is {spec.type}, compared with {a['rel']}")
        elif op == "eq":
            if not spec.contains(a["val"]):
                raise CompileError("TYPE_ERROR", f"{attr!r} == {a['val']!r}: value outside the domain")


def typecheck(ir: PolicyIR, schema) -> None:
    for r in ir.rules:
        typecheck_node(r.target, schema)
        typecheck_node(r.cond, schema)


@dataclass(frozen=True)
class KSpec:
    """K beyond the domains: extra constraints (IR nodes) and the flags they raised."""

    extra: tuple[Node, ...] = ()
    flags: frozenset[str] = field(default_factory=frozenset)

    @property
    def links_protected(self) -> bool:
        return "K_LINKS_PROTECTED" in self.flags


def build_K(schema, extra: Iterable[Node] = (), reject_k_links: bool = True) -> KSpec:
    extra = tuple(extra)
    for node in extra:
        typecheck_node(node, schema)
    estimated = set(schema.estimated_attributes())
    linked = sorted({a for node in extra for a in attributes(node)} & estimated)
    flags = frozenset({"K_LINKS_PROTECTED"}) if linked else frozenset()
    if linked and reject_k_links:
        raise CompileError(
            "K_LINKS_PROTECTED",
            f"K constrains estimated attribute(s) {linked} beyond their domain; "
            "Theorem 4, Corollaries 1-2 and Proposition 4 would not apply",
        )
    return KSpec(extra, flags)


def int_cells(comparisons: Iterable[tuple[str, int]], lo: int, hi: int) -> list[int]:
    """Lower bounds of the cells of an int attribute with domain [lo, hi].

    Within a cell every listed comparison is constant (Lemma 1, any int domain).
    For minute ([0, 1439]) this equals timecore.cells(...)[:-1].
    """
    pts = {lo}
    for rel, c in comparisons:
        for p in ((c + 1,) if rel in ("<=", ">") else (c,) if rel in ("<", ">=") else (c, c + 1)):
            if lo < p <= hi:
                pts.add(p)
    return sorted(pts)
