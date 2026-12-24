"""Keys, evidence transforms and the effective formula (spec 06 §M13 step 2)."""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from cpsedge.compiler import TRUE, PolicyIR, and_, int_comparisons, not_, or_
from cpsedge.compiler.ir import Node
from cpsedge.pdp.types import PolicyContext, RecordEvidence


def canon(values: Iterable[Any]) -> tuple:
    """Order-free, type-aware representation of a value set (True != 1)."""
    return tuple(sorted(((type(v).__name__, v) for v in values), key=lambda x: (x[0], repr(x[1]))))


def label_value(spec, label: str) -> Any:
    """Class label from a score dict ("true"/"false"/enum value) -> domain value."""
    if spec.type == "bool":
        return {"true": True, "false": False}[label.lower()]
    if spec.type == "int":
        return int(label)
    return label


def argmax_sigma(rec_sigma: Mapping[str, list], p_hat: Mapping[str, Mapping[str, float]], schema) -> dict[str, list]:
    """Arg-max arms: every estimated attribute with scores becomes the singleton of its top class.

    Ties go to the label that sorts first, so the choice is deterministic.
    """
    out = dict(rec_sigma)
    for attr, scores in p_hat.items():
        spec = schema.attributes.get(attr)
        if spec is None or not spec.estimated or not scores:
            continue
        best = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        out[attr] = [label_value(spec, best)]
    return out


def record_scope(schema) -> list[str]:
    return sorted(a for a, s in schema.attributes.items() if s.scope == "record")


def effective_node(pctx: PolicyContext, version: Optional[str], grant: Optional[str]) -> Node:
    """phi_eff = ((phi_v(ta) AND phi_vd(r)) OR g) AND NOT M, with M the disjunction of mandatory rules."""
    acc = pctx.access.ir.formula()
    rec = pctx.record(version)
    base = acc if rec.version == pctx.access.version else and_(acc, rec.ir.formula())
    if grant:
        base = TRUE
    m = or_(*[mv.ir.forbid_guard() for mv in pctx.mandatory])
    return and_(base, not_(m))


def all_policy_irs(pctx: PolicyContext) -> list[PolicyIR]:
    return [pctx.access.ir, *(v.ir for v in pctx.record_versions.values()), *(m.ir for m in pctx.mandatory)]


def minute_breakpoint_comparisons(pctx: PolicyContext, k_extra=(), attr: str = "minute") -> list[tuple[str, int]]:
    """Comparisons on `minute` in every policy that can be in phi_eff, and in K (06 §M13 step 2)."""
    out: list[tuple[str, int]] = []
    for ir in all_policy_irs(pctx):
        for r in ir.rules:
            out += int_comparisons(r.target, attr) + int_comparisons(r.cond, attr)
    for node in k_extra:
        out += int_comparisons(node, attr)
    return out


def key_of(rec: RecordEvidence, sigma: Mapping[str, list], cell: int, attrs: list[str]) -> tuple:
    """(cell(minute), sets of the other record-scope attributes, conflicted, v_d(r), grant)."""
    sets = tuple((a, canon(sigma[a])) for a in attrs if a != "minute" and a in sigma)
    return (cell, sets, rec.conflicted, rec.policy_version, rec.grant_id)
