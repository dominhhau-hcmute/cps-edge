"""Simulated data owner (spec 07 §7.3), used by M14 (Ask tickets) and M11 (authoring questions).

Ask tickets (C8 -> Answer):
  - answer kind drawn with p_answer = (testimony, release_part, keep_hidden), default (0.7, 0.1, 0.2);
  - testimony = the TRUE values of the asked attributes over each segment, merged into maximal runs of
    equal value; each run is flipped with probability eta_test (default 0: inside Assumption 1;
    RQ3 stress test: 0.05 and 0.10);
  - release_part = a grant C7 signed with the owner's device key, scope = the asked segment
    (the longest one if the ticket holds several: one Answer carries one grant), for the ticket's
    consumer, valid 24 h from the answer;
  - delay ~ log-normal (median 600 s, sigma 1.0); a delay beyond the ticket's timeout = no answer.
Authoring questions (M11): the gold policy evaluated on the situation; flipped with probability eta,
"unknown" with probability delta.

Every draw is a pure function of (seed, owner, ticket_id / question id, ...), so a run replays exactly.
There are no real people answering tickets in this study: ticket counts are simulation outputs.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from statistics import NormalDist
from typing import Any, Callable, Mapping, Optional, Sequence

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from cpsedge.compiler import PolicyIR, classical
from cpsedge.contracts import Answer, AskTicket
from cpsedge.enterprise_sim.rng import uniform
from cpsedge.policy_store.grants import public_hex, sign_grant
from cpsedge.timecore import format_utc

UTC = timezone.utc
KINDS = ("testimony", "release_part", "keep_hidden")
_N = NormalDist()

# value of `attr` at record time t; None = the owner has no truth for that minute (unlabelled)
Truth = Callable[[str, datetime], Any]


@dataclass(frozen=True)
class OwnerSimCfg:
    p_answer: tuple[float, float, float] = (0.7, 0.1, 0.2)     # testimony, release_part, keep_hidden
    eta_test: float = 0.0
    eta: float = 0.0                                            # M11: flip probability
    delta: float = 0.0                                          # M11: "unknown" probability
    delay_median_s: float = 600.0
    delay_sigma: float = 1.0
    grant_hours: float = 24.0
    period_s: int = 60
    stream: str = "location"

    def __post_init__(self):
        if len(self.p_answer) != 3 or any(p < 0 for p in self.p_answer) or abs(sum(self.p_answer) - 1) > 1e-9:
            raise ValueError("p_answer: three non-negative numbers summing to 1 (testimony, release_part, keep_hidden)")
        for name in ("eta_test", "eta", "delta"):
            if not 0.0 <= getattr(self, name) <= 1.0:
                raise ValueError(f"{name} must be in [0, 1]")


class SimulatedOwner:
    def __init__(self, owner: str, truth: Truth, domains: Mapping[str, Sequence], *, seed: int,
                 cfg: OwnerSimCfg = OwnerSimCfg(), device_key: Optional[Ed25519PrivateKey] = None,
                 key_id: str = "phone-1"):
        self.owner = owner
        self.truth = truth
        self.domains = {a: list(v) for a, v in domains.items()}
        self.seed = seed
        self.cfg = cfg
        self.sk = device_key or Ed25519PrivateKey.generate()
        self.key_id = key_id
        self.log: list[dict] = []                 # what the owner did, for RQ3 burden tables

    @property
    def public_key_hex(self) -> str:
        return public_hex(self.sk)

    def register(self, policies, now: Optional[datetime] = None) -> None:
        """Put the device key in M12 so the owner's grants verify."""
        policies.register_device_key(self.owner, self.key_id, self.public_key_hex, now=now)

    # ------------------------------------------------------------------ draws
    def _u(self, *key) -> float:
        return uniform(self.seed, "owner_sim", self.owner, *key)

    def delay_s(self, ticket_id: str) -> float:
        z = _N.inv_cdf(min(max(self._u(ticket_id, "delay"), 1e-12), 1 - 1e-12))
        return self.cfg.delay_median_s * math.exp(self.cfg.delay_sigma * z)

    def kind(self, ticket_id: str) -> str:
        u = self._u(ticket_id, "kind")
        acc = 0.0
        for k, p in zip(KINDS, self.cfg.p_answer):
            acc += p
            if u < acc:
                return k
        return KINDS[-1]

    # ------------------------------------------------------------------ Ask tickets (M14)
    def answer(self, ticket: AskTicket) -> Optional[Answer]:
        """The owner's Answer, or None when it would come after the ticket's timeout."""
        if ticket.owner != self.owner:
            raise ValueError(f"ticket for {ticket.owner!r} sent to {self.owner!r}")
        d = self.delay_s(ticket.ticket_id)
        if d > ticket.timeout_s:
            self.log.append({"ticket_id": ticket.ticket_id, "answer": None, "delay_s": d, "timed_out": True})
            return None
        t_ans = (ticket.issued_utc + timedelta(seconds=d)).replace(microsecond=0)
        kind = self.kind(ticket.ticket_id)
        body: dict[str, Any] = {"ticket_id": ticket.ticket_id, "answer": kind, "answered_utc": format_utc(t_ans)}
        flipped = 0
        if kind == "testimony":
            items, flipped = self._testimony(ticket)
            if not items:                          # nothing the owner can attest (all unlabelled)
                body["answer"] = kind = "keep_hidden"
            else:
                body["testimony"] = items
        elif kind == "release_part":
            body["grant"] = self._grant(ticket, t_ans)
        ans = Answer.model_validate(body)
        self.log.append({"ticket_id": ticket.ticket_id, "answer": kind, "delay_s": d, "timed_out": False,
                         "flipped_runs": flipped})
        return ans

    def _testimony(self, ticket: AskTicket) -> tuple[list[dict], int]:
        step = timedelta(seconds=self.cfg.period_s)
        out: list[dict] = []
        flipped = 0
        for i, item in enumerate(ticket.items):
            for attr in item.ask:
                runs: list[list] = []                 # [from, to, value]
                t = item.segment.from_
                while t < item.segment.to:
                    v = self.truth(attr, t)
                    if v is not None:
                        if runs and runs[-1][1] == t and runs[-1][2] == v:
                            runs[-1][1] = t + step
                        else:
                            runs.append([t, t + step, v])
                    t += step
                for j, (a, b, v) in enumerate(runs):
                    if self._u(ticket.ticket_id, "flip", i, attr, j) < self.cfg.eta_test:
                        v = self._other(attr, v, ticket.ticket_id, i, j)
                        flipped += 1
                    out.append({"attr": attr, "from": format_utc(a), "to": format_utc(min(b, item.segment.to)),
                                "set": [v]})
        return out, flipped

    def _other(self, attr: str, v, *key):
        others = [x for x in self.domains.get(attr, [True, False]) if x != v]
        return others[min(int(self._u(*key, "other") * len(others)), len(others) - 1)] if others else v

    def _grant(self, ticket: AskTicket, t_ans: datetime):
        item = max(ticket.items, key=lambda it: (it.segment.to - it.segment.from_, -it.segment.from_.timestamp()))
        gid = f"g-{ticket.ticket_id.removeprefix('t-')}"
        return sign_grant({
            "grant_id": gid, "owner": self.owner, "consumer": ticket.consumer, "stream": self.cfg.stream,
            "record_interval": {"from": format_utc(item.segment.from_), "to": format_utc(item.segment.to)},
            "expires_utc": format_utc(t_ans + timedelta(hours=self.cfg.grant_hours)),
            "nonce": f"n-{ticket.ticket_id}"}, self.sk).model_dump(mode="json", by_alias=True)

    # ------------------------------------------------------------------ authoring questions (M11)
    def policy_answer(self, question_id: str, situation: Mapping[str, Any], gold: PolicyIR,
                      action: str = "read") -> str:
        """"yes" / "no" / "unknown" for "may this consumer see the record in this situation?"."""
        if self._u(question_id, "unknown") < self.cfg.delta:
            return "unknown"
        yes = classical(gold, dict(situation), action)
        if self._u(question_id, "flip") < self.cfg.eta:
            yes = not yes
        return "yes" if yes else "no"


# --------------------------------------------------------------------------
def truth_from_owner_truth(truth, protected: str = "atHome") -> Truth:
    """Truth function over an attacks.OwnerTruth: the protected label, and the attested values of M4."""
    by_t = {r.t_utc: r for r in truth.records}

    def f(attr: str, t: datetime):
        r = by_t.get(t)
        if r is None:
            return None
        if attr == protected:
            return r.label
        return r.world.get(attr)

    return f


__all__ = ["SimulatedOwner", "OwnerSimCfg", "KINDS", "truth_from_owner_truth", "Truth"]
