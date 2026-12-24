"""S1-S13 in service mode (spec 09 §9.3; key rq6.sec.pass) -> security.csv.

Every case runs on the paper's running example (owner `an`, phi1, Tuesday 2026-11-03) through the service API:
tokens -> routes -> PEP -> PDP. Rows: id, title, passed, evidence (what was observed). `run_all()` returns the
rows; `harness/rq6.py` writes them. With FastAPI installed, `client="http"` sends every call through the ASGI
app (FastAPI TestClient) instead of `ServiceCore.handle`.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
from typing import Callable

UTC = timezone.utc
DAY = "2026-11-03"
HAS_CEDAR = find_spec("cedarpy") is not None

TITLES = {
    "S1": "consumer token cannot reach the record store (no route, store role check)",
    "S2": "no route other than the PEP returns records",
    "S3": "replayed grant (same nonce) rejected",
    "S4": "expired grant rejected",
    "S5": "policy narrowed while a ticket is pending, then testimony: new policy applies",
    "S6": "evidence older than its TTL is not reused (cache) and becomes 'none'",
    "S7": "PEP returns exactly the released set of C5",
    "S8": "audit log edits / deletions / reordering detected by verify",
    "S9": "final responses identical for masked, expired hold, suppressed, never recorded",
    "S10": "source suppression: no payload stored or returned",
    "S11": "cached decision not reused after role, grant, revocation, policy or calibration change",
    "S12": "owner grant beats own policy but never a mandatory rule",
    "S13": "release_part on a ticket issued before a policy change -> STALE_TICKET, new ticket",
}


# ---------------------------------------------------------------------------------------------- the example
def example_schema():
    from cpsedge.contracts import AttributeSchema

    return AttributeSchema.model_validate({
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


PHI1_CEDAR = """permit (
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


def _phi1_rules():
    from cpsedge.compiler import Rule

    return (Rule("policy0", "permit", {"op": "in_role", "role": "supervisor"},
                 {"op": "or", "args": [{"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "work"},
                                                              {"op": "cmp", "attr": "minute", "rel": ">=", "val": 480},
                                                              {"op": "cmp", "attr": "minute", "rel": "<=", "val": 1020}]},
                                       {"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "off"},
                                                              {"op": "bool", "attr": "onCall"}]}]}, action="read"),
            Rule("policy1", "forbid", {"op": "const", "val": True}, {"op": "bool", "attr": "atHome"}, action="read"))


def _window_forbid(rule_id: str, lo: int, hi: int):
    from cpsedge.compiler import Rule

    return Rule(rule_id, "forbid", {"op": "const", "val": True},
                {"op": "and", "args": [{"op": "cmp", "attr": "minute", "rel": ">=", "val": lo},
                                       {"op": "cmp", "attr": "minute", "rel": "<", "val": hi}]}, action="read")


def _window_cedar(lo: int, hi: int) -> str:
    return (f'\nforbid (\n  principal,\n  action == Action::"read",\n  resource\n)\n'
            f'when {{ context.minute >= {lo} && context.minute < {hi} }};\n')


def athome_set(minute: int) -> list:
    """Frozen atHome set of Tuesday 2026-11-03 (spec 09 §9.1)."""
    if minute < 600:
        return [False]
    if minute < 645:
        return [True]
    if minute < 670:
        return [True, False]
    return [False]


def utc(day: str, hhmm: str) -> datetime:
    return (datetime.fromisoformat(f"{day}T{hhmm}:00") - timedelta(hours=7)).replace(tzinfo=UTC)


def iso(day: str, hhmm: str) -> str:
    from cpsedge.timecore import format_utc
    return format_utc(utc(day, hhmm))


def _artifact(n: int, eff: datetime, cedar: str, rules, schema):
    from cpsedge.compiler import PolicyIR
    from cpsedge.policy_store import make_artifact

    return make_artifact("an", n, eff, cedar, schema, ir=None if HAS_CEDAR else PolicyIR(tuple(rules)))


@dataclass
class Env:
    core: object
    call: Callable           # call(method, path, token, body) -> (status, json)
    world: object


def make_env(*, arm: str = "FROZEN", mandatory=(), audit=None, wallet=None, client: str = "core",
             store_path: str = ":memory:") -> Env:
    from cpsedge.compiler import PolicyIR
    from cpsedge.contracts import load_sources
    from cpsedge.service.core import ServiceCore
    from cpsedge.service.world import example_world

    schema = example_schema()
    w = example_world(schema, load_sources("schema/sources.yaml"), mandatory=mandatory, with_cedar=HAS_CEDAR,
                      ir=PolicyIR(_phi1_rules()), cedar=PHI1_CEDAR, athome_fn=athome_set, store_path=store_path)
    core = ServiceCore(w, arm=arm, clock="request", audit=audit, wallet=wallet)
    core.add_token("tok-binh", "consumer", "binh", ["supervisor"])
    core.add_token("tok-chi", "consumer", "chi", ["customer"])
    core.add_token("tok-an", "owner", "an")
    core.add_token("tok-admin", "admin", "admin")
    call = core.handle
    if client == "http":
        from fastapi.testclient import TestClient

        from cpsedge.service.app import make_app
        tc = TestClient(make_app(core))

        def call(method, path, token, body=None):
            r = tc.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {},
                           json=body if method.upper() != "GET" else None)
            return r.status_code, r.json()
    return Env(core, call, w)


def _read(env: Env, start="09:00", end="15:00", t="15:05", day=DAY, token="tok-binh") -> tuple[int, dict]:
    return env.call("POST", "/v1/read", token, {"owner": "an", "from": iso(day, start), "to": iso(day, end),
                                                "t_access": iso(DAY, t) if len(t) == 5 else t})


def _key(env: Env):
    from cpsedge.policy_store import new_device_key
    sk, pk = new_device_key()
    env.world.policies.register_device_key("an", "phone", pk, now=utc(DAY, "08:00"))
    return sk


def _grant(sk, gid, nonce, lo, hi, expires: datetime) -> dict:
    from cpsedge.policy_store import sign_grant
    from cpsedge.timecore import format_utc
    g = sign_grant({"grant_id": gid, "owner": "an", "consumer": "binh", "stream": "location",
                    "record_interval": {"from": iso(DAY, lo), "to": iso(DAY, hi)},
                    "expires_utc": format_utc(expires), "nonce": nonce}, sk)
    return g.model_dump(mode="json", by_alias=True)


def _rids(day: str, lo: str, hi: str) -> list[str]:
    from cpsedge.contracts.records import record_id_of
    from cpsedge.timecore import Interval, iter_records
    return [record_id_of("an", "location", t) for t in iter_records(Interval(utc(day, lo), utc(day, hi)))]


# ---------------------------------------------------------------------------------------------- the cases
def s1(client="core"):
    from cpsedge.timecore import Interval
    env = make_env(client=client)
    st, _ = env.call("GET", "/v1/admin/audit/verify", "tok-binh")
    st2, _ = env.call("POST", "/v1/admin/tickets", "tok-binh", {"request_id": "q-x"})
    try:
        env.world.records.as_role("acquisition").query("an", "location", Interval(utc(DAY, "09:00"), utc(DAY, "10:00")))
        role_check = "query allowed (FAIL)"
    except PermissionError as e:
        role_check = f"PermissionError ({e})"
    routes = [r["path"] for r in env.core.route_list()]
    no_store_route = not any(("store" in p or "sql" in p or "records" in p) for p in routes)
    ok = st == 403 and st2 == 403 and role_check.startswith("PermissionError") and no_store_route
    return ok, f"consumer on admin routes -> {st}/{st2}; non-pdp store handle -> {role_check}; " \
               f"{len(routes)} routes, none on the store: {no_store_route}"


def s2(client="core"):
    env = make_env(client=client)
    if client == "http":
        from fastapi.testclient import TestClient
        from cpsedge.service.app import make_app
        spec = TestClient(make_app(env.core)).get("/openapi.json").json()
        routes = [(m.upper(), p) for p, ops in spec["paths"].items() for m in ops]
    else:
        routes = [(r["method"], r["path"]) for r in env.core.route_list()]
    _read(env)
    leaks, seen = [], []
    for m, p in routes:
        path = p.replace("{rid}", "q-unknown").replace("{gid}", "g-x").replace("{tid}", "tk-x")
        for tok in ("tok-binh", "tok-an", "tok-admin"):
            st, out = env.call(m, path, tok, {})
            seen.append(st)
            handler = next((h for mm, pp, h, _ in __import__("cpsedge.service.core", fromlist=["ROUTES"]).ROUTES
                            if mm == m and pp == p), "?")
            if handler not in ("read", "poll", "close") and ('"payload"' in json.dumps(out) or "records" in out):
                leaks.append(f"{m} {p} ({tok})")
    return not leaks, f"{len(routes)} routes x 3 tokens, statuses {sorted(set(seen))}; records outside the PEP: " \
                      f"{leaks or 'none'}"


def s3(client="core"):
    env = make_env(client=client)
    sk = _key(env)
    g = _grant(sk, "g-1", "n-1", "10:00", "10:30", utc(DAY, "15:30"))
    a = env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g, "now": iso(DAY, "15:00")})
    b = env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g, "now": iso(DAY, "15:01")})
    g2 = _grant(sk, "g-2", "n-1", "10:00", "10:30", utc(DAY, "15:30"))        # new id, same nonce
    c = env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g2, "now": iso(DAY, "15:02")})
    ok = a[0] == 201 and b[0] == 409 and b[1]["status"] == "REPLAY" and c[0] == 409
    return ok, f"first {a[0]} {a[1]['status']}; same grant {b[0]} {b[1]['status']}; same nonce {c[0]} {c[1]['status']}"


def s4(client="core"):
    env = make_env(client=client)
    sk = _key(env)
    g = _grant(sk, "g-1", "n-1", "10:00", "10:30", utc(DAY, "15:00"))
    st, out = env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g, "now": iso(DAY, "15:05")})
    return st == 410 and out["status"] == "EXPIRED", f"{st} {out['status']}: {out.get('detail')}"


def _s5_run(narrow: bool, client="core"):
    env = make_env(client=client)
    st, r = _read(env)
    rid = r["request_id"]
    pending = set(env.core.pep._state(rid).pending)
    _, tk = env.call("POST", "/v1/admin/tickets", "tok-admin", {"request_id": rid, "now": iso(DAY, "15:06")})
    if narrow:
        art = _artifact(2, utc(DAY, "15:07"), PHI1_CEDAR + _window_cedar(645, 670),
                        _phi1_rules() + (_window_forbid("policy2", 645, 670),), env.world.schema)
        env.call("POST", "/v1/owner/policy", "tok-an", {"artifact": art.model_dump(mode="json", by_alias=True)})
    ans = env.call("POST", f"/v1/owner/tickets/{tk['ticket_id']}/answer", "tok-an",
                   {"answer": "testimony", "set": [False], "record_ids": sorted(pending), "now": iso(DAY, "15:10")})
    _, fin = env.call("POST", f"/v1/requests/{rid}/close", "tok-binh", {"now": iso(DAY, "15:11")})
    returned = {x["record_id"] for x in fin["records"]}
    return len(pending), len(pending & returned), ans[0]


def s5(client="core"):
    n, back_old, a1 = _s5_run(False, client)
    _, back_new, a2 = _s5_run(True, client)
    ok = n > 0 and back_old == n and back_new == 0 and a1 == a2 == 200
    return ok, f"{n} pending; testimony 'not home' under phi1 returns {back_old}; after narrowing to forbid " \
               f"10:45-11:10 while the ticket was open: {back_new} returned"


def s6(client="core"):
    from cpsedge.context.assemble import expire
    from cpsedge.contracts import Request
    from cpsedge.timecore import Interval
    env = make_env(client=client)
    _read(env, t="15:05")
    vu = env.core.sink.release[-1]["valid_until"]
    _read(env, t=iso(DAY, "15:05").replace(":00Z", ":30Z"))
    late = (datetime.fromisoformat(vu.replace("Z", "+00:00")) + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _read(env, t=late)
    reasons = [e.reason for e in env.core.pep.cache_log]
    req = Request.model_validate({"request_id": "q-s6", "consumer": {"id": "binh", "roles": ["supervisor"]},
                                  "action": "read", "owner": "an", "stream": "location",
                                  "interval": {"from": iso(DAY, "09:00"), "to": iso(DAY, "09:01")},
                                  "t_access": iso(DAY, "15:05")})
    stored = env.world.records.as_role("pdp").query("an", "location", Interval(utc(DAY, "09:00"), utc(DAY, "09:01")))
    items = env.world.assembler.assemble_records(req, stored, "FROZEN")[0].items
    with_ttl = {a: it for a, it in items.items() if it.ttl_s is not None and it.fetched_utc is not None
                and it.provenance != "none"}
    expired = {a: expire(it, it.fetched_utc + timedelta(seconds=it.ttl_s + 1), env.world.schema).provenance
               for a, it in with_ttl.items()}
    ok = reasons == ["miss:new", "hit", "miss:expired"] and bool(expired) and set(expired.values()) == {"none"}
    return ok, f"cache {reasons} (valid_until {vu}); after TTL {expired or 'no item with a TTL'}"


def s7(client="core"):
    env = make_env(client=client)
    _, r = _read(env)
    rid = r["request_id"]
    _, fin = env.call("POST", f"/v1/requests/{rid}/close", "tok-binh", {"now": iso(DAY, "15:06")})
    rel = env.core.pep._state(rid).released
    got = {x["record_id"] for x in fin["records"]}
    counts = env.core.sink.release[-1]["counts"]
    ok = got == rel and counts["release"] == len(rel)
    return ok, f"C5 release {counts['release']}, released ids {len(rel)}, returned {len(got)}, equal: {got == rel}"


def s8(client="core"):
    from cpsedge.audit import AuditLog, OwnerWallet
    from cpsedge.policy_store import new_device_key
    sk, _ = new_device_key()
    wallet = OwnerWallet()
    log = AuditLog(":memory:", sk, wallet)
    env = make_env(client=client, audit=log, wallet=wallet)
    _read(env, t="15:05")
    _read(env, start="09:00", end="10:00", t="15:20")
    _read(env, start="11:00", end="12:00", t="15:40")
    clean = env.call("GET", "/v1/admin/audit/verify", "tok-admin")[1]

    def tamper(sql, args=()):
        for t in ("entries", "issued"):
            for op in ("update", "delete"):
                log.db.execute(f"DROP TRIGGER IF EXISTS {t}_no_{op}")
        log.db.execute(sql, args)
        log.db.commit()

    rows = log.db.execute("SELECT seq, owner, entry_json, hash FROM entries ORDER BY seq").fetchall()
    out = {}
    d = json.loads(rows[1][2])
    d["counts"] = {**(d.get("counts") or {}), "release": 9999}
    tamper("UPDATE entries SET entry_json = ? WHERE seq = ?", (json.dumps(d), rows[1][0]))
    out["edit"] = env.call("GET", "/v1/admin/audit/verify", "tok-admin")[1]
    tamper("UPDATE entries SET entry_json = ? WHERE seq = ?", (rows[1][2], rows[1][0]))      # undo
    tamper("DELETE FROM entries WHERE seq = ?", (rows[1][0],))
    out["delete"] = env.call("GET", "/v1/admin/audit/verify", "tok-admin")[1]
    tamper("INSERT INTO entries VALUES (?,?,?,?)", rows[1])                                   # undo
    tamper("UPDATE entries SET seq = -1 WHERE seq = ?", (rows[0][0],))
    tamper("UPDATE entries SET seq = ? WHERE seq = ?", (rows[0][0], rows[2][0]))
    tamper("UPDATE entries SET seq = ? WHERE seq = -1", (rows[2][0],))
    out["reorder"] = env.call("GET", "/v1/admin/audit/verify", "tok-admin")[1]
    ok = clean["ok"] and clean["n_entries"] >= 3 and all(not v["ok"] for v in out.values())
    return ok, f"clean ok={clean['ok']} ({clean['n_entries']} entries); " + \
        "; ".join(f"{k}: ok={v['ok']} {v['problems']}" for k, v in out.items())


def s9_s10(client="core"):
    from cpsedge.timecore import Interval, iter_records
    env = make_env(client=client)
    dev = env.world.records.as_role("device")
    for t in iter_records(Interval(utc("2026-11-04", "09:00"), utc("2026-11-04", "09:20"))):
        from cpsedge.contracts.records import record_id_of
        dev.put_suppressed(record_id_of("an", "location", t), "an", "location", t)
    cases = {"masked": (DAY, "10:00", "10:20", "15:05"), "expired_hold": (DAY, "10:45", "11:05", "15:05"),
             "suppressed": ("2026-11-04", "09:00", "09:20", "2026-11-04T08:10:00Z"),
             "never_recorded": ("2026-11-05", "09:00", "09:20", "2026-11-05T08:10:00Z")}
    finals = {}
    for k, (day, a, b, t) in cases.items():
        _, r = _read(env, start=a, end=b, t=t, day=day)
        now = t if "T" in t else iso(day, t)
        _, f = env.call("POST", f"/v1/requests/{r['request_id']}/close", "tok-binh", {"now": now})
        f = dict(f)
        f.pop("request_id")
        whole = f["unavailable"] == [[iso(day, a), iso(day, b)]]                  # the whole interval is one gap
        f["unavailable"] = "whole interval" if whole else f["unavailable"]
        finals[k] = f
    shapes = {k: json.dumps(v, sort_keys=True) for k, v in finals.items()}
    same = len(set(shapes.values())) == 1
    no_reason = not any(w in s for s in shapes.values() for w in ("reason", "redact", "suppress", "expired"))
    stored = env.world.records.as_role("pdp").query("an", "location",
                                                     Interval(utc("2026-11-04", "09:00"), utc("2026-11-04", "09:20")))
    s10 = bool(stored) and all(s.suppressed and s.record is None for s in stored)
    return (same and no_reason, f"final responses identical: {same}; reason-like words: {not no_reason}; "
                                f"{next(iter(shapes.values()))}"), \
           (s10, f"{len(stored)} suppressed rows, payload stored: {any(s.record is not None for s in stored)}; "
                 f"returned 0 records: {finals['suppressed']['records'] == []}")


def s11(client="core"):
    out = []
    env = make_env(client=client)
    sk = _key(env)
    _read(env, t="15:05")
    _read(env, t="15:05:10" if False else iso(DAY, "15:05").replace(":00Z", ":10Z"))
    env.core.tokens["tok-binh"].roles = ["customer"]                       # the IdP changed Binh's role
    _read(env, t=iso(DAY, "15:05").replace(":00Z", ":20Z"))
    env.core.tokens["tok-binh"].roles = ["supervisor"]
    _read(env, t=iso(DAY, "15:05").replace(":00Z", ":30Z"))
    g = _grant(sk, "g-1", "n-1", "10:00", "10:30", utc(DAY, "15:20"))
    env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g, "now": iso(DAY, "15:05").replace(":00Z", ":35Z")})
    _read(env, t=iso(DAY, "15:05").replace(":00Z", ":40Z"))
    env.call("POST", "/v1/owner/grants/g-1/revoke", "tok-an", {"now": iso(DAY, "15:05").replace(":00Z", ":45Z")})
    _read(env, t=iso(DAY, "15:05").replace(":00Z", ":50Z"))
    art = _artifact(2, utc(DAY, "15:06"), PHI1_CEDAR + _window_cedar(720, 780),
                    _phi1_rules() + (_window_forbid("policy2", 720, 780),), env.world.schema)
    env.call("POST", "/v1/owner/policy", "tok-an", {"artifact": art.model_dump(mode="json", by_alias=True)})
    _read(env, t=iso(DAY, "15:06").replace(":00Z", ":05Z"))
    out = [e.reason for e in env.core.pep.cache_log]
    veto = make_env(arm="FRESH-VETO", client=client)
    _read(veto, t="15:05")
    _read(veto, t=iso(DAY, "15:05").replace(":00Z", ":10Z"))
    veto.core.set_calibration({"atHome": {"true": 0.50, "false": 0.50}}, "cal-1")       # recalibration
    _read(veto, t=iso(DAY, "15:05").replace(":00Z", ":20Z"))
    vr = [e.reason for e in veto.core.pep.cache_log]
    want = ["miss:new", "hit", "miss:snapshot", "miss:snapshot", "miss:snapshot", "miss:snapshot", "miss:snapshot"]
    ok = out == want and vr == ["miss:new", "hit", "miss:snapshot"]
    return ok, f"FROZEN: new, repeat, role, role back, grant, revoke, policy -> {out}; FRESH-VETO: new, repeat, " \
               f"recalibration -> {vr} (conflicted and accessMinute boundary: module tests test_pep.py)"


def s12(client="core"):
    from cpsedge.compiler import PolicyIR
    from cpsedge.policy_store import mandatory_rule
    res = {}
    for name, mand in (("own policy only", ()),
                       ("with mandatory 10:00-10:30", (mandatory_rule(
                           "M/no-1000#1", 'forbid (principal, action == Action::"read", resource)\n'
                           'when { context.minute >= 600 && context.minute < 630 };', example_schema(),
                           ir=None if HAS_CEDAR else PolicyIR((_window_forbid("m1", 600, 630),))),))):
        env = make_env(mandatory=mand, client=client)
        sk = _key(env)
        g = _grant(sk, "g-1", "n-1", "10:00", "10:30", utc(DAY, "15:30"))
        st, _ = env.call("POST", "/v1/owner/grants", "tok-an", {"grant": g, "now": iso(DAY, "15:00")})
        _, r = _read(env, start="10:00", end="10:30", t="15:05")
        _, f = env.call("POST", f"/v1/requests/{r['request_id']}/close", "tok-binh", {"now": iso(DAY, "15:06")})
        res[name] = (st, len(f["records"]))
    a, b = res.values()
    return a == (201, 30) and b == (201, 0), f"grant for 10:00-10:30 (atHome {{true}}, phi1 forbids): {res}"


def s13(client="core"):
    env = make_env(client=client)
    sk = _key(env)
    _, r = _read(env)
    rid = r["request_id"]
    _, tk = env.call("POST", "/v1/admin/tickets", "tok-admin", {"request_id": rid, "now": iso(DAY, "15:06")})
    art = _artifact(2, utc(DAY, "15:07"), PHI1_CEDAR + _window_cedar(720, 780),
                    _phi1_rules() + (_window_forbid("policy2", 720, 780),), env.world.schema)
    env.call("POST", "/v1/owner/policy", "tok-an", {"artifact": art.model_dump(mode="json", by_alias=True)})
    g = _grant(sk, "g-1", "n-1", "10:45", "11:10", utc(DAY, "16:00"))
    st, out = env.call("POST", f"/v1/owner/tickets/{tk['ticket_id']}/answer", "tok-an",
                       {"answer": "release_part", "grant": g, "now": iso(DAY, "15:10")})
    _, mine = env.call("GET", "/v1/owner/tickets", "tok-an", {})
    ok = st == 409 and out.get("error") == "STALE_TICKET" and any(
        t["ticket_id"] == out.get("new_ticket") for t in mine["tickets"])
    return ok, f"answer -> {st} {out}; open tickets now {[t['ticket_id'] for t in mine['tickets']]}"


def run_all(client: str = "core") -> list[dict]:
    rows = []

    def add(sid, fn):
        try:
            ok, ev = fn(client)
        except Exception as e:  # noqa: BLE001 - a crash is a failed case, reported with its error
            ok, ev = False, f"ERROR {type(e).__name__}: {e}"
        rows.append({"id": sid, "title": TITLES[sid], "passed": bool(ok), "client": client, "evidence": ev})

    for sid, fn in (("S1", s1), ("S2", s2), ("S3", s3), ("S4", s4), ("S5", s5), ("S6", s6), ("S7", s7),
                    ("S8", s8)):
        add(sid, fn)
    try:
        r9, r10 = s9_s10(client)
    except Exception as e:  # noqa: BLE001
        r9 = r10 = (False, f"ERROR {type(e).__name__}: {e}")
    rows.append({"id": "S9", "title": TITLES["S9"], "passed": bool(r9[0]), "client": client, "evidence": r9[1]})
    rows.append({"id": "S10", "title": TITLES["S10"], "passed": bool(r10[0]), "client": client, "evidence": r10[1]})
    for sid, fn in (("S11", s11), ("S12", s12), ("S13", s13)):
        add(sid, fn)
    return rows


__all__ = ["run_all", "TITLES", "make_env"]
