"""Follow-up spike for Q4: residual shape and when partial evaluation stays concrete.

Run from the repo root:
    uv run python scripts/spike_cedarpy_partial.py
Writes notes/cedarpy-partial.json
"""
from __future__ import annotations

import importlib.metadata as md
import json
from pathlib import Path

import cedarpy

PHI1 = Path("notes/phi1.cedar").read_text(encoding="utf-8") if Path("notes/phi1.cedar").exists() else """
permit (principal in Role::"supervisor", action == Action::"read", resource)
when {
  (context.dayType == "work" && context.minute >= 480 && context.minute <= 1020)
  || (context.dayType == "off" && context.onCall)
};
forbid (principal, action == Action::"read", resource) when { context.atHome };
"""

def ent(t, i, parents=()):
    return {"uid": {"__entity": {"type": t, "id": i}}, "attrs": {},
            "parents": [{"__entity": {"type": a, "id": b}} for a, b in parents]}

ENTITIES = [ent("Role", "supervisor"), ent("Role", "customer"),
            ent("User", "binh", [("Role", "supervisor")]), ent("User", "chi", [("Role", "customer")]),
            ent("Stream", "an/location")]
U = lambda name: {"__extn": {"fn": "unknown", "arg": name}}  # noqa: E731

def req(user, ctx):
    return {"principal": f'User::"{user}"', "action": 'Action::"read"',
            "resource": 'Stream::"an/location"', "context": ctx}

def dump(obj):
    """Every public non-callable attribute, one level deep, plus nested diagnostics."""
    out = {}
    for n in dir(obj):
        if n.startswith("_"):
            continue
        v = getattr(obj, n)
        if callable(v):
            continue
        if hasattr(v, "__dict__") and not isinstance(v, (str, int, float, bool)):
            out[n] = {k: (getattr(v, k) if not callable(getattr(v, k)) else "<fn>")
                      for k in dir(v) if not k.startswith("_")}
        else:
            out[n] = v
    return out

# label, user, context, what a precise partial evaluator should return
CASES = [
    ("A atHome unknown, work 10:00 (decisive)",      "binh", {"dayType": "work", "minute": 600, "onCall": False, "atHome": U("atHome")}, "NoDecision"),
    ("B atHome unknown, CUSTOMER (irrelevant)",      "chi",  {"dayType": "work", "minute": 600, "onCall": False, "atHome": U("atHome")}, "Deny"),
    ("C atHome unknown, work 18:00 (irrelevant)",    "binh", {"dayType": "work", "minute": 1080, "onCall": False, "atHome": U("atHome")}, "Deny"),
    ("D atHome unknown, off & not on call",          "binh", {"dayType": "off", "minute": 600, "onCall": False, "atHome": U("atHome")}, "Deny"),
    ("E onCall unknown, off 19:00, not home (q_B)",  "binh", {"dayType": "off", "minute": 1140, "onCall": U("onCall"), "atHome": False}, "NoDecision"),
    ("F onCall unknown, WORK 10:00 (irrelevant)",    "binh", {"dayType": "work", "minute": 600, "onCall": U("onCall"), "atHome": False}, "Allow"),
    ("G dayType unknown, on call, not home (q_C)",   "binh", {"dayType": U("dayType"), "minute": 600, "onCall": True, "atHome": False}, "Allow (exact) / NoDecision (Kleene-like)"),
    ("H two unknowns: dayType + atHome",             "binh", {"dayType": U("dayType"), "minute": 600, "onCall": True, "atHome": U("atHome")}, "NoDecision"),
]

print(f"cedarpy (installed dist) version: {md.version('cedarpy')}\n")
records = {"version": md.version("cedarpy"), "cases": []}
for label, user, ctx, expect in CASES:
    try:
        r = cedarpy.is_authorized_partial(req(user, ctx), PHI1, ENTITIES)
        d = dump(r)
        dec = str(getattr(r, "decision", "?"))
        rec = {"case": label, "expect": expect, "decision": dec, "raw": d}
    except Exception as e:  # noqa: BLE001
        dec, rec = f"ERROR {type(e).__name__}: {e}", {"case": label, "expect": expect, "error": str(e)}
    records["cases"].append(rec)
    print(f"{label:46s} -> {dec:22s} (precise: {expect})")

print("\nFull result of case A (residual shape):")
print(json.dumps(records["cases"][0].get("raw"), indent=2, default=str)[:3000])

Path("notes").mkdir(exist_ok=True)
Path("notes/cedarpy-partial.json").write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")
print("\nWrote notes/cedarpy-partial.json")