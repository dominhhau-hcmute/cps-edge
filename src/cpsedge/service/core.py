"""Service mode (spec 01 §"dịch vụ", spec 06 §M15 API, RQ6): the PEP behind tokens.

The core is framework-free: `ServiceCore.handle(method, path, token, body)` -> (status, json). `app.py` puts it
behind FastAPI (OpenAPI = the route list of S2); tests and the latency driver can also call `handle` directly.

Principals come ONLY from the token (never from the body):
  consumer  {"id": "binh", "roles": ["supervisor"]}   read / poll / close its own requests
  owner     {"id": "an"}                               grants, policy versions, answers to tickets (own data only)
  admin                                                issue tickets (M14 stand-in), audit verify, route list
Records are reached only through POST /v1/read -> PEP (M15) -> PDP (M13) -> record store opened with role "pdp".

Clock: production uses the wall clock. With `clock="request"` (tests, latency driver, S1-S13) the body may carry
`t_access` / `now` so a run replays exactly; this switch is set by whoever builds the service, not by a caller.
"""
from __future__ import annotations

import itertools
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from cpsedge.timecore import format_utc, parse_utc


@dataclass
class Principal:
    kind: str                         # consumer | owner | admin
    id: str = ""
    roles: list = field(default_factory=list)


@dataclass
class Ticket:
    ticket_id: str
    request_id: str
    owner: str
    policy_version: str               # owner's latest version when the ticket was issued
    issued_utc: datetime
    open: bool = True


class HttpError(Exception):
    def __init__(self, status: int, code: str, detail: str = ""):
        super().__init__(f"{status} {code} {detail}")
        self.status, self.code, self.detail = status, code, detail


ROUTES = [  # (method, path pattern, handler name, who)
    ("POST", "/v1/read", "read", "consumer"),
    ("POST", "/v1/requests/{rid}/poll", "poll", "consumer"),
    ("POST", "/v1/requests/{rid}/close", "close", "consumer"),
    ("POST", "/v1/owner/grants", "add_grant", "owner"),
    ("POST", "/v1/owner/grants/{gid}/revoke", "revoke_grant", "owner"),
    ("POST", "/v1/owner/policy", "add_policy", "owner"),
    ("GET", "/v1/owner/tickets", "my_tickets", "owner"),
    ("POST", "/v1/owner/tickets/{tid}/answer", "answer_ticket", "owner"),
    ("POST", "/v1/admin/tickets", "issue_ticket", "admin"),
    ("GET", "/v1/admin/audit/verify", "audit_verify", "admin"),
    ("GET", "/v1/routes", "routes", "any"),
]
RECORD_ROUTES = {"read", "poll", "close"}          # the only handlers that may return records (S2)


def _pattern(p: str) -> re.Pattern:
    return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", p) + "$")


_COMPILED = [(m, _pattern(p), h, who, p) for m, p, h, who in ROUTES]


class ServiceCore:
    def __init__(self, world, *, arm: str = "FROZEN", tokens: Optional[dict] = None, clock: str = "wall",
                 audit=None, wallet=None, gap=None, veto_q_hat: Optional[dict] = None, cache: bool = True):
        from cpsedge.pep import PEP, GapShaping, MemorySink

        self.world = world
        self.arm = arm
        self.tokens: dict[str, Principal] = dict(tokens or {})
        self.clock = clock
        self.audit = audit
        self.wallet = wallet
        self.sink = MemorySink()
        self.pep = PEP(world.records.as_role("pdp"), world.assembler, world.policies, world.schema, arm=arm,
                       gap=gap or GapShaping(), sink=self.sink, decide_kw={"measure_latency": True},
                       audit=audit, cache=cache)
        self.veto_ms: list[float] = []
        if arm == "FRESH-VETO":
            self.set_calibration(veto_q_hat or {"atHome": {"true": 0.93, "false": 0.80}}, "cal-0")
        self.owner_of_request: dict[str, tuple[str, str]] = {}     # request_id -> (consumer, owner)
        self.tickets: dict[str, Ticket] = {}
        self._ids = itertools.count(1)
        self.log: list[dict] = []
        self._lock = threading.Lock()          # one request at a time: PEP state and SQLite handles are shared

    # ------------------------------------------------------------------ setup helpers
    def add_token(self, token: str, kind: str, id_: str = "", roles=()) -> None:
        self.tokens[token] = Principal(kind, id_, list(roles))

    def set_calibration(self, q_hat: dict, state_id: str) -> None:
        """FRESH-VETO: a new calibration state (recalibration); the veto is timed (veto_ms)."""
        from cpsedge.pdp.veto import veto_from_scores

        inner = veto_from_scores(self.world.schema, q_hat)

        def timed(rec):
            t0 = time.perf_counter()
            try:
                return inner(rec)
            finally:
                self.veto_ms.append((time.perf_counter() - t0) * 1000)

        self.pep.decide_kw["veto_sets"] = timed
        self.pep.calibration_state_id = state_id

    def _now(self, body: dict, key: str = "now") -> datetime:
        if self.clock == "request" and body.get(key):
            return parse_utc(body[key])
        return datetime.now(timezone.utc).replace(microsecond=0)

    # ------------------------------------------------------------------ dispatch
    def route_list(self) -> list[dict]:
        return [{"method": m, "path": p, "who": who} for m, _, _, who, p in _COMPILED]

    def handle(self, method: str, path: str, token: Optional[str], body: Optional[dict] = None) -> tuple[int, dict]:
        with self._lock:
            return self._handle(method, path, token, body)

    def _handle(self, method: str, path: str, token: Optional[str], body: Optional[dict] = None) -> tuple[int, dict]:
        body = body or {}
        for m, rx, h, who, _ in _COMPILED:
            mt = rx.match(path)
            if mt and m == method.upper():
                break
        else:
            return 404, {"error": "NOT_FOUND"}
        pr = self.tokens.get(token or "")
        if pr is None:
            return 401, {"error": "UNAUTHENTICATED"}
        if who != "any" and pr.kind != who:
            return 403, {"error": "FORBIDDEN", "detail": f"{pr.kind} token on a {who} route"}
        t0 = time.perf_counter()
        try:
            status, out = getattr(self, "_" + h)(pr, body, **mt.groupdict())
        except HttpError as e:
            status, out = e.status, {"error": e.code, "detail": e.detail}
        self.log.append({"method": method, "path": path, "who": pr.kind, "status": status,
                         "ms": (time.perf_counter() - t0) * 1000})
        return status, out

    # ------------------------------------------------------------------ consumer
    def _read(self, pr: Principal, body: dict) -> tuple[int, dict]:
        from cpsedge.contracts import Request

        try:
            rid = "q-" + uuid.uuid4().hex[:12]
            req = Request.model_validate({
                "request_id": rid, "consumer": {"id": pr.id, "roles": pr.roles}, "action": "read",
                "owner": body["owner"], "stream": body.get("stream", "location"),
                "interval": {"from": body["from"], "to": body["to"]},
                "t_access": format_utc(self._now(body, "t_access"))})
        except Exception as e:  # noqa: BLE001 - pydantic / KeyError: a malformed request
            raise HttpError(422, "BAD_REQUEST", str(e)[:200])
        resp = self.pep.read(req)
        self.owner_of_request[rid] = (pr.id, req.owner)
        return 200, self._resp(resp)

    def _mine(self, pr: Principal, rid: str) -> None:
        who = self.owner_of_request.get(rid)
        if who is None or who[0] != pr.id:
            raise HttpError(404, "UNKNOWN_REQUEST", rid)

    def _poll(self, pr: Principal, body: dict, rid: str) -> tuple[int, dict]:
        self._mine(pr, rid)
        return 200, self._resp(self.pep.poll(rid, self._now(body)))

    def _close(self, pr: Principal, body: dict, rid: str) -> tuple[int, dict]:
        self._mine(pr, rid)
        self.pep.close(rid, self._now(body))
        return 200, self._resp(self.pep.response(rid))

    @staticmethod
    def _resp(r) -> dict:
        return r.model_dump(mode="json", by_alias=True)

    # ------------------------------------------------------------------ owner
    def _add_grant(self, pr: Principal, body: dict) -> tuple[int, dict]:
        from cpsedge.contracts import Grant

        try:
            g = Grant.model_validate(body["grant"])
        except Exception as e:  # noqa: BLE001
            raise HttpError(422, "BAD_GRANT", str(e)[:200])
        if g.owner != pr.id:
            raise HttpError(403, "NOT_YOUR_DATA", g.owner)
        res = self.world.policies.add_grant(g, now=self._now(body), owner=pr.id)
        code = 201 if res.accepted else (409 if res.status == "REPLAY" else 410 if res.status == "EXPIRED" else 422)
        return code, {"status": res.status, "grant_id": res.grant_id, "detail": res.detail}

    def _revoke_grant(self, pr: Principal, body: dict, gid: str) -> tuple[int, dict]:
        try:
            ok = self.world.policies.revoke(gid, now=self._now(body))
        except Exception as e:  # noqa: BLE001
            raise HttpError(404, "UNKNOWN_GRANT", str(e)[:200])
        return 200, {"revoked": ok}

    def _add_policy(self, pr: Principal, body: dict) -> tuple[int, dict]:
        from cpsedge.contracts import PolicyArtifact

        try:
            art = PolicyArtifact.model_validate(body["artifact"])
        except Exception as e:  # noqa: BLE001
            raise HttpError(422, "BAD_POLICY", str(e)[:200])
        if art.owner != pr.id:
            raise HttpError(403, "NOT_YOUR_DATA", art.owner)
        ch = self.world.policies.add_version(pr.id, art)
        return 201, {"policy_id": art.policy_id, "change": getattr(ch, "kind", str(ch))}

    def _my_tickets(self, pr: Principal, body: dict) -> tuple[int, dict]:
        return 200, {"tickets": [{"ticket_id": t.ticket_id, "request_id": t.request_id,
                                  "issued_utc": format_utc(t.issued_utc)}
                                 for t in self.tickets.values() if t.owner == pr.id and t.open]}

    def _latest(self, owner: str) -> str:
        v = self.world.policies.latest(owner)
        return v.label if hasattr(v, "label") else str(getattr(v, "policy_id", v))

    def _new_ticket(self, request_id: str, owner: str, now: datetime) -> Ticket:
        t = Ticket(f"tk-{next(self._ids)}", request_id, owner, self._latest(owner), now)
        self.tickets[t.ticket_id] = t
        return t

    def _answer_ticket(self, pr: Principal, body: dict, tid: str) -> tuple[int, dict]:
        """release_part (signed grant) / testimony {set, record_ids} / keep_hidden. A ticket issued before the
        owner's policy changed is STALE (S13): 409 and a new ticket (the owner is asked again)."""
        tk = self.tickets.get(tid)
        if tk is None or tk.owner != pr.id or not tk.open:
            raise HttpError(404, "UNKNOWN_TICKET", tid)
        now = self._now(body)
        ans = body.get("answer")
        if ans == "release_part" and self._latest(pr.id) != tk.policy_version:
            tk.open = False
            new = self._new_ticket(tk.request_id, pr.id, now)
            return 409, {"error": "STALE_TICKET", "new_ticket": new.ticket_id}
        if ans == "release_part":
            st, out = self._add_grant(pr, {"grant": body.get("grant"), "now": body.get("now")})
            if st != 201:
                return st, out
        elif ans == "testimony":
            acq = self.world.records.as_role("acquisition")
            ids = [r for r in body.get("record_ids", []) if r in self.pep._state(tk.request_id).pending]
            acq.refine(ids, body.get("attr", "atHome"), body["set"], "testimony", "owner", ts=now)
        elif ans != "keep_hidden":
            raise HttpError(422, "BAD_ANSWER", str(ans))
        tk.open = False
        if ans != "keep_hidden":
            self.pep.resolve(tk.request_id, now, prompts=1)
        return 200, {"ticket_id": tid, "answer": ans}

    # ------------------------------------------------------------------ admin
    def _issue_ticket(self, pr: Principal, body: dict) -> tuple[int, dict]:
        rid = body.get("request_id", "")
        if rid not in self.owner_of_request:
            raise HttpError(404, "UNKNOWN_REQUEST", rid)
        t = self._new_ticket(rid, self.owner_of_request[rid][1], self._now(body))
        return 201, {"ticket_id": t.ticket_id, "policy_version": t.policy_version}

    def _audit_verify(self, pr: Principal, body: dict) -> tuple[int, dict]:
        if self.audit is None:
            raise HttpError(404, "NO_AUDIT_LOG")
        receipts = self.wallet.all() if self.wallet is not None else []
        rep = self.audit.verify(receipts)
        return 200, {"ok": rep.ok, "n_entries": rep.n_entries, "problems": sorted(rep.kinds())}

    def _routes(self, pr: Principal, body: dict) -> tuple[int, dict]:
        return 200, {"routes": self.route_list()}

    # ------------------------------------------------------------------ measurement
    def last_stats(self) -> dict:
        """Stats of the newest decision (latency_us, solver_timeouts, vetoes, records ...)."""
        return dict(self.sink.release[-1].get("stats", {})) if self.sink.release else {}


__all__ = ["ServiceCore", "Principal", "Ticket", "HttpError", "ROUTES", "RECORD_ROUTES"]
_ = (timedelta, Callable)
