"""M8 context: context providers and the evidence assembler sigma_{q,r} (spec 05 §M8).

For one request:
1. access-scope attributes (`role`, `accessMinute`) once, at t_access;
2. attested record-scope attributes from machine sources:
     dayType  once per (owner, local day)        (hr_calendar)
     onCall   once per roster segment            (roster; a duty interval or the gap between two)
     minute   from M1 (clock, never fails)
   Each query is tried 1 + `retries` times (sources.yaml); if it still fails the set is the
   full domain with provenance "none" and status "timeout" / "unavailable";
3. estimated attributes: the effective set stored by M7 (frozen set AND accepted refinements);
4. acceptance: a provenance outside `accept` gives the full domain, "none";
5. time to live: `expire()` turns a value older than ttl_s into the full domain, "none" (S6);
6. cache per request only.

Values kept by M7 for an attested attribute (testimony from M14, late attested values) are
intersected with the provider's set. An empty intersection marks the record conflicted
(the PDP redacts it), as for estimated attributes (Assumption 3).

The providers are queried AT t_access: that is when M8 runs, and when an outage bites.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional, Protocol, Sequence, Union

from cpsedge.contracts import EvidenceItem, Record, Request
from cpsedge.timecore import Interval, to_local


class Enterprise(Protocol):
    """What M8 needs from M4 (EnterpriseSim implements it)."""

    def zone(self, owner: str) -> str: ...
    def hr_calendar(self, owner: str, date_local) -> str: ...
    def roster(self, owner: str) -> list[Interval]: ...
    def provider_status(self, provider: str, t_utc: datetime, *, owner: Optional[str] = None,
                        attempt: int = 0, key: str = "") -> str: ...


class StoredLike(Protocol):
    record_id: str
    t_utc: datetime
    evidence: dict
    conflicted: bool
    suppressed: bool


@dataclass
class AssembledRecord:
    record_id: str
    t_utc: datetime
    items: dict[str, EvidenceItem]
    conflicted: bool = False                 # stored conflict, or provider vs stored value disagree
    p_hat: dict[str, dict[str, float]] = field(default_factory=dict)

    def sigma(self) -> dict[str, list]:
        return {a: list(it.set_) for a, it in self.items.items()}


@dataclass
class AssembleStats:
    queries: dict[str, int] = field(default_factory=dict)      # provider -> queries (attempts included)
    failed: dict[str, int] = field(default_factory=dict)       # provider -> queries that ended without a value

    def add(self, provider: str, attempts: int, ok: bool) -> None:
        self.queries[provider] = self.queries.get(provider, 0) + attempts
        if not ok:
            self.failed[provider] = self.failed.get(provider, 0) + 1


REFRESH_ARMS_PREFIX = "REFRESH"


class ContextAssembler:
    """Assembles sigma_{q,r} for the records of one request.

    `values` maps a machine source name to a function (owner, req, t_record) -> value.
    The defaults cover the sources of schema/sources.yaml.
    """

    def __init__(self, enterprise: Enterprise, schema, sources,
                 values: Optional[dict[str, Callable[[str, Request, Optional[datetime]], Any]]] = None):
        sources.check_against(schema)
        self.ent = enterprise
        self.schema = schema
        self.sources = sources
        self.values = {
            "hr_calendar": lambda owner, req, t: enterprise.hr_calendar(owner, to_local(t, enterprise.zone(owner)).date),
            "roster": lambda owner, req, t: _on_call(enterprise.roster(owner), t),
            "idp": lambda owner, req, t: list(req.consumer.roles),
            "clock": self._clock_value,
            **(values or {}),
        }
        self.stats = AssembleStats()
        self.refresh: dict = {}       # arm -> RefreshEvidence (M6.6), only for the REFRESH-* baselines

    # ------------------------------------------------------------------ helpers
    def full(self, attr: str) -> list:
        return _full(self.schema, attr)

    def none_item(self, attr: str, scope: str, source: Optional[str] = None, status: Optional[str] = None,
                  fetched: Optional[datetime] = None, ttl: Optional[int] = None) -> EvidenceItem:
        d = {"attr": attr, "scope": scope, "set": self.full(attr), "provenance": "none",
             "source": source, "status": status, "fetched_utc": fetched, "ttl_s": ttl}
        return EvidenceItem.model_validate({k: v for k, v in d.items() if v is not None})

    def _clock_value(self, owner: str, req: Request, t: Optional[datetime]):
        zone = self.ent.zone(owner)
        return to_local(req.t_access if t is None else t, zone).minute

    def _fetch(self, attr: str, scope: str, owner: str, req: Request, t_record: Optional[datetime],
               key: str) -> EvidenceItem:
        """Machine sources by cost; each tried 1 + retries times at t_access."""
        cfg = self.sources.for_attr(attr)
        machine = cfg.machine_sources()
        if not machine or not cfg.accepts("attested"):
            return self.none_item(attr, scope)
        last_src, last_status = machine[-1], "unavailable"
        for src in machine:
            for attempt in range(1 + src.retries):
                st = self.ent.provider_status(src.name, req.t_access, owner=owner, attempt=attempt, key=key)
                if st == "ok":
                    self.stats.add(src.name, attempt + 1, True)
                    v = self.values[src.name](owner, req, t_record)
                    vals = v if isinstance(v, list) else [v]
                    return EvidenceItem.model_validate({
                        "attr": attr, "scope": scope, "set": vals, "provenance": "attested", "source": src.name,
                        "status": "ok", "fetched_utc": req.t_access, "ttl_s": src.ttl_s})
                last_status = st
            self.stats.add(src.name, 1 + src.retries, False)
            last_src = src
        return self.none_item(attr, scope, last_src.name, last_status, req.t_access, last_src.ttl_s)

    # ------------------------------------------------------------------ access scope
    def access_evidence(self, req: Request) -> dict[str, EvidenceItem]:
        out = {}
        for attr, spec in self.schema.attributes.items():
            if spec.scope == "access":
                out[attr] = self._fetch(attr, "access", req.owner, req, None, key=f"access:{req.request_id}")
        return out

    # ------------------------------------------------------------------ record scope
    def assemble_records(self, req: Request, records: Sequence[Union[StoredLike, tuple[Record, dict]]],
                         arm: str = "FROZEN") -> list[AssembledRecord]:
        refresh = None
        if arm.upper().startswith(REFRESH_ARMS_PREFIX):
            refresh = (self.refresh or {}).get(arm.upper())
            if refresh is None:
                raise NotImplementedError(f"{arm} needs a RefreshEvidence (M6.6): set assembler.refresh[{arm!r}]")
        owner, zone = req.owner, self.ent.zone(req.owner)
        cache: dict[tuple[str, str], EvidenceItem] = {}
        roster = self.ent.roster(owner)
        starts = [i.start for i in roster]
        out: list[AssembledRecord] = []
        for rec in records:
            rid, t, stored, conflicted, p_hat = _unpack(rec)
            if rid is None:
                continue                                    # suppressed at the source: nothing to release
            local = to_local(t, zone)
            items: dict[str, EvidenceItem] = {}
            for attr, spec in self.schema.attributes.items():
                if spec.scope != "record":
                    continue
                cfg = self.sources.for_attr(attr)
                if spec.estimated and refresh is not None and attr == refresh.attr:
                    if refresh.mode == "pin" and refresh.pin_boundary(t)[1] > req.t_access.timestamp():
                        # E05: the pinned boundary has not come yet -> the stored (frozen) set, logged as pin-frozen
                        item = stored.get(attr)
                        if item is None or not cfg.accepts(item.provenance):
                            item = self.none_item(attr, "record")
                        else:
                            item = _as_record_item(attr, item)
                        items[attr] = item
                        if refresh.log is not None:
                            refresh.log.append({"record_id": rid,
                                                "t_access": req.t_access.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                "state_id": "pin-frozen", "set": [bool(v) for v in item.set_]})
                        continue
                    vals = refresh.evidence(p_hat, req.t_access, req.request_id, rid, t_record=t)
                    items[attr] = self.none_item(attr, "record") if vals is None else EvidenceItem.model_validate(
                        {"attr": attr, "scope": "record", "set": vals, "provenance": "estimated",
                         "source": "refresh"})
                    continue
                if spec.estimated:
                    item = stored.get(attr)
                    if item is None or not cfg.accepts(item.provenance):
                        item = self.none_item(attr, "record")
                    else:
                        item = _as_record_item(attr, item)
                    items[attr] = item
                    continue
                if attr == "minute":
                    items[attr] = EvidenceItem.model_validate({"attr": attr, "scope": "record", "set": [local.minute],
                                                               "provenance": "attested", "source": "clock",
                                                               "status": "ok"})
                    continue
                qkey = _query_key(attr, local, t, starts)
                ck = (attr, qkey)
                if ck not in cache:
                    cache[ck] = self._fetch(attr, "record", owner, req, t, key=qkey)
                item = cache[ck]
                kept = stored.get(attr)
                if kept is not None and cfg.accepts(kept.provenance):
                    inter = [v for v in item.set_ if v in list(kept.set_)]
                    if not inter:
                        conflicted = True
                    else:
                        prov = item.provenance if item.provenance != "none" else kept.provenance
                        item = item.model_copy(update={"set_": inter, "provenance": prov})
                items[attr] = item
            out.append(AssembledRecord(rid, t, items, conflicted, p_hat))
        return out

    def assemble(self, req: Request, records: Sequence[Union[StoredLike, tuple[Record, dict]]],
                 arm: str = "FROZEN") -> list[dict[str, EvidenceItem]]:
        """Spec 05 §M8 interface: one dict attr -> EvidenceItem per record."""
        return [a.items for a in self.assemble_records(req, records, arm)]


# --------------------------------------------------------------------------
def expire(item: EvidenceItem, now: datetime, schema) -> EvidenceItem:
    """S6: a value older than its ttl_s becomes the full domain with provenance "none"."""
    if item.fetched_utc is None or item.ttl_s is None or item.provenance == "none":
        return item
    if now - item.fetched_utc > timedelta(seconds=item.ttl_s):
        return item.model_copy(update={"set_": _full(schema, item.attr), "provenance": "none"})
    return item


def _full(schema, attr: str) -> list:
    spec = schema.spec(attr)
    if spec.type == "int":
        lo, hi = spec.domain
        return list(range(lo, hi + 1))
    return schema.full_domain(attr)


def _on_call(roster: list[Interval], t: datetime) -> bool:
    return any(t in i for i in roster)


def _query_key(attr: str, local, t: datetime, starts: list[datetime]) -> str:
    if attr == "dayType":
        return f"day:{local.date.isoformat()}"
    if attr == "onCall":
        return f"roster:{bisect.bisect_right(starts, t)}"   # segment index: duty interval or gap
    return f"rec:{t.isoformat()}"


def _as_record_item(attr: str, item: EvidenceItem) -> EvidenceItem:
    upd = {}
    if item.attr is None:
        upd["attr"] = attr
    if item.scope is None:
        upd["scope"] = "record"
    return item.model_copy(update=upd) if upd else item


def _unpack(rec) -> tuple:
    """(record_id, t_utc, stored evidence, conflicted, p_hat); record_id None if suppressed."""
    if isinstance(rec, tuple):
        r, anns = rec
        return r.record_id, r.t_utc, dict(anns or {}), False, {}
    if getattr(rec, "suppressed", False):
        return None, rec.t_utc, {}, False, {}
    return rec.record_id, rec.t_utc, dict(rec.evidence), bool(rec.conflicted), dict(getattr(rec, "p_hat", {}) or {})


__all__ = ["Enterprise", "ContextAssembler", "AssembledRecord", "AssembleStats", "expire"]
