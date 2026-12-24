"""M7 + M8 + M12 -> inputs of `decide` for one request (in-process mode, spec 01 §1.4).

    g = gather(req, records_pdp, assembler, policies)
    out = decide(req, g.records, g.pctx, arm_config(arm), g.context(schema))
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from cpsedge.context import AssembledRecord, ContextAssembler
from cpsedge.contracts import EvidenceItem, Request
from cpsedge.pdp.binding import bind_policies
from cpsedge.pdp.types import DecideContext, PolicyContext, RecordEvidence


@dataclass
class Gathered:
    records: list[RecordEvidence]
    pctx: PolicyContext
    access: dict[str, EvidenceItem]
    zone: str
    assembled: list[AssembledRecord] = field(default_factory=list)
    suppressed: int = 0
    stored: list = field(default_factory=list)       # M7 StoredRecord rows (payload, evidence_version)

    def access_sigma(self) -> dict[str, list]:
        return {a: list(it.set_) for a, it in self.access.items()}

    def context(self, schema, **kw) -> DecideContext:
        return DecideContext(schema=schema, zone=self.zone, access_sigma=self.access_sigma(), **kw)


def to_record_evidence(a: AssembledRecord) -> RecordEvidence:
    return RecordEvidence(a.record_id, a.t_utc, a.sigma(), p_hat=dict(a.p_hat), conflicted=a.conflicted,
                          provenance={k: v.provenance for k, v in a.items.items()})


def gather(req: Request, records_store, assembler: ContextAssembler, policies, arm: str = "FROZEN",
           zone: Optional[str] = None) -> Gathered:
    """`records_store`: a RecordStore with role "pdp"; `policies`: a PolicyStore."""
    stored = records_store.query(req.owner, req.stream, req.interval.to_interval())
    assembled = assembler.assemble_records(req, stored, arm)
    recs = [to_record_evidence(a) for a in assembled]
    pctx = bind_policies(policies, req, recs)
    return Gathered(recs, pctx, assembler.access_evidence(req), zone or assembler.ent.zone(req.owner), assembled,
                    suppressed=sum(1 for s in stored if s.suppressed), stored=list(stored))


__all__ = ["Gathered", "gather", "to_record_evidence"]
