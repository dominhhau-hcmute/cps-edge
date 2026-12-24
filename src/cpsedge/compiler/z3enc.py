"""Z3 encoding: K, Obs(sigma), phi in one or two copies; exact outcome; deciding sets.

Spec 05 §M10 step 4 and 06 §M13 step 3:
  K AND Obs AND NOT phi  UNSAT -> release
  K AND Obs AND phi      UNSAT -> redact
  both UNSAT                   -> W_K(sigma) empty -> inconsistent (the PDP redacts)
  otherwise                    -> withhold, with deciding sets from the two-world formula
  solver unknown / timeout     -> timeout (the PDP redacts)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
from typing import Optional, Sequence, Union

import z3

from cpsedge.compiler.ir import CompileError, Node, PolicyIR, Sigma, atom_attr, attributes, values_of
from cpsedge.compiler.schema_check import KSpec


def _and(parts: list) -> z3.BoolRef:
    if not parts:
        return z3.BoolVal(True)
    return parts[0] if len(parts) == 1 else z3.And(*parts)


def _or(parts: list) -> z3.BoolRef:
    if not parts:
        return z3.BoolVal(False)
    return parts[0] if len(parts) == 1 else z3.Or(*parts)


class Z3Encoder:
    """Variables per (attribute, copy). Enum values are encoded as their index."""

    def __init__(self, schema, k: Optional[KSpec] = None):
        self.schema = schema
        self.k = k or KSpec()
        self._vars: dict[tuple[str, int], z3.ExprRef] = {}

    # -- variables and values ------------------------------------------------
    def spec(self, attr: str):
        if attr not in self.schema.attributes:
            raise CompileError("UNKNOWN_ATTRIBUTE", f"attribute {attr!r} is not in the schema")
        return self.schema.attributes[attr]

    def var(self, attr: str, copy: int = 1) -> z3.ExprRef:
        key = (attr, copy)
        if key not in self._vars:
            t = self.spec(attr).type
            name = f"{attr}#{copy}"
            self._vars[key] = z3.Bool(name) if t == "bool" else z3.Int(name)
        return self._vars[key]

    def _enc(self, attr: str, value) -> z3.ExprRef:
        s = self.spec(attr)
        if s.type == "bool":
            if not isinstance(value, bool):
                raise CompileError("TYPE_ERROR", f"{attr!r} expects bool, got {value!r}")
            return z3.BoolVal(value)
        if s.type == "int":
            if not isinstance(value, int) or isinstance(value, bool):
                raise CompileError("TYPE_ERROR", f"{attr!r} expects int, got {value!r}")
            return z3.IntVal(value)
        if value not in s.domain:
            raise CompileError("TYPE_ERROR", f"{value!r} is outside the domain of {attr!r}")
        return z3.IntVal(s.domain.index(value))

    def _is(self, attr: str, value, copy: int) -> z3.BoolRef:
        return self.var(attr, copy) == self._enc(attr, value)

    # -- K, Obs, phi ------------------------------------------------------------
    def domain(self, attrs: Sequence[str], copy: int = 1) -> list[z3.BoolRef]:
        out = []
        for a in attrs:
            s = self.spec(a)
            v = self.var(a, copy)
            if s.type == "int":
                out += [v >= s.domain[0], v <= s.domain[1]]
            elif s.type == "enum":
                out += [v >= 0, v < len(s.domain)]
        return out

    def K(self, attrs: Sequence[str], copy: int = 1) -> z3.BoolRef:
        extra = [self.phi(n, copy) for n in self.k.extra]
        extra_attrs = {a for n in self.k.extra for a in attributes(n)}
        return _and(self.domain(sorted(set(attrs) | extra_attrs), copy) + extra)

    def obs(self, sigma: Sigma, attrs: Sequence[str], copy: int = 1) -> z3.BoolRef:
        parts = []
        for a in attrs:
            vals = values_of(sigma, a)
            if vals is None:
                continue  # nothing observed: full domain
            if not vals:
                parts.append(z3.BoolVal(False))
                continue
            parts.append(_or([self._is(a, v, copy) for v in vals]))
        return _and(parts)

    def phi(self, node: Node, copy: int = 1) -> z3.BoolRef:
        op = node["op"]
        if op == "const":
            return z3.BoolVal(bool(node["val"]))
        if op == "and":
            return _and([self.phi(a, copy) for a in node["args"]])
        if op == "or":
            return _or([self.phi(a, copy) for a in node["args"]])
        if op == "not":
            return z3.Not(self.phi(node["arg"], copy))
        attr = atom_attr(node)
        v = self.var(attr, copy)
        if op == "in_role":
            return v == self._enc(attr, node["role"])
        if op == "bool":
            if self.spec(attr).type != "bool":
                raise CompileError("TYPE_ERROR", f"{attr!r} used as a boolean")
            return v
        if op == "eq":
            return v == self._enc(attr, node["val"])
        if op == "cmp":
            c = z3.IntVal(node["val"])
            return {"<": v < c, "<=": v <= c, ">": v > c, ">=": v >= c, "==": v == c, "!=": v != c}[node["rel"]]
        raise CompileError("UNSUPPORTED_SYNTAX", f"atom {op!r}")


# --------------------------------------------------------------------------
# Exact outcome
# --------------------------------------------------------------------------
@dataclass
class ExactResult:
    outcome: str                                   # release | redact | withhold | inconsistent | timeout
    smt_calls: int = 0
    unknown: list[str] = field(default_factory=list)
    deciding_sets: Optional[list[list[str]]] = None
    deciding_calls: int = 0


def _check(constraints: list, timeout_ms: Optional[int]) -> z3.CheckSatResult:
    s = z3.Solver()
    if timeout_ms:
        s.set("timeout", int(timeout_ms))
    s.add(*constraints)
    return s.check()


def unknown_attrs(node: Node, sigma: Sigma) -> list[str]:
    """Attributes read by phi whose evidence is not a singleton (Unk)."""
    out = []
    for a in sorted(attributes(node)):
        vals = values_of(sigma, a)
        if vals is None or len(vals) != 1:
            out.append(a)
    return out


def exact_outcome(
    x: Union[Node, PolicyIR],
    sigma: Sigma,
    enc: Z3Encoder,
    timeout_ms: Optional[int] = 2000,
    with_deciding_sets: bool = True,
    max_deciding_size: Optional[int] = None,
    action: str = "read",
) -> ExactResult:
    node = x.formula(action) if isinstance(x, PolicyIR) else x
    attrs = sorted(attributes(node) | {a for n in enc.k.extra for a in attributes(n)})
    base = [enc.K(attrs), enc.obs(sigma, attrs)]
    phi = enc.phi(node)

    r_not = _check(base + [z3.Not(phi)], timeout_ms)
    r_phi = _check(base + [phi], timeout_ms)
    res = ExactResult(outcome="", smt_calls=2, unknown=unknown_attrs(node, sigma))
    if z3.unknown in (r_not, r_phi):
        res.outcome = "timeout"
    elif r_not == z3.unsat and r_phi == z3.unsat:
        res.outcome = "inconsistent"
    elif r_not == z3.unsat:
        res.outcome = "release"
    elif r_phi == z3.unsat:
        res.outcome = "redact"
    else:
        res.outcome = "withhold"
        if with_deciding_sets:
            res.deciding_sets, res.deciding_calls = deciding_sets(
                node, sigma, enc, res.unknown, timeout_ms, max_deciding_size)
    return res


def deciding_sets(
    node: Node,
    sigma: Sigma,
    enc: Z3Encoder,
    unk: Sequence[str],
    timeout_ms: Optional[int] = 2000,
    max_size: Optional[int] = None,
) -> tuple[list[list[str]], int]:
    """Minimal D subset of Unk such that fixing D fixes the outcome (two-world formula).

    D is deciding iff there are no two worlds in W_K(sigma) that agree on D and
    disagree on phi:  K1 AND Obs1 AND K2 AND Obs2 AND (x1 = x2 for x in D) AND phi1 AND NOT phi2  UNSAT.
    Subsets are tried by increasing size; supersets of a found set are skipped.
    """
    attrs = sorted(attributes(node) | {a for n in enc.k.extra for a in attributes(n)})
    base = [enc.K(attrs, 1), enc.obs(sigma, attrs, 1), enc.K(attrs, 2), enc.obs(sigma, attrs, 2),
            enc.phi(node, 1), z3.Not(enc.phi(node, 2))]
    found: list[list[str]] = []
    calls = 0
    limit = len(unk) if max_size is None else min(max_size, len(unk))
    for size in range(1, limit + 1):
        for D in combinations(unk, size):
            if any(set(f) <= set(D) for f in found):
                continue
            eqs = [enc.var(a, 1) == enc.var(a, 2) for a in D]
            calls += 1
            if _check(base + eqs, timeout_ms) == z3.unsat:
                found.append(list(D))
    return found, calls
