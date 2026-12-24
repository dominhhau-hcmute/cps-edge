"""Field decisions through the real PDP: M10 compile + M13 `decide` (arm FROZEN, exact evaluator).

Per phone:
  policy  "supervisor may see my location during my (simulated) work hours, except when I am at home":
      permit (principal in Role::"supervisor", action == Action::"read", resource)
        when { context.dayType == "work" && context.minute >= S && context.minute < E };
      forbid (principal, action == Action::"read", resource) when { context.atHome };
    with S, E and the work days from the phone's schedule. Compiled by M10 (from the Cedar text when cedarpy
    is installed, else from the equivalent Cedar JSON: both go through compile_json).
  records one per minute WITH a GPS fix (a minute without a fix is not a location record):
    sigma = {dayType: [work|off from the schedule's days], onCall: [false], atHome: the frozen set};
    `minute` is computed by the PDP from t_utc in the phone's zone (M1).
  requests  the supervisor reads every `block_min`-minute block, one minute after it ends.
The answer of every record is compared with the hand-written 3-valued rule of field.export.decide
(cross-check): they must agree on every minute.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Optional

import pandas as pd

from cpsedge.field.export import Sched

SETS = {"true": [True], "false": [False], "both": [True, False]}


def demo_cedar(s: Sched) -> str:
    return ('permit (principal in Role::"supervisor", action == Action::"read", resource)\n'
            f'  when {{ context.dayType == "work" && context.minute >= {s.start} && context.minute < {s.end} }};\n'
            'forbid (principal, action == Action::"read", resource) when { context.atHome };')


def _ctx(attr):
    return {".": {"left": {"Var": "context"}, "attr": attr}}


def demo_json(s: Sched) -> str:
    cond = {"&&": {"left": {"&&": {"left": {"==": {"left": _ctx("dayType"), "right": {"Value": "work"}}},
                                    "right": {">=": {"left": _ctx("minute"), "right": {"Value": s.start}}}}},
                   "right": {"<": {"left": _ctx("minute"), "right": {"Value": s.end}}}}}
    read = {"op": "==", "entity": {"type": "Action", "id": "read"}}
    return json.dumps({"templates": {}, "templateLinks": [], "staticPolicies": {
        "policy0": {"effect": "permit", "principal": {"op": "in", "entity": {"type": "Role", "id": "supervisor"}},
                    "action": read, "resource": {"op": "All"}, "conditions": [{"kind": "when", "body": cond}]},
        "policy1": {"effect": "forbid", "principal": {"op": "All"}, "action": read, "resource": {"op": "All"},
                    "conditions": [{"kind": "when", "body": _ctx("atHome")}]}}})


def compile_demo(s: Sched, schema):
    """(PolicyIR, cedar text, how) - the Cedar text through cedarpy when available."""
    from cpsedge.compiler import compile_cedar, compile_json

    text = demo_cedar(s)
    try:
        return compile_cedar(text, schema), text, "cedar"
    except ImportError:
        return compile_json(demo_json(s), schema), text, "cedar-json"


def pdp_decisions(g: pd.DataFrame, owner: str, sched: Sched, schema, zone: str, set_col: str,
                  block_min: int = 15, ir_text=None) -> tuple[pd.Series, dict]:
    """Outcome per t_utc (minutes with a fix only) from M13 decide, and run info."""
    from zoneinfo import ZoneInfo

    from cpsedge.contracts import Request
    from cpsedge.pdp import DecideContext, PolicyContext, PolicyVersion, RecordEvidence, arm_config, decide
    from cpsedge.timecore import format_utc

    ir, text, how = ir_text or compile_demo(sched, schema)
    pctx = PolicyContext(access=PolicyVersion(f"{owner}/demo#1", ir, text))
    ctx = DecideContext(schema=schema, zone=zone)
    arm = arm_config("FROZEN")
    tz = ZoneInfo(zone)
    fix = g[g["has_fix"]] if "has_fix" in g.columns else g[g["lat"].notna()]   # every minute with a GPS fix
    recs = []
    for t, s in zip(fix["t_utc"].astype(int), fix[set_col]):
        dt = datetime.fromtimestamp(t, timezone.utc)
        day = "work" if dt.astimezone(tz).weekday() in sched.days else "off"
        recs.append(RecordEvidence(f"{owner}/location/{format_utc(dt)}", dt,
                                   {"dayType": [day], "onCall": [False], "atHome": list(SETS[s])},
                                   provenance={"atHome": "estimated"}))
    out: dict[int, str] = {}
    n_req = 0
    if recs:
        t0 = int(fix["t_utc"].min()) // (block_min * 60) * (block_min * 60)
        t_end = int(fix["t_utc"].max()) + 60
        b = t0
        while b < t_end:
            frm = datetime.fromtimestamp(b, timezone.utc)
            to = frm + timedelta(minutes=block_min)
            block = [r for r in recs if frm <= r.t_utc < to]
            if block:
                req = Request.model_validate({
                    "request_id": f"q-field{b}", "consumer": {"id": "supervisor-demo", "roles": ["supervisor"]},
                    "action": "read", "owner": owner, "stream": "location",
                    "interval": {"from": format_utc(frm), "to": format_utc(to)},
                    "t_access": format_utc(to + timedelta(minutes=1))})
                res = decide(req, block, pctx, arm, ctx)
                n_req += 1
                for ro in res.records:
                    out[int(ro.t_utc.timestamp())] = ro.outcome
            b += block_min * 60
    return pd.Series(out, dtype=object), {"policy_compiled_from": how, "requests": n_req, "records": len(recs)}


def add_pdp(g: pd.DataFrame, owner: str, schedule: str, zone: str, schema=None,
            attributes_path: Optional[str] = "schema/attributes.yaml") -> tuple[pd.DataFrame, dict]:
    """Adds pdp_geofence / pdp_cp columns and the cross-check with the hand rule."""
    from cpsedge.field.export import parse_schedule

    if schema is None:
        from cpsedge.contracts.config import load_attributes
        schema = load_attributes(attributes_path)
    sched = parse_schedule(schedule)
    ir_text = compile_demo(sched, schema)
    info: dict = {"policy_cedar": ir_text[1]}
    for m in ("geofence", "cp"):
        dec, i = pdp_decisions(g, owner, sched, schema, zone, f"set_{m}", ir_text=ir_text)
        g[f"pdp_{m}"] = g["t_utc"].astype(int).map(dec)
        both = g[g[f"pdp_{m}"].notna()]
        info[f"pdp_{m}"] = {**i, "counts": {k: int(v) for k, v in both[f"pdp_{m}"].value_counts().items()},
                            "mismatch_vs_rule": int((both[f"pdp_{m}"] != both[f"decision_{m}"]).sum())}
    return g, info


__all__ = ["demo_cedar", "demo_json", "compile_demo", "pdp_decisions", "add_pdp"]
