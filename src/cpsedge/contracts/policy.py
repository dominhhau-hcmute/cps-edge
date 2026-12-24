"""C6 PolicyArtifact, C7 Grant, C8 AskTicket/Answer, C9 AuditEntry/Receipt (spec 02 §2.3)."""
from __future__ import annotations

from typing import Annotated, Any, Literal, Optional

from pydantic import Field, model_validator

from cpsedge.contracts._types import Contract, EvidenceSet, Span, UtcDateTime
from cpsedge.contracts.requests import Counts

Sha256 = Annotated[str, Field(pattern=r"^sha256:")]


# --------------------------------------------------------------------------
# C6 PolicyArtifact (M12)
# --------------------------------------------------------------------------
class PolicyChange(Contract):
    kind: Literal["initial", "narrowing", "expansion"]
    witness: Optional[dict[str, Any]] = None
    retroactive_from: Optional[UtcDateTime] = None

    @model_validator(mode="after")
    def _witness_rule(self) -> "PolicyChange":
        if self.kind == "expansion" and self.witness is None:
            raise ValueError("an expansion must carry its witness situation")
        if self.kind != "expansion" and self.retroactive_from is not None:
            raise ValueError("retroactive_from only applies to an expansion")
        return self


class AuthoringInfo(Contract):
    pipeline: str
    k: int = Field(ge=1)
    classes: int = Field(ge=0)
    questions: int = Field(ge=0)
    probes: int = Field(ge=0)
    state: Literal["ACCEPT", "REGENERATE", "ABSTAIN"]
    qa_log: list[Any] = Field(default_factory=list)


class PolicyArtifact(Contract):
    policy_id: str = Field(pattern=r"^[^/]+/v[0-9]+$")
    owner: str
    effective_from: UtcDateTime
    nl: str
    cedar: str
    ir: dict[str, Any]
    hash: Sha256
    change: PolicyChange
    authoring: Optional[AuthoringInfo] = None  # None for benchmark gold policies

    @model_validator(mode="after")
    def _owner_prefix(self) -> "PolicyArtifact":
        if not self.policy_id.startswith(self.owner + "/"):
            raise ValueError("policy_id must start with '<owner>/'")
        return self


# --------------------------------------------------------------------------
# C7 Grant (M12)
# --------------------------------------------------------------------------
class Grant(Contract):
    grant_id: str
    owner: str
    consumer: str
    stream: str
    record_interval: Span
    expires_utc: UtcDateTime
    nonce: str = Field(min_length=1)
    sig: str = Field(pattern=r"^ed25519:")


# --------------------------------------------------------------------------
# C8 AskTicket and Answer (M14 <-> owner app)
# --------------------------------------------------------------------------
AnswerKind = Literal["keep_hidden", "release_part", "testimony"]


class AskItem(Contract):
    segment: Span
    ask: list[str] = Field(min_length=1)
    text: str


class AskTicket(Contract):
    ticket_id: str
    request_id: str
    owner: str
    consumer: str
    policy_versions: list[str] = Field(min_length=1)
    evidence_snapshot: str
    issued_utc: UtcDateTime
    items: list[AskItem] = Field(min_length=1)
    options: list[AnswerKind] = Field(min_length=1)
    timeout_s: int = Field(gt=0)


class TestimonyItem(Contract):
    __test__ = False  # not a pytest class

    attr: str
    from_: UtcDateTime = Field(alias="from")
    to: UtcDateTime
    set_: EvidenceSet = Field(alias="set")

    @model_validator(mode="after")
    def _ordered(self) -> "TestimonyItem":
        if self.from_ >= self.to:
            raise ValueError("testimony needs from < to")
        return self


class Answer(Contract):
    ticket_id: str
    answer: AnswerKind
    testimony: Optional[list[TestimonyItem]] = None
    grant: Optional[Grant] = None
    answered_utc: UtcDateTime

    @model_validator(mode="after")
    def _payload_matches_kind(self) -> "Answer":
        if self.answer == "testimony" and not self.testimony:
            raise ValueError("answer 'testimony' needs a non-empty testimony list")
        if self.answer != "testimony" and self.testimony:
            raise ValueError("testimony given but answer is not 'testimony'")
        if self.answer != "release_part" and self.grant is not None:
            raise ValueError("a grant only comes with answer 'release_part'")
        return self


# --------------------------------------------------------------------------
# C9 AuditEntry and Receipt (M16)
# --------------------------------------------------------------------------
class AuditEntry(Contract):
    seq: int = Field(ge=0)
    prev: Optional[str] = Field(default=None, pattern=r"^sha256:")  # None only for seq 0
    event: Literal["release_result", "resolution", "grant", "policy_change"]
    request_id: Optional[str] = None
    policy_versions: Optional[list[str]] = None
    counts: Optional[Counts] = None
    hash: Sha256

    @model_validator(mode="after")
    def _chain_start(self) -> "AuditEntry":
        if self.seq > 0 and self.prev is None:
            raise ValueError("every entry after the first needs prev")
        return self


class Receipt(Contract):
    owner: str
    seq: int = Field(ge=0)
    entry_hash: Sha256
    chain_head: Sha256
    sig: str = Field(pattern=r"^ed25519:")
