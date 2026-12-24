"""M14 evidence_acq: machine evidence first, then ONE question to the owner (spec 06 §M14, Algorithm S1).

For one request already read by the PEP:
  1. (COST) every withhold segment whose deciding sets include one fillable from MACHINE sources
     (sources.yaml) is retried: the PEP is polled again after 60 s, 120 s, ... (exponential backoff,
     at most `retries` of the source), so the providers are queried again at a later time;
  2. the segments still withheld go into ONE AskTicket (C8) with the request's policy versions and
     evidence snapshot; each item asks the owner-answerable deciding set of least cost;
  3. the answer:
       testimony    -> M7 refine (intersection with the frozen set; empty -> conflicted, redacted),
                       then re-evaluation under the CURRENT policy (PEP.resolve);
       release_part -> if the ticket's policy version is still current: the signed grant goes to M12
                       (it may beat the owner's own policy, never M); otherwise STALE_TICKET and a new
                       ticket is issued (the owner is asked again);
       keep_hidden  -> ticket closed;
     no answer within theta (default 3600 s) -> ticket closed, segments stay hidden;
  4. at most `budget_per_day` tickets per owner and local day; further tickets wait for the next daily
     digest (08:00 local of the next day).
Strategies: ALL (ask every unknown attribute the owner can answer, no machine step), MIN (smallest
deciding set, owner only), COST (this algorithm).
Each withhold segment of the first response gives one line of raw/acquisition.jsonl.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional, Sequence

from cpsedge.contracts import Answer, AskTicket
from cpsedge.contracts.records import record_id_of
from cpsedge.enterprise_sim.schedule import local_instant
from cpsedge.timecore import format_utc, to_local

UTC = timezone.utc
INF = float("inf")
Strategy = Literal["ALL", "MIN", "COST"]
STRATEGIES = ("ALL", "MIN", "COST")


@dataclass
class AcqConfig:
    strategy: Strategy = "COST"
    theta_s: int = 3600
    budget_per_day: Optional[int] = None          # B_max (None = unlimited)
    digest_minute: int = 480                      # 08:00 local
    backoff_s: int = 60
    max_reasks: int = 3                           # STALE_TICKET re-asks per request
    issue_delay_s: int = 10                       # ticket issued this long after the last PEP response

    def __post_init__(self):
        if self.strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {STRATEGIES}")


@dataclass
class AcqResult:
    request_id: str
    rows: list[dict]
    tickets: list[AskTicket]
    answers: list[Optional[Answer]]
    prompts: int
    stale: int
    machine_polls: int
    t_end: datetime


class Acquirer:
    """Resolve withheld segments of requests read by `pep`.

    owners: {owner: SimulatedOwner (or a real app adapter with .answer(ticket))}
    records_acq: the RecordStore with role "acquisition" (refine)."""

    def __init__(self, pep, owners: dict, records_acq, policies, sources, cfg: AcqConfig = AcqConfig(),
                 zone_of=None):
        self.pep = pep
        self.owners = owners
        self.records = records_acq
        self.policies = policies
        self.sources = sources
        self.cfg = cfg
        self.zone_of = zone_of or (lambda owner: pep.assembler.ent.zone(owner))
        self.issued_per_day: dict[tuple[str, Any], int] = {}
        self.digests: set[tuple[str, Any]] = set()
        self.log: list[dict] = []
        self._n = 0

    # ------------------------------------------------------------------ costs
    def machine_cost(self, attr: str) -> float:
        ms = self.sources.for_attr(attr).machine_sources()
        return ms[0].cost if ms else INF

    def owner_cost(self, attr: str) -> float:
        cfg = self.sources.for_attr(attr)
        if not cfg.accepts("testimony"):
            return INF
        os_ = [s.cost for s in cfg.sources if s.kind == "owner"]
        return min(os_) if os_ else INF

    def _set_cost(self, attrs: Sequence[str], f) -> float:
        return sum(f(a) for a in attrs)

    def machine_retries(self, attrs: Sequence[str]) -> int:
        return max((self.sources.for_attr(a).machine_sources()[0].retries for a in attrs
                    if self.sources.for_attr(a).machine_sources()), default=0)

    @staticmethod
    def deciding_sets(seg) -> list[list[str]]:
        """Deciding sets of a withhold segment. Evaluators without them (KLEENE, Cedar arms) report only
        the unknown attributes: then the whole unknown set is the one (sufficient) set."""
        if seg.deciding_sets:
            return [list(d) for d in seg.deciding_sets]
        return [sorted(seg.unknown)] if seg.unknown else []

    def ask_for(self, seg) -> Optional[list[str]]:
        """Attributes asked to the owner for one withhold segment, by strategy (None: nothing askable)."""
        sets = self.deciding_sets(seg)
        if self.cfg.strategy == "ALL":
            attrs = [a for a in (seg.unknown or sorted({a for d in sets for a in d})) if self.owner_cost(a) < INF]
            return sorted(attrs) or None
        ok = [d for d in sets if self._set_cost(d, self.owner_cost) < INF]
        if not ok:
            return None
        if self.cfg.strategy == "MIN":
            return sorted(min(ok, key=lambda d: (len(d), self._set_cost(d, self.owner_cost), sorted(d))))
        return sorted(min(ok, key=lambda d: (self._set_cost(d, self.owner_cost), len(d), sorted(d))))

    # ------------------------------------------------------------------ main loop
    def handle(self, request_id: str) -> AcqResult:
        st = self.pep._state(request_id)
        req = st.req
        t = req.t_access
        initial = list(st.segments)
        seg_info = [{"seg": s, "ids": self._ids(st, s), "machine_tried": [], "resolved_by": None,
                     "prompt_id": None, "t_resolved": None, "deciding_set": None} for s in initial]
        polls = 0
        # 1. machine evidence (COST only)
        if self.cfg.strategy == "COST" and st.pending:
            fillable = [i for i in seg_info if any(self._set_cost(d, self.machine_cost) < INF
                                                   for d in self.deciding_sets(i["seg"]))]
            if fillable:
                sets = [min((d for d in self.deciding_sets(i["seg"]) if self._set_cost(d, self.machine_cost) < INF),
                            key=lambda d: self._set_cost(d, self.machine_cost)) for i in fillable]
                for i, d in zip(fillable, sets):
                    i["deciding_set"] = sorted(d)
                    i["machine_tried"] = sorted({self.sources.for_attr(a).machine_sources()[0].name for a in d})
                n_retry = max(self.machine_retries(d) for d in sets)
                for k in range(n_retry):
                    t = t + timedelta(seconds=self.cfg.backoff_s * 2 ** k)
                    self.pep.poll(request_id, t)
                    polls += 1
                    self._mark(st, seg_info, "machine", t, only=fillable)
                    if not any(i["ids"] & st.pending for i in fillable):
                        break
        # 2-3. one ticket for what is still withheld; re-ask on STALE_TICKET
        tickets: list[AskTicket] = []
        answers: list[Optional[Answer]] = []
        stale = 0
        prompts = 0
        while st.pending and len(tickets) <= self.cfg.max_reasks:
            items, open_infos = self._items(st, seg_info)
            if not items:
                break
            t_issue, digest = self._issue_time(req.owner, t + timedelta(seconds=self.cfg.issue_delay_s))
            tk = self._ticket(st, items, t_issue)
            tickets.append(tk)
            dkey = (req.owner, to_local(t_issue, self.zone_of(req.owner)).date)
            if not digest or dkey not in self.digests:
                prompts += 1                                   # a digest is one prompt for all it gathers
                if digest:
                    self.digests.add(dkey)
            for i in open_infos:
                i["prompt_id"] = tk.ticket_id
            ans = self.owners[req.owner].answer(tk)
            answers.append(ans)
            if ans is None:
                t = t_issue + timedelta(seconds=tk.timeout_s)
                self._close_infos(open_infos, "timeout", t)
                break
            t = ans.answered_utc
            if ans.answer == "keep_hidden":
                self._close_infos(open_infos, "keep_hidden", t)
                break
            if ans.answer == "release_part":
                if not self._current(tk, t):
                    stale += 1
                    self._event(req, tk, "STALE_TICKET", t)
                    continue                                      # ask again with the current versions
                res = self.policies.add_grant(ans.grant, now=t, owner=req.owner)
                self._event(req, tk, f"grant:{res.status}", t)
                self.pep.resolve(request_id, t, prompts=1)
                self._mark(st, seg_info, "owner_grant", t, only=open_infos)
                break
            self._testimony(req, ans)
            self.pep.resolve(request_id, t, prompts=1)
            self._mark(st, seg_info, "owner_testimony", t, only=open_infos)
            break
        for i in seg_info:
            if i["resolved_by"] is None:
                i["resolved_by"] = "unresolved" if i["ids"] & st.pending else "machine"
        rows = [self._row(st, i) for i in seg_info]
        self.log.extend(rows)
        return AcqResult(request_id, rows, tickets, answers, prompts, stale, polls, t)

    # ------------------------------------------------------------------ helpers
    def _ids(self, st, seg) -> set[str]:
        return {rid for rid, (tt, _) in st.payload.items() if seg.from_ <= tt < seg.to}

    def _items(self, st, seg_info) -> tuple[list[dict], list[dict]]:
        items, infos = [], []
        for i in seg_info:
            if not (i["ids"] & st.pending) or i["resolved_by"] in ("keep_hidden", "timeout"):
                continue
            seg = next((s for s in st.segments if s.from_ < i["seg"].to and i["seg"].from_ < s.to), i["seg"])
            ask = self.ask_for(seg)
            if not ask:
                continue
            i["deciding_set"] = ask
            infos.append(i)
            a, b = i["seg"].from_, i["seg"].to
            items.append({"segment": {"from": format_utc(a), "to": format_utc(b)}, "ask": ask,
                          "text": self._text(st.req, a, b, ask)})
        return items, infos

    def _text(self, req, a, b, ask) -> str:
        z = self.zone_of(req.owner)
        la, lb = to_local(a, z).minute, to_local(b - timedelta(minutes=1), z).minute
        hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
        return f"For {hm(la)}-{hm(lb)} we could not tell: {', '.join(ask)}."

    def _ticket(self, st, items, t_issue) -> AskTicket:
        self._n += 1
        req = st.req
        tid = "t-" + "".join(c for c in f"{req.request_id}x{self._n}" if c.isalnum())
        return AskTicket.model_validate({
            "ticket_id": tid, "request_id": req.request_id, "owner": req.owner, "consumer": req.consumer.id,
            "policy_versions": self._versions_now(req.owner, t_issue, st) or ["unknown"],
            "evidence_snapshot": st.evidence_snapshot or "snap-none", "issued_utc": format_utc(t_issue),
            "items": items, "options": ["keep_hidden", "release_part", "testimony"], "timeout_s": self.cfg.theta_s})

    def _versions_now(self, owner: str, t: datetime, st) -> list[str]:
        try:
            return [self.policies.timeline(owner).access_version(t).label]
        except Exception:
            return list(st.policy_versions)

    def _current(self, tk: AskTicket, t: datetime) -> bool:
        try:
            return self.policies.timeline(tk.owner).access_version(t).label in tk.policy_versions
        except Exception:
            return False

    def _issue_time(self, owner: str, t: datetime) -> tuple[datetime, bool]:
        """Respect B_max per local day. When the day's budget is used up, the items wait for the next
        daily digest (08:00 local of the next day): ONE prompt per owner and digest, whatever the number
        of requests it gathers, and it does not use the next day's budget. Returns (time, is_digest)."""
        z = self.zone_of(owner)
        day = to_local(t, z).date
        n = self.issued_per_day.get((owner, day), 0)
        if self.cfg.budget_per_day is None or n < self.cfg.budget_per_day:
            self.issued_per_day[(owner, day)] = n + 1
            return t, False
        return local_instant(day + timedelta(days=1), self.cfg.digest_minute, z), True

    def _testimony(self, req, ans: Answer) -> None:
        acq = self.records
        for it in ans.testimony or []:
            ids, t = [], it.from_
            while t < it.to:
                ids.append(record_id_of(req.owner, req.stream, t))
                t += timedelta(minutes=1)
            acq.refine(ids, it.attr, list(it.set_), "testimony", "owner")

    def _mark(self, st, seg_info, how: str, t: datetime, only=None) -> None:
        for i in (only if only is not None else seg_info):
            if i["resolved_by"] is None and not (i["ids"] & st.pending):
                i["resolved_by"], i["t_resolved"] = how, t

    def _close_infos(self, infos, how: str, t: datetime) -> None:
        for i in infos:
            if i["resolved_by"] is None:
                i["resolved_by"], i["t_resolved"] = how, t

    def _event(self, req, tk, what: str, t: datetime) -> None:
        self.log.append({"request_id": req.request_id, "event": what, "prompt_id": tk.ticket_id, "t": format_utc(t)})

    def _row(self, st, i) -> dict:
        ids = i["ids"]
        released = len(ids & st.released)
        return {"request_id": st.req.request_id, "owner": st.req.owner, "strategy": self.cfg.strategy,
                "segment": [format_utc(i["seg"].from_), format_utc(i["seg"].to)], "n": len(ids),
                "deciding_set": i["deciding_set"], "machine_tried": i["machine_tried"],
                "resolved_by": i["resolved_by"], "prompt_id": i["prompt_id"],
                "t_resolved_s": (i["t_resolved"] - st.req.t_access).total_seconds() if i["t_resolved"] else None,
                "outcome_after": {"release": released, "redact": len(ids) - released - len(ids & st.pending),
                                  "withhold": len(ids & st.pending)}}

    def write_jsonl(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            for r in self.log:
                f.write(json.dumps(r, sort_keys=True) + "\n")
        return p


__all__ = ["Acquirer", "AcqConfig", "AcqResult", "STRATEGIES"]
