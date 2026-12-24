"""Change classification (spec 05 §M12 step 2, Proposition 2).

    K AND new AND NOT old  SAT   -> expansion; the model is the witness situation
    K AND new AND NOT old  UNSAT -> narrowing (an identical policy is a narrowing too)

One SMT query. The witness lists every attribute read by either policy (and by K),
with schema values: enum names, bools, ints.
"""
from __future__ import annotations

from typing import Any, Optional

from cpsedge.compiler import KSpec, PolicyIR
from cpsedge.compiler.ir import attributes
from cpsedge.policy_store.types import ChangeResult


def classify_change(old: Optional[PolicyIR], new: PolicyIR, schema, k: Optional[KSpec] = None,
                    action: str = "read", timeout_ms: Optional[int] = 10_000) -> ChangeResult:
    if old is None:
        return ChangeResult("initial")
    import z3

    from cpsedge.compiler.z3enc import Z3Encoder

    enc = Z3Encoder(schema, k)
    f_new, f_old = new.formula(action), old.formula(action)
    attrs = sorted(attributes(f_new) | attributes(f_old) | {a for n in enc.k.extra for a in attributes(n)})
    s = z3.Solver()
    if timeout_ms:
        s.set("timeout", int(timeout_ms))
    s.add(enc.K(attrs), enc.phi(f_new), z3.Not(enc.phi(f_old)))
    r = s.check()
    if r == z3.unsat:
        return ChangeResult("narrowing")
    if r == z3.unknown:
        # Cannot prove narrowing: treat as an expansion (the owner is asked; default No = old binding kept).
        return ChangeResult("expansion", witness={"_solver": "unknown"})
    return ChangeResult("expansion", witness=_decode(s.model(), enc, attrs, schema))


def _decode(model, enc, attrs: list[str], schema) -> dict[str, Any]:
    import z3

    out: dict[str, Any] = {}
    for a in attrs:
        spec = schema.attributes[a]
        v = model.eval(enc.var(a), model_completion=True)
        if spec.type == "bool":
            out[a] = z3.is_true(v)
        elif spec.type == "int":
            out[a] = v.as_long()
        else:
            out[a] = spec.domain[v.as_long()]
    return out


__all__ = ["classify_change"]
