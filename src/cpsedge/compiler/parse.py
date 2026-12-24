"""Cedar -> IR (spec 05 §M10 step 1-2).

Input is the JSON that `cedarpy.policies_to_json_str` returns (shape recorded in
notes/phi1_policy.json from the B0 spike). Supported fragment:

- scope: `principal in Role::"r"` (or unconstrained), `action == Action::"a"`,
  `resource == T::"id"` (or unconstrained);
- expressions: `context.<attr>`, `principal.<attr>`, literals (bool, int, string),
  `== != < <= > >=`, `&& || !`, `if-then-else`, `when` / `unless`.

Everything else -- in particular `has` -- raises CompileError("UNSUPPORTED_SYNTAX").
"""
from __future__ import annotations

import json
from typing import Any, Mapping, Optional, Union

from cpsedge.compiler.ir import CompileError, Node, PolicyIR, Rule, and_, const, int_comparisons, not_, or_

_REL_FLIP = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "==": "==", "!=": "!="}
_CMP_OPS = ("==", "!=", "<", "<=", ">", ">=")
_ATTR_VARS = ("context", "principal")


def _unsupported(what: str) -> CompileError:
    return CompileError("UNSUPPORTED_SYNTAX", what)


# --------------------------------------------------------------------------
# Scope
# --------------------------------------------------------------------------
def _principal(p: Mapping[str, Any]) -> Node:
    op = p.get("op")
    if op == "All":
        return const(True)
    if op == "in" and "entity" in p:
        ent = p["entity"]
        if ent.get("type") != "Role":
            raise _unsupported(f"principal in {ent.get('type')} (only Role)")
        return {"op": "in_role", "role": ent["id"]}
    raise _unsupported(f"principal scope {p!r}")


def _action(a: Mapping[str, Any]) -> Optional[str]:
    op = a.get("op")
    if op == "All":
        return None
    if op == "==" and "entity" in a and a["entity"].get("type") == "Action":
        return a["entity"]["id"]
    raise _unsupported(f"action scope {a!r}")


def _resource(r: Mapping[str, Any]) -> Optional[dict]:
    op = r.get("op")
    if op == "All":
        return None
    if op == "==" and "entity" in r:
        return {"type": r["entity"]["type"], "id": r["entity"]["id"]}
    raise _unsupported(f"resource scope {r!r}")


# --------------------------------------------------------------------------
# Expressions
# --------------------------------------------------------------------------
def _attr_ref(e: Any) -> Optional[str]:
    """`context.x` / `principal.x` -> "x"; anything else -> None."""
    if isinstance(e, Mapping) and set(e) == {"."}:
        inner = e["."]
        left = inner.get("left")
        if isinstance(left, Mapping) and left.get("Var") in _ATTR_VARS and isinstance(inner.get("attr"), str):
            return inner["attr"]
        raise _unsupported(f"attribute access on {left!r}")
    return None


def _literal(e: Any) -> tuple[bool, Any]:
    """(True, value) if e is a supported literal (bool, int, str)."""
    if isinstance(e, Mapping) and set(e) == {"Value"}:
        v = e["Value"]
        if isinstance(v, (bool, int, str)):
            return True, v
        raise _unsupported(f"literal {v!r} (entities, sets and records are not supported)")
    if isinstance(e, Mapping) and set(e) == {"neg"}:
        ok, v = _literal(e["neg"].get("arg"))
        if ok and isinstance(v, int) and not isinstance(v, bool):
            return True, -v
        raise _unsupported("negation of a non-integer")
    return False, None


def _comparison(rel: str, left: Any, right: Any) -> Node:
    la, ra = _attr_ref(left), _attr_ref(right)
    lok, lv = _literal(left)
    rok, rv = _literal(right)
    if la is not None and rok:
        attr, val = la, rv
    elif ra is not None and lok:
        attr, val, rel = ra, lv, _REL_FLIP[rel]
    elif lok and rok:
        return const(_lit_compare(rel, lv, rv))
    else:
        raise _unsupported(f"comparison {rel!r} must be between one attribute and one literal")

    if rel in ("==", "!="):
        is_int = isinstance(val, int) and not isinstance(val, bool)
        if rel == "!=" and is_int:
            return {"op": "cmp", "attr": attr, "rel": "!=", "val": val}
        node = {"op": "eq", "attr": attr, "val": val}
        return node if rel == "==" else not_(node)
    if not isinstance(val, int) or isinstance(val, bool):
        raise CompileError("TYPE_ERROR", f"{attr} {rel} {val!r}: ordering needs an integer")
    return {"op": "cmp", "attr": attr, "rel": rel, "val": val}


def _lit_compare(rel: str, a: Any, b: Any) -> bool:
    if rel == "==":
        return type(a) is type(b) and a == b
    if rel == "!=":
        return not (type(a) is type(b) and a == b)
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
        raise CompileError("TYPE_ERROR", f"ordering between non-integers {a!r}, {b!r}")
    return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[rel]


def expr(e: Any) -> Node:
    """Cedar JSON expression -> IR node."""
    if not isinstance(e, Mapping) or len(e) != 1:
        raise _unsupported(f"expression {e!r}")
    (key, body), = e.items()

    if key == "Value":
        if isinstance(body, bool):
            return const(body)
        raise CompileError("TYPE_ERROR", f"non-boolean literal {body!r} used as a condition")
    if key == ".":
        return {"op": "bool", "attr": _attr_ref(e)}
    if key == "&&":
        return and_(expr(body["left"]), expr(body["right"]))
    if key == "||":
        return or_(expr(body["left"]), expr(body["right"]))
    if key == "!":
        return not_(expr(body["arg"]))
    if key in _CMP_OPS:
        return _comparison(key, body["left"], body["right"])
    if key == "if-then-else":
        c = expr(body["if"])
        return or_(and_(c, expr(body["then"])), and_(not_(c), expr(body["else"])))
    if key == "has":
        raise _unsupported(
            "`has` is not supported: the model treats a missing attribute as an unknown value, "
            "Cedar treats it as absent (spec 05 §M10)"
        )
    raise _unsupported(f"operator {key!r}")


# --------------------------------------------------------------------------
# Policies
# --------------------------------------------------------------------------
def _conditions(conds: list) -> Node:
    parts: list[Node] = []
    for c in conds:
        kind = c.get("kind")
        body = expr(c["body"])
        if kind == "when":
            parts.append(body)
        elif kind == "unless":
            parts.append(not_(body))
        else:
            raise _unsupported(f"condition kind {kind!r}")
    return and_(*parts)


def compile_json(policy_json: Union[str, Mapping[str, Any]], schema=None) -> PolicyIR:
    """Cedar policy-set JSON -> PolicyIR. Type-checks against `schema` when given."""
    d = json.loads(policy_json) if isinstance(policy_json, str) else policy_json
    if d.get("templates") or d.get("templateLinks"):
        raise _unsupported("templates")
    rules = []
    for pid, p in d.get("staticPolicies", {}).items():
        effect = p.get("effect")
        if effect not in ("permit", "forbid"):
            raise _unsupported(f"effect {effect!r}")
        rules.append(Rule(
            id=pid,
            effect=effect,
            target=_principal(p["principal"]),
            cond=_conditions(p.get("conditions", [])),
            action=_action(p["action"]),
            resource=_resource(p["resource"]),
        ))
    ir = PolicyIR(tuple(rules))
    if schema is not None:
        from cpsedge.compiler.schema_check import typecheck
        typecheck(ir, schema)
    return ir


def compile_cedar(text: str, schema=None) -> PolicyIR:
    """Cedar source text -> PolicyIR (needs cedarpy)."""
    import cedarpy

    try:
        js = cedarpy.policies_to_json_str(text)
    except Exception as e:  # noqa: BLE001 - cedarpy raises plain exceptions on parse errors
        raise CompileError("PARSE_ERROR", str(e)) from e
    return compile_json(js, schema)


def minute_comparisons(ir: PolicyIR, k_extra=(), attr: str = "minute") -> list[tuple[str, int]]:
    """Comparisons on `minute` in phi and in K (input to M1 cells). Spec 03 §M1."""
    out: list[tuple[str, int]] = []
    for r in ir.rules:
        out += int_comparisons(r.target, attr) + int_comparisons(r.cond, attr)
    for node in k_extra:
        out += int_comparisons(node, attr)
    return out
