"""BDD evaluator for the BDD arm (spec 05 §M10 step 5). Needs the `dd` package.

Each attribute gets a finite value set: enum/bool domains as they are, int
attributes reduced to the cells of their comparisons (Lemma 1). Each
(attribute, value) is one BDD variable with an exactly-one constraint per
attribute. Deciding: C = dom AND Obs; C AND NOT phi empty -> release;
C AND phi empty -> redact; C empty -> inconsistent; else withhold.
"""
from __future__ import annotations

from bisect import bisect_right
from typing import Union

from cpsedge.compiler.ir import CompileError, Node, PolicyIR, Sigma, atom_attr, attributes, eval_atom, int_comparisons, values_of
from cpsedge.compiler.schema_check import KSpec, int_cells


class BddEvaluator:
    def __init__(self, x: Union[Node, PolicyIR], schema, k: KSpec | None = None, action: str = "read"):
        from dd.autoref import BDD  # lazy: only the BDD arm needs dd

        self.node = x.formula(action) if isinstance(x, PolicyIR) else x
        self.schema = schema
        self.k = k or KSpec()
        self.attrs = sorted(attributes(self.node) | {a for n in self.k.extra for a in attributes(n)})
        self.values: dict[str, list] = {}
        for a in self.attrs:
            spec = schema.attributes[a]
            if spec.type == "int":
                comps = int_comparisons(self.node, a) + [c for n in self.k.extra for c in int_comparisons(n, a)]
                self.values[a] = int_cells(comps, spec.domain[0], spec.domain[1])
            else:
                self.values[a] = spec.finite_values()
        self.bdd = BDD()
        self._name = {(a, i): f"{a}__{i}" for a in self.attrs for i in range(len(self.values[a]))}
        self.bdd.declare(*self._name.values())
        self.dom = self.bdd.true
        for a in self.attrs:
            vs = [self.bdd.var(self._name[(a, i)]) for i in range(len(self.values[a]))]
            one = self.bdd.false
            for v in vs:
                one = one | v
            for i in range(len(vs)):
                for j in range(i + 1, len(vs)):
                    one = one & ~(vs[i] & vs[j])
            self.dom = self.dom & one
        for n in self.k.extra:
            self.dom = self.dom & self._build(n)
        self.phi = self._build(self.node)

    def _index(self, attr: str, value) -> int:
        vals = self.values[attr]
        spec = self.schema.attributes[attr]
        if spec.type == "int":
            if not (spec.domain[0] <= value <= spec.domain[1]):
                raise CompileError("TYPE_ERROR", f"{value!r} outside the domain of {attr!r}")
            return bisect_right(vals, value) - 1
        for i, v in enumerate(vals):
            if type(v) is type(value) and v == value:
                return i
        raise CompileError("TYPE_ERROR", f"{value!r} outside the domain of {attr!r}")

    def _build(self, node: Node):
        op = node["op"]
        b = self.bdd
        if op == "const":
            return b.true if node["val"] else b.false
        if op in ("and", "or"):
            acc = b.true if op == "and" else b.false
            for a in node["args"]:
                acc = (acc & self._build(a)) if op == "and" else (acc | self._build(a))
            return acc
        if op == "not":
            return ~self._build(node["arg"])
        attr = atom_attr(node)
        acc = b.false
        for i, v in enumerate(self.values[attr]):
            if eval_atom(node, v):  # constant within the cell, so the representative decides
                acc = acc | b.var(self._name[(attr, i)])
        return acc

    def outcome(self, sigma: Sigma) -> str:
        b = self.bdd
        obs = b.true
        for a in self.attrs:
            vals = values_of(sigma, a)
            if vals is None:
                continue
            idx = {self._index(a, v) for v in vals}
            part = b.false
            for i in idx:
                part = part | b.var(self._name[(a, i)])
            obs = obs & part
        c = self.dom & obs
        if c == b.false:
            return "inconsistent"
        if (c & ~self.phi) == b.false:
            return "release"
        if (c & self.phi) == b.false:
            return "redact"
        return "withhold"
