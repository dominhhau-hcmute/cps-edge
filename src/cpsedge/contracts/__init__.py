"""M2 contracts — every JSON object and config file exchanged between modules (spec 02).

Parquet schemas live in `cpsedge.contracts.parquet_schemas` (needs pyarrow; import it
explicitly).
"""
from __future__ import annotations

import json
from pathlib import Path

from cpsedge.contracts._types import Contract, EvidenceSet, Outcome, Provenance, Span
from cpsedge.contracts.config import (
    AttributeSchema,
    AttributeSpec,
    AttrSources,
    CommonConfig,
    SourcesConfig,
    SourceSpec,
    config_sha256,
    load_attributes,
    load_common,
    load_sources,
)
from cpsedge.contracts.policy import (
    Answer,
    AskItem,
    AskTicket,
    AuditEntry,
    Grant,
    PolicyArtifact,
    PolicyChange,
    Receipt,
    TestimonyItem,
)
from cpsedge.contracts.records import (
    Annotation,
    EvidenceItem,
    Record,
    Refinement,
    record_id_of,
)
from cpsedge.contracts.requests import (
    Consumer,
    Counts,
    DecisionStats,
    FinalReturn,
    PEPResponse,
    PolicyVersions,
    PublicRecord,
    ReleaseResult,
    Request,
    Segment,
    WorkloadMeta,
)

# Contract name in spec 02 -> model
CONTRACTS: dict[str, type[Contract]] = {
    "C1_Record": Record,
    "C2_Annotation": Annotation,
    "C3_EvidenceItem": EvidenceItem,
    "C4_Request": Request,
    "C5_ReleaseResult": ReleaseResult,
    "C6_PolicyArtifact": PolicyArtifact,
    "C7_Grant": Grant,
    "C8_AskTicket": AskTicket,
    "C8_Answer": Answer,
    "C9_AuditEntry": AuditEntry,
    "C9_Receipt": Receipt,
    "C10_PEPResponse": PEPResponse,
    "C11_FinalReturn": FinalReturn,
}


def json_schemas() -> dict[str, dict]:
    """JSON Schema of every contract (spec 02: each model must export one)."""
    return {name: model.model_json_schema(by_alias=True) for name, model in CONTRACTS.items()}


def export_json_schemas(out_dir: str | Path = "schema/json") -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = []
    for name, schema in json_schemas().items():
        p = out / f"{name}.schema.json"
        p.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        paths.append(p)
    return paths


__all__ = [
    "CONTRACTS", "Contract", "EvidenceSet", "Outcome", "Provenance", "Span",
    "Record", "Refinement", "Annotation", "EvidenceItem", "record_id_of",
    "Consumer", "WorkloadMeta", "Request", "PolicyVersions", "Segment", "Counts",
    "DecisionStats", "ReleaseResult", "PublicRecord", "PEPResponse", "FinalReturn",
    "PolicyChange", "PolicyArtifact", "Grant", "AskItem", "AskTicket", "TestimonyItem",
    "Answer", "AuditEntry", "Receipt",
    "AttributeSpec", "AttributeSchema", "SourceSpec", "AttrSources", "SourcesConfig",
    "CommonConfig", "load_attributes", "load_sources", "load_common", "config_sha256",
    "json_schemas", "export_json_schemas",
]
