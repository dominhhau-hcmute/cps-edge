"""Tests for M10 compiler (spec 05 §M10, 09 §9.1-9.2 row M10).

- parsing phi1 from the cedarpy JSON recorded in the B0 spike;
- running-example evidence: Kleene / exact / deciding sets for q_A, q_B, q_C, q_D;
- Proposition 1 (Kleene T/F => Z3 agrees), BDD = Z3 on random partial evidence;
- differential test classical = Z3 = cedarpy, plus bounded exhaustive check;
- negative tests: `has`, unsupported syntax, type errors, K_LINKS_PROTECTED.

The number of differential examples is CPSEDGE_DIFFTEST_N (default 2000;
the paper's impl.difftest.n is 10000: set it for the full run).
"""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cpsedge.compiler import (
    CompileError,
    PolicyIR,
    build_K,
    classical,
    compile_json,
    expr,
    int_cells,
    kleene,
    minute_comparisons,
)
from cpsedge.contracts import AttributeSchema
from cpsedge.timecore import cells

DATA = Path(__file__).parent / "data"
PHI1_JSON = (DATA / "phi1_policy.json").read_text(encoding="utf-8")
PHI1_CEDAR = (DATA / "phi1.cedar").read_text(encoding="utf-8")
DIFF_N = int(os.environ.get("CPSEDGE_DIFFTEST_N", "2000"))

SCHEMA = AttributeSchema.model_validate({
    "attributes": {
        "role": {"scope": "access", "type": "enum", "domain": ["supervisor", "customer", "hr"]},
        "dayType": {"scope": "record", "type": "enum", "domain": ["work", "off"]},
        "minute": {"scope": "record", "type": "int", "domain": [0, 1439]},
        "onCall": {"scope": "record", "type": "bool"},
        "atHome": {"scope": "record", "type": "bool", "estimated": True},
        "accessMinute": {"scope": "access", "type": "int", "domain": [0, 1439]},
    },
    "protected_values": [{"attr": "atHome", "value": True}],
})

PHI1 = compile_json(PHI1_JSON, SCHEMA)


def v(x):
    """Cedar JSON literal."""
    return {"Value": x}


def ctx(attr):
    return {".": {"left": {"Var": "context"}, "attr": attr}}


def policy_json(effect, cond, principal=None):
    return {"templates": {}, "templateLinks": [], "staticPolicies": {"p0": {
        "effect": effect,
        "principal": principal or {"op": "All"},
        "action": {"op": "==", "entity": {"type": "Action", "id": "read"}},
        "resource": {"op": "All"},
        "conditions": [{"kind": "when", "body": cond}] if cond is not None else [],
    }}}


def sigma(role="supervisor", dayType="work", minute=650, onCall=False, atHome=False):
    """Evidence; pass a list for a non-singleton set."""
    def s(x):
        return x if isinstance(x, list) else [x]
    return {"role": s(role), "dayType": s(dayType), "minute": s(minute), "onCall": s(onCall), "atHome": s(atHome)}


# --------------------------------------------------------------------------
# Parsing phi1
# --------------------------------------------------------------------------
def test_phi1_permit_ir_matches_spec_example():
    """05 §M10 'Ví dụ' (IR of the permit of phi1)."""
    permit = PHI1.rules[0].to_json()
    assert permit["effect"] == "permit"
    assert permit["target"] == {"op": "in_role", "role": "supervisor"}
    assert permit["cond"] == {"op": "or", "args": [
        {"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "work"},
                               {"op": "cmp", "attr": "minute", "rel": ">=", "val": 480},
                               {"op": "cmp", "attr": "minute", "rel": "<=", "val": 1020}]},
        {"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "off"},
                               {"op": "bool", "attr": "onCall"}]}]}
    assert permit["action"] == "read"


def test_phi1_forbid_ir():
    forbid = PHI1.rules[1].to_json()
    assert forbid["effect"] == "forbid"
    assert forbid["target"] == {"op": "const", "val": True}
    assert forbid["cond"] == {"op": "bool", "attr": "atHome"}


def test_phi1_minute_cells():
    assert cells(minute_comparisons(PHI1)) == [0, 480, 1021, 1440]
    assert int_cells(minute_comparisons(PHI1), 0, 1439) == [0, 480, 1021]


def test_ir_json_roundtrip_and_hash_stable():
    again = PolicyIR.from_json(json.loads(json.dumps(PHI1.to_json())))
    assert again == PHI1
    assert again.sha256() == PHI1.sha256()
    assert PHI1.sha256().startswith("sha256:")


def test_action_filter():
    assert classical(PHI1, {"role": "supervisor", "dayType": "work", "minute": 600,
                            "onCall": False, "atHome": False}, action="read") is True
    # no rule applies to another action -> default deny
    assert classical(PHI1.formula(action="delete"), {}) is False


# --------------------------------------------------------------------------
# Expressions
# --------------------------------------------------------------------------
def test_literal_on_left_is_flipped():
    node = expr({"<=": {"left": v(480), "right": ctx("minute")}})
    assert node == {"op": "cmp", "attr": "minute", "rel": ">=", "val": 480}


def test_not_equal_forms():
    assert expr({"!=": {"left": ctx("dayType"), "right": v("work")}}) == \
        {"op": "not", "arg": {"op": "eq", "attr": "dayType", "val": "work"}}
    assert expr({"!=": {"left": ctx("minute"), "right": v(720)}}) == \
        {"op": "cmp", "attr": "minute", "rel": "!=", "val": 720}


def test_unless_and_if_then_else():
    d = policy_json("permit", None)
    d["staticPolicies"]["p0"]["conditions"] = [{"kind": "unless", "body": ctx("atHome")}]
    ir = compile_json(d, SCHEMA)
    assert ir.rules[0].cond == {"op": "not", "arg": {"op": "bool", "attr": "atHome"}}

    ite = {"if-then-else": {"if": ctx("onCall"), "then": ctx("atHome"), "else": v(False)}}
    node = expr(ite)
    for oc, ah in itertools.product([True, False], repeat=2):
        assert classical(node, {"onCall": oc, "atHome": ah}) == (ah if oc else False)


def test_negative_literal():
    node = expr({">": {"left": ctx("minute"), "right": {"neg": {"arg": v(5)}}}})
    assert node["val"] == -5


# --------------------------------------------------------------------------
# Rejections
# --------------------------------------------------------------------------
HAS_POLICY = {"templates": {}, "templateLinks": [], "staticPolicies": {
    "policy0": {"effect": "permit", "principal": {"op": "All"}, "action": {"op": "All"},
                "resource": {"op": "All"}, "conditions": []},
    "policy1": {"effect": "forbid", "principal": {"op": "All"}, "action": {"op": "All"},
                "resource": {"op": "All"}, "conditions": [{"kind": "when", "body": {
                    "!": {"arg": {"has": {"left": {"Var": "context"}, "attr": "atHome"}}}}}]}}}


def test_has_rejected():
    """05 §M10: `permit(...); forbid(...) when { !(context has atHome) };` -> UNSUPPORTED_SYNTAX."""
    with pytest.raises(CompileError) as e:
        compile_json(HAS_POLICY)
    assert e.value.code == "UNSUPPORTED_SYNTAX"


def test_has_rejected_from_cedar_text():
    cedarpy = pytest.importorskip("cedarpy")
    from cpsedge.compiler import compile_cedar
    text = 'permit (principal, action, resource);\nforbid (principal, action, resource) when { !(context has atHome) };'
    assert cedarpy  # noqa
    with pytest.raises(CompileError) as e:
        compile_cedar(text)
    assert e.value.code == "UNSUPPORTED_SYNTAX"


@pytest.mark.parametrize("body", [
    {"like": {"left": ctx("dayType"), "pattern": "w*"}},
    {"in": {"left": {"Var": "principal"}, "right": v({"__entity": {"type": "Role", "id": "hr"}})}},
    {"==": {"left": ctx("minute"), "right": ctx("accessMinute")}},          # attribute vs attribute
    {"contains": {"left": ctx("dayType"), "right": v("work")}},
    {".": {"left": {"Var": "resource"}, "attr": "owner"}},
])
def test_unsupported_syntax(body):
    with pytest.raises(CompileError) as e:
        compile_json(policy_json("permit", body))
    assert e.value.code == "UNSUPPORTED_SYNTAX"


def test_unsupported_scopes_and_templates():
    with pytest.raises(CompileError):
        compile_json(policy_json("permit", None, principal={"op": "==", "entity": {"type": "User", "id": "binh"}}))
    d = policy_json("permit", None)
    d["templates"] = {"t0": {}}
    with pytest.raises(CompileError):
        compile_json(d)


@pytest.mark.parametrize("body,code", [
    (ctx("dayType"), "TYPE_ERROR"),                                               # enum used as bool
    ({">": {"left": ctx("onCall"), "right": v(3)}}, "TYPE_ERROR"),                # cmp on bool
    ({"==": {"left": ctx("dayType"), "right": v("holiday")}}, "TYPE_ERROR"),      # outside domain
    ({"<": {"left": ctx("dayType"), "right": v("x")}}, "TYPE_ERROR"),             # ordering on string
    (ctx("inBathroom"), "UNKNOWN_ATTRIBUTE"),
])
def test_type_errors(body, code):
    with pytest.raises(CompileError) as e:
        compile_json(policy_json("permit", body), SCHEMA)
    assert e.value.code == code


# --------------------------------------------------------------------------
# Kleene on the running example (keys of q_A, q_B, q_C, q_D)
# --------------------------------------------------------------------------
def test_kleene_running_example():
    assert kleene(PHI1, sigma(minute=540, atHome=False)) == "T"           # 09:00, {false}
    assert kleene(PHI1, sigma(minute=620, atHome=True)) == "F"            # 10:20, {true}
    assert kleene(PHI1, sigma(minute=650, atHome=[True, False])) == "U"   # 10:50, {true,false}
    assert kleene(PHI1, sigma(dayType="off", minute=1140, onCall=[True, False])) == "U"   # q_B
    assert kleene(PHI1, sigma(dayType=["work", "off"], minute=600, onCall=True)) == "U"   # q_C
    assert kleene(PHI1, sigma(role="customer")) == "F"                                     # q_D


# --------------------------------------------------------------------------
# Exact evaluation with Z3
# --------------------------------------------------------------------------
z3enc = pytest.importorskip("cpsedge.compiler.z3enc")


def enc(k=None):
    return z3enc.Z3Encoder(SCHEMA, k)


def test_exact_q_a_uncertain_key():
    r = z3enc.exact_outcome(PHI1, sigma(minute=650, atHome=[True, False]), enc())
    assert r.outcome == "withhold"
    assert r.smt_calls == 2                    # C5 example: smt_calls = 2 for the U key
    assert r.unknown == ["atHome"]
    assert r.deciding_sets == [["atHome"]]


def test_exact_q_b_roster_down():
    r = z3enc.exact_outcome(PHI1, sigma(dayType="off", minute=1140, onCall=[True, False]), enc())
    assert r.outcome == "withhold" and r.deciding_sets == [["onCall"]]


def test_exact_q_c_releases_where_kleene_withholds():
    """q_C: HR calendar down, on call, not home -> exact = release (Kleene U)."""
    s = sigma(dayType=["work", "off"], minute=600, onCall=True)
    assert kleene(PHI1, s) == "U"
    assert z3enc.exact_outcome(PHI1, s, enc()).outcome == "release"


def test_exact_q_d_customer():
    assert z3enc.exact_outcome(PHI1, sigma(role="customer"), enc()).outcome == "redact"


def test_exact_missing_attribute_is_full_domain():
    s = sigma(minute=650)
    del s["atHome"]
    r = z3enc.exact_outcome(PHI1, s, enc())
    assert r.outcome == "withhold" and r.deciding_sets == [["atHome"]]


def test_exact_inconsistent_evidence():
    s = sigma()
    s["atHome"] = []                          # empty set -> W_K(sigma) is empty
    assert z3enc.exact_outcome(PHI1, s, enc()).outcome == "inconsistent"


def test_deciding_sets_two_unknowns():
    """dayType and atHome unknown, on call: only atHome decides (both dayType values permit)."""
    s = sigma(dayType=["work", "off"], minute=600, onCall=True, atHome=[True, False])
    r = z3enc.exact_outcome(PHI1, s, enc())
    assert r.outcome == "withhold"
    assert r.deciding_sets == [["atHome"]]


# --------------------------------------------------------------------------
# K links (09 §9.1 counterexample table)
# --------------------------------------------------------------------------
SCHEMA_B = AttributeSchema.model_validate({
    "attributes": {"atHome": {"scope": "record", "type": "bool", "estimated": True},
                   "b": {"scope": "record", "type": "bool"}},
    "protected_values": [{"attr": "atHome", "value": True}],
})
K_LINK = {"op": "or", "args": [
    {"op": "and", "args": [{"op": "bool", "attr": "atHome"}, {"op": "bool", "attr": "b"}]},
    {"op": "and", "args": [{"op": "not", "arg": {"op": "bool", "attr": "atHome"}},
                           {"op": "not", "arg": {"op": "bool", "attr": "b"}}]}]}  # home <-> b


def test_k_links_protected_rejected_by_default():
    with pytest.raises(CompileError) as e:
        build_K(SCHEMA_B, [K_LINK])
    assert e.value.code == "K_LINKS_PROTECTED"


def test_k_links_counterexample_releases():
    """With reject_k_links=False: Gamma_home={T,F}, b={F} -> released (Theorem 4 does not apply)."""
    k = build_K(SCHEMA_B, [K_LINK], reject_k_links=False)
    assert k.links_protected
    phi = {"op": "not", "arg": {"op": "bool", "attr": "atHome"}}
    r = z3enc.exact_outcome(phi, {"atHome": [True, False], "b": [False]}, z3enc.Z3Encoder(SCHEMA_B, k))
    assert r.outcome == "release"
    assert kleene(phi, {"atHome": [True, False], "b": [False]}) == "U"


def test_k_without_estimated_attributes_is_fine():
    k = build_K(SCHEMA, [{"op": "cmp", "attr": "minute", "rel": ">=", "val": 0}])
    assert not k.links_protected


# --------------------------------------------------------------------------
# Random partial evidence: Proposition 1, BDD = Z3
# --------------------------------------------------------------------------
ROLES = ["supervisor", "customer", "hr"]
MINUTES = [0, 479, 480, 650, 1020, 1021, 1439]


def nonempty_subset(values):
    return st.lists(st.sampled_from(values), min_size=1, max_size=len(values), unique=True)


partial_sigma = st.fixed_dictionaries({
    "role": nonempty_subset(ROLES),
    "dayType": nonempty_subset(["work", "off"]),
    "minute": st.sampled_from(MINUTES).map(lambda m: [m]),
    "onCall": nonempty_subset([True, False]),
    "atHome": nonempty_subset([True, False]),
})


@settings(max_examples=400, deadline=None)
@given(partial_sigma)
def test_proposition1_kleene_agrees_with_z3(s):
    tv = kleene(PHI1, s)
    if tv == "U":
        return
    r = z3enc.exact_outcome(PHI1, s, enc(), with_deciding_sets=False)
    assert r.outcome == {"T": "release", "F": "redact"}[tv]


@settings(max_examples=400, deadline=None)
@given(partial_sigma)
def test_bdd_equals_z3(s):
    bdd = pytest.importorskip("cpsedge.compiler.bdd")
    pytest.importorskip("dd")
    ev = _bdd_cache.setdefault("phi1", bdd.BddEvaluator(PHI1, SCHEMA))
    assert ev.outcome(s) == z3enc.exact_outcome(PHI1, s, enc(), with_deciding_sets=False).outcome


_bdd_cache: dict = {}


# --------------------------------------------------------------------------
# Differential: classical = Z3 (singleton evidence) = cedarpy
# --------------------------------------------------------------------------
world = st.fixed_dictionaries({
    "role": st.sampled_from(ROLES),
    "dayType": st.sampled_from(["work", "off"]),
    "minute": st.integers(min_value=0, max_value=1439),
    "onCall": st.booleans(),
    "atHome": st.booleans(),
})


@settings(max_examples=DIFF_N, deadline=None)
@given(world)
def test_differential_classical_vs_z3(w):
    expected = classical(PHI1, w)
    r = z3enc.exact_outcome(PHI1, {k: [x] for k, x in w.items()}, enc(), with_deciding_sets=False)
    assert r.outcome == ("release" if expected else "redact")


def _cedar_allows(cedarpy, w):
    ents = [
        {"uid": {"__entity": {"type": "Role", "id": r}}, "attrs": {}, "parents": []} for r in ROLES
    ] + [
        {"uid": {"__entity": {"type": "User", "id": "u"}}, "attrs": {},
         "parents": [{"__entity": {"type": "Role", "id": w["role"]}}]},
        {"uid": {"__entity": {"type": "Stream", "id": "an/location"}}, "attrs": {}, "parents": []},
    ]
    req = {"principal": 'User::"u"', "action": 'Action::"read"', "resource": 'Stream::"an/location"',
           "context": {k: w[k] for k in ("dayType", "minute", "onCall", "atHome")}}
    return cedarpy.is_authorized(req, PHI1_CEDAR, ents).allowed


@settings(max_examples=DIFF_N, deadline=None)
@given(world)
def test_differential_classical_vs_cedarpy(w):
    cedarpy = pytest.importorskip("cedarpy")
    assert classical(PHI1, w) == _cedar_allows(cedarpy, w)


def test_bounded_exhaustive_vs_cedarpy():
    """Every combination with minute reduced to cell representatives and boundaries."""
    cedarpy = pytest.importorskip("cedarpy")
    minutes = sorted({b for b in cells(minute_comparisons(PHI1))[:-1]} | {b - 1 for b in [480, 1021]} | {1439})
    n = 0
    for role, day, m, oc, ah in itertools.product(ROLES, ["work", "off"], minutes, [True, False], [True, False]):
        w = {"role": role, "dayType": day, "minute": m, "onCall": oc, "atHome": ah}
        assert classical(PHI1, w) == _cedar_allows(cedarpy, w), w
        n += 1
    assert n == 3 * 2 * len(minutes) * 2 * 2
