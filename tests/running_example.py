"""The paper's running example built from system modules (spec 09 §9.1).

Owner `an` (Asia/Ho_Chi_Minh), consumer Binh (supervisor), policy phi1.
B0: evidence is built here directly; from B2 on it comes from M7 + M8.
`truth` is kept beside the records for the tests only; the PDP never sees it.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from cpsedge.compiler import PolicyIR, Rule, compile_json
from cpsedge.contracts import AttributeSchema, Request
from cpsedge.pdp import DecideContext, PolicyContext, PolicyVersion, RecordEvidence
from cpsedge.timecore import Interval, format_utc, iter_records

DATA = Path(__file__).parent / "data"
ZONE = "Asia/Ho_Chi_Minh"
UTC = timezone.utc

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

PHI1_CEDAR = (DATA / "phi1.cedar").read_text(encoding="utf-8")
PHI1_IR = compile_json((DATA / "phi1_policy.json").read_text(encoding="utf-8"), SCHEMA)
V1 = PolicyVersion("an/v1#9c1e", PHI1_IR, PHI1_CEDAR)

# v2 = v1 + "not 12:00-13:00" (narrowing)
NO_LUNCH = Rule("policy2", "forbid", {"op": "const", "val": True},
                {"op": "and", "args": [{"op": "cmp", "attr": "minute", "rel": ">=", "val": 720},
                                       {"op": "cmp", "attr": "minute", "rel": "<", "val": 780}]},
                action="read")
V2 = PolicyVersion("an/v2#b7d0", PolicyIR(PHI1_IR.rules + (NO_LUNCH,)))

# Mandatory rules (v0.3): M1 "HR never reads", M2 "nobody reads 00:00-05:00"
M1 = PolicyVersion("M/hr#1", PolicyIR((Rule("m1", "forbid", {"op": "in_role", "role": "hr"},
                                            {"op": "const", "val": True}, action="read"),)),
                   'forbid (principal in Role::"hr", action == Action::"read", resource);')
M2 = PolicyVersion("M/night#1", PolicyIR((Rule("m2", "forbid", {"op": "const", "val": True},
                                               {"op": "cmp", "attr": "minute", "rel": "<", "val": 300},
                                               action="read"),)),
                   'forbid (principal, action == Action::"read", resource) when { context.minute < 300 };')

# Scores used by the arg-max arms (spec 09 §9.1 "Tập dự đoán")
P_FALSE, P_BOTH, P_TRUE = 0.03, 0.40, 0.95


def utc(day: str, hhmm: str) -> datetime:
    """Local time in Ho Chi Minh (UTC+7, no DST) -> UTC instant."""
    local = datetime.fromisoformat(f"{day}T{hhmm}:00")
    return (local - timedelta(hours=7)).replace(tzinfo=UTC)


def request(day: str, start: str, end: str, t_access: datetime, consumer="binh", role="supervisor",
            rid="q-7f1c", workload=None) -> Request:
    d = {"request_id": rid, "consumer": {"id": consumer, "roles": [role]}, "action": "read",
         "owner": "an", "stream": "location",
         "interval": {"from": format_utc(utc(day, start)), "to": format_utc(utc(day, end))},
         "t_access": format_utc(t_access)}
    if workload:
        d["workload"] = workload
    return Request.model_validate(d)


def athome_set(minute: int) -> tuple[list, bool]:
    """(frozen set, truth) for Tuesday 2026-11-03 (spec 09 §9.1)."""
    if minute < 600:
        return [False], False          # 08:00-09:59
    if minute < 645:
        return [True], True            # 10:00-10:44
    if minute < 660:
        return [True, False], True     # 10:45-10:59, truly home
    if minute < 670:
        return [True, False], False    # 11:00-11:09, truly not home
    return [False], False              # 11:10-...


def scores(s: list) -> dict:
    p = P_BOTH if len(s) == 2 else (P_TRUE if s == [True] else P_FALSE)
    return {"atHome": {"true": p, "false": round(1 - p, 2)}}


def records(day: str, start: str, end: str, *, dayType=("work",), onCall=(False,), atHome=None,
            refined: dict | None = None) -> tuple[list[RecordEvidence], dict[str, bool]]:
    """Records of `an` in [start, end) local, with evidence and truth.

    refined: {"HH:MM-HH:MM": [set]} intersects the frozen atHome set (testimony via M7 later).
    """
    i = Interval(utc(day, start), utc(day, end))
    out, truth = [], {}
    for t in iter_records(i):
        local_min = (t.hour * 60 + t.minute + 7 * 60) % 1440
        if atHome is None:
            s, true_home = athome_set(local_min)
        else:
            s, true_home = list(atHome), False
        s = list(s)
        for span, rset in (refined or {}).items():
            a, b = span.split("-")
            lo, hi = int(a[:2]) * 60 + int(a[3:]), int(b[:2]) * 60 + int(b[3:])
            if lo <= local_min < hi:
                s = [v for v in s if v in rset]
        rid = f"an/location/{format_utc(t)}"
        out.append(RecordEvidence(rid, t, {"dayType": list(dayType), "onCall": list(onCall), "atHome": s},
                                  p_hat=scores(s)))
        truth[rid] = true_home
    return out, truth


def context(**kw) -> DecideContext:
    return DecideContext(schema=SCHEMA, zone=ZONE, **kw)


def policies(*mandatory: PolicyVersion, access: PolicyVersion = V1, **record_versions) -> PolicyContext:
    return PolicyContext(access=access, record_versions=dict(record_versions), mandatory=list(mandatory))


# The four requests of Table 1
Q_A = dict(day="2026-11-03", start="09:00", end="15:00", t_access=utc("2026-11-03", "15:05"))
Q_B = dict(day="2026-11-07", start="19:00", end="20:00", t_access=utc("2026-11-07", "20:05"))
Q_C = dict(day="2026-11-18", start="10:00", end="11:00", t_access=utc("2026-11-18", "11:05"))
