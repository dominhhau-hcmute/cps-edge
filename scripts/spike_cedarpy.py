"""Spike: check how cedarpy 4.12.2 behaves before writing M10 and the Cedar arms.

Plan step 3 (B0). Five questions:
  Q1  What JSON does policies_to_json_str give for phi1?  (M10 builds its IR on it)
  Q2  is_authorized with a full context: do the decisions match phi1?
  Q3  is_authorized with a MISSING attribute: decision + diagnostics.errors
      (basis of cedar_default / cedar_strict)
  Q4  is_authorized_partial: does it exist, what does a residual look like?
      (basis of cedar_partial; if unusable, the PARTIAL arm must be redesigned)
  Q5  The `has` counterexample of spec 05 §M10.

Run from the repo root:
    uv run python scripts/spike_cedarpy.py

Writes:
    notes/cedarpy-spike.json     every raw result (send this back for review)
    notes/phi1_policy.json       output of policies_to_json_str for phi1

IMPORTANT: PHI1 below is reconstructed from the developer spec (05 §M10 IR example,
09 §9.1). Compare it with Supplement §S2.1 of the paper and fix it if they differ.
"""
from __future__ import annotations

import inspect
import json
import time
import traceback
from pathlib import Path

import cedarpy

NOTES = Path("notes")
NOTES.mkdir(exist_ok=True)

# --------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------
PHI1 = """
permit (
  principal in Role::"supervisor",
  action == Action::"read",
  resource
)
when {
  (context.dayType == "work" && context.minute >= 480 && context.minute <= 1020)
  || (context.dayType == "off" && context.onCall)
};

forbid (
  principal,
  action == Action::"read",
  resource
)
when { context.atHome };
"""

HAS_POLICY = """
permit (principal, action, resource);
forbid (principal, action, resource) when { !(context has atHome) };
"""

SCHEMA = {
    "": {
        "entityTypes": {
            "User": {"memberOfTypes": ["Role"]},
            "Role": {},
            "Stream": {},
        },
        "actions": {
            "read": {
                "appliesTo": {
                    "principalTypes": ["User"],
                    "resourceTypes": ["Stream"],
                    "context": {
                        "type": "Record",
                        "attributes": {
                            "dayType": {"type": "String"},
                            "minute": {"type": "Long"},
                            "onCall": {"type": "Boolean"},
                            "atHome": {"type": "Boolean"},
                        },
                    },
                }
            }
        },
    }
}


def entity(type_: str, id_: str, parents: list[tuple[str, str]] = ()) -> dict:
    return {
        "uid": {"__entity": {"type": type_, "id": id_}},
        "attrs": {},
        "parents": [{"__entity": {"type": t, "id": i}} for t, i in parents],
    }


ENTITIES = [
    entity("Role", "supervisor"),
    entity("Role", "customer"),
    entity("User", "binh", [("Role", "supervisor")]),
    entity("User", "chi", [("Role", "customer")]),
    entity("Stream", "an/location"),
]


def request(user: str, context: dict) -> dict:
    return {
        "principal": f'User::"{user}"',
        "action": 'Action::"read"',
        "resource": 'Stream::"an/location"',
        "context": context,
    }


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
results: dict = {}


def jsonable(obj, depth: int = 0):
    """Best-effort dump of whatever cedarpy returns."""
    if depth > 4:
        return repr(obj)
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, dict):
        return {str(k): jsonable(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v, depth + 1) for v in obj]
    out = {"__type__": type(obj).__name__, "__repr__": repr(obj)}
    for name in dir(obj):
        if name.startswith("_"):
            continue
        try:
            val = getattr(obj, name)
        except Exception as e:  # noqa: BLE001
            out[name] = f"<error {e}>"
            continue
        if callable(val):
            continue
        out[name] = jsonable(val, depth + 1)
    return out


def run(key: str, fn, *args, **kwargs):
    t0 = time.perf_counter()
    try:
        res = fn(*args, **kwargs)
        rec = {"ok": True, "result": jsonable(res)}
    except Exception as e:  # noqa: BLE001
        res = None
        rec = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()}
    rec["ms"] = round((time.perf_counter() - t0) * 1000, 3)
    results[key] = rec
    return res, rec


def decision_of(res) -> str:
    if res is None:
        return "ERROR"
    for attr in ("decision", "allowed"):
        if hasattr(res, attr):
            return str(getattr(res, attr))
    return repr(res)


def errors_of(res):
    diag = getattr(res, "diagnostics", None)
    if diag is None:
        return None
    errs = getattr(diag, "errors", None)
    if errs is None and isinstance(diag, dict):
        errs = diag.get("errors")
    return jsonable(errs)


def check(label: str, got: str, expect: str) -> None:
    ok = expect.lower() in got.lower()
    print(f"  [{'PASS' if ok else 'FAIL'}] {label:55s} got={got}  expect~{expect}")
    results.setdefault("_checks", []).append({"case": label, "got": got, "expect": expect, "pass": ok})


# --------------------------------------------------------------------------
# Q0  Environment and API surface
# --------------------------------------------------------------------------
print("== Q0 API surface ==")
api = {}
for name in sorted(n for n in dir(cedarpy) if not n.startswith("_")):
    obj = getattr(cedarpy, name)
    try:
        sig = str(inspect.signature(obj)) if callable(obj) else None
    except (TypeError, ValueError):
        sig = "(signature unavailable)"
    api[name] = sig
    print(f"  {name}{sig or ''}")
results["_version"] = getattr(cedarpy, "__version__", "unknown")
results["_api"] = api
print(f"  cedarpy version: {results['_version']}")

# --------------------------------------------------------------------------
# Q1  policies_to_json_str and validation
# --------------------------------------------------------------------------
print("\n== Q1 policies_to_json_str(phi1) ==")
res, rec = run("Q1_to_json", cedarpy.policies_to_json_str, PHI1)
if rec["ok"]:
    (NOTES / "phi1_policy.json").write_text(json.dumps(json.loads(res), indent=2), encoding="utf-8")
    print("  ok -> notes/phi1_policy.json")
else:
    print("  FAILED:", rec["error"])

if hasattr(cedarpy, "validate_policies"):
    res, rec = run("Q1_validate", cedarpy.validate_policies, PHI1, json.dumps(SCHEMA))
    print("  validate_policies:", "ok" if rec["ok"] else rec["error"], "->", jsonable(res) if rec["ok"] else "")

# --------------------------------------------------------------------------
# Q2  Full context: decisions must match phi1
# --------------------------------------------------------------------------
print("\n== Q2 is_authorized, full context ==")
full = lambda **kw: {"dayType": "work", "minute": 600, "onCall": False, "atHome": False, **kw}  # noqa: E731
cases = [
    ("work 10:00 not home (binh)", "binh", full(), "allow"),
    ("work 10:00 AT HOME (binh)", "binh", full(atHome=True), "deny"),
    ("work 17:00 = minute 1020 boundary", "binh", full(minute=1020), "allow"),
    ("work 17:01 = minute 1021 boundary", "binh", full(minute=1021), "deny"),
    ("work 08:00 = minute 480 boundary", "binh", full(minute=480), "allow"),
    ("work 07:59 = minute 479 boundary", "binh", full(minute=479), "deny"),
    ("off 19:00 on call (q_B, onCall=true)", "binh", full(dayType="off", minute=1140, onCall=True), "allow"),
    ("off 19:00 not on call (q_B, onCall=false)", "binh", full(dayType="off", minute=1140), "deny"),
    ("customer, work 10:00 (q_D)", "chi", full(), "deny"),
]
for label, user, ctx, expect in cases:
    res, _ = run(f"Q2::{label}", cedarpy.is_authorized, request(user, ctx), PHI1, ENTITIES)
    check(label, decision_of(res), expect)

# --------------------------------------------------------------------------
# Q3  Missing attribute: what Cedar does and what diagnostics say
# --------------------------------------------------------------------------
print("\n== Q3 is_authorized, missing attribute (no schema) ==")
missing_cases = [
    # atHome missing -> forbid errors and is skipped -> permit alone decides (the ARGMAX leak)
    ("atHome missing, work 10:00", {"dayType": "work", "minute": 600, "onCall": False}),
    # onCall missing on a day off -> permit errors -> default deny
    ("onCall missing, off 19:00 (q_B outage)", {"dayType": "off", "minute": 1140, "atHome": False}),
    # dayType missing (q_C outage)
    ("dayType missing, 10:00 (q_C outage)", {"minute": 600, "onCall": True, "atHome": False}),
]
for label, ctx in missing_cases:
    res, _ = run(f"Q3::{label}", cedarpy.is_authorized, request("binh", ctx), PHI1, ENTITIES)
    print(f"  {label:45s} decision={decision_of(res)}")
    print(f"  {'':45s} errors={json.dumps(errors_of(res))[:300]}")

print("\n   ... same with schema passed (does cedarpy reject the request instead?)")
res, rec = run("Q3::atHome missing WITH schema", cedarpy.is_authorized,
               request("binh", {"dayType": "work", "minute": 600, "onCall": False}),
               PHI1, ENTITIES, json.dumps(SCHEMA))
print(f"  decision={decision_of(res)}  ok={rec['ok']}  {rec.get('error', '')[:200]}")

# --------------------------------------------------------------------------
# Q4  Partial evaluation
# --------------------------------------------------------------------------
print("\n== Q4 is_authorized_partial ==")
partial_fn = getattr(cedarpy, "is_authorized_partial", None)
results["Q4_exists"] = partial_fn is not None
if partial_fn is None:
    print("  NOT AVAILABLE in this cedarpy -> PARTIAL arm must be redesigned (record in configs/arms.yaml)")
else:
    unknown = {"__extn": {"fn": "unknown", "arg": "atHome"}}
    tries = [
        ("atHome = unknown() in context", {"dayType": "work", "minute": 600, "onCall": False, "atHome": unknown}),
        ("atHome omitted from context", {"dayType": "work", "minute": 600, "onCall": False}),
        ("all known, not home (should be concrete Allow)", full()),
    ]
    for label, ctx in tries:
        res, rec = run(f"Q4::{label}", partial_fn, request("binh", ctx), PHI1, ENTITIES)
        print(f"  {label:48s} ok={rec['ok']}")
        print(f"  {'':48s} {json.dumps(rec.get('result', rec.get('error')))[:400]}")

# --------------------------------------------------------------------------
# Q5  `has` counterexample (spec 05 §M10)
# --------------------------------------------------------------------------
print("\n== Q5 `has` counterexample ==")
for label, ctx, expect in [
    ("context WITHOUT atHome", {}, "deny"),
    ("atHome = true", {"atHome": True}, "allow"),
    ("atHome = false", {"atHome": False}, "allow"),
]:
    res, _ = run(f"Q5::{label}", cedarpy.is_authorized, request("binh", ctx), HAS_POLICY, ENTITIES)
    check(f"has-policy, {label}", decision_of(res), expect)

# --------------------------------------------------------------------------
# Save
# --------------------------------------------------------------------------
out = NOTES / "cedarpy-spike.json"
out.write_text(json.dumps(results, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
checks = results.get("_checks", [])
print(f"\nChecks passed: {sum(c['pass'] for c in checks)}/{len(checks)}")
print(f"Wrote {out}")