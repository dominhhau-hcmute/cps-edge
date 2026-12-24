"""Tests for M2 contracts (spec 02, 09 §9.2 row M2).

Every JSON example of spec 02 must survive model_validate_json -> model_dump_json
unchanged; wrong variants must be rejected. Examples that spec 02 elides with "..."
are filled with concrete values here (marked FILLED).
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from cpsedge.contracts import (
    CONTRACTS,
    Annotation,
    Answer,
    AskTicket,
    AttributeSchema,
    AuditEntry,
    CommonConfig,
    EvidenceItem,
    FinalReturn,
    Grant,
    PEPResponse,
    PolicyArtifact,
    Receipt,
    Record,
    ReleaseResult,
    Request,
    SourcesConfig,
    config_sha256,
    export_json_schemas,
    json_schemas,
    load_attributes,
    load_common,
    load_sources,
)

REPO = Path(__file__).resolve().parents[1]

# --------------------------------------------------------------------------
# Spec 02 examples
# --------------------------------------------------------------------------
C1 = {"record_id": "an/location/2026-11-03T03:30:00Z", "owner": "an", "stream": "location",
      "t_utc": "2026-11-03T03:30:00Z", "payload": {"lat": 10.78, "lon": 106.70, "acc_m": 12}}

C2 = {"record_id": "an/location/2026-11-03T03:50:00Z", "attr": "atHome",
      "set": [True, False], "provenance": "estimated",
      "method": "mondrian", "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
      "model": "predsvc-0.1.0/an/hgb-2026-10-30", "created_utc": "2026-11-03T03:50:07Z",
      "refinements": []}

C3 = {"attr": "onCall", "scope": "record", "set": [True, False], "provenance": "none",
      "source": "roster", "status": "timeout", "fetched_utc": "2026-11-07T13:05:01Z", "ttl_s": 300}

C4 = {"request_id": "q-7f1c", "consumer": {"id": "binh", "roles": ["supervisor"]}, "action": "read",
      "owner": "an", "stream": "location",
      "interval": {"from": "2026-11-03T02:00:00Z", "to": "2026-11-03T08:00:00Z"},
      "t_access": "2026-11-03T08:05:00Z",
      "workload": {"id": "W3a", "attacker": "label_aware", "repeat_index": 0}}

C5 = {"request_id": "q-7f1c", "arm": "FROZEN", "policy_versions": {"access": "an/v1#9c1e", "record": ["an/v1#9c1e"]},
      "evidence_snapshot": "snap-2026-11-03T08:05:00Z-41", "valid_until": "2026-11-03T08:10:00Z",
      "segments": [
          {"from": "2026-11-03T02:00:00Z", "to": "2026-11-03T03:00:00Z", "n": 60, "outcome": "release", "via": "kleene"},
          {"from": "2026-11-03T03:00:00Z", "to": "2026-11-03T03:45:00Z", "n": 45, "outcome": "redact", "via": "kleene", "reason": "forbid:atHome"},
          {"from": "2026-11-03T03:45:00Z", "to": "2026-11-03T04:10:00Z", "n": 25, "outcome": "withhold", "via": "smt", "unknown": ["atHome"], "deciding_sets": [["atHome"]]},
          {"from": "2026-11-03T04:10:00Z", "to": "2026-11-03T08:00:00Z", "n": 230, "outcome": "release", "via": "kleene"}],
      "counts": {"release": 290, "redact": 45, "withhold": 25},
      "stats": {"records": 360, "distinct_keys": 3, "smt_calls": 2, "prefilter_decided": 2, "latency_us": None}}

C6 = {"policy_id": "an/v1", "owner": "an", "effective_from": "2026-11-01T00:00:00Z",
      "nl": "My supervisor may see my location on working days from 8:00 to 17:00 ...",
      "cedar": "permit (...) ...; forbid (...) ...;", "ir": {"...": "see M10"}, "hash": "sha256:9c1e...",
      "change": {"kind": "initial", "witness": None, "retroactive_from": None},
      "authoring": {"pipeline": "OURS", "k": 5, "classes": 4, "questions": 3, "probes": 2, "state": "ACCEPT", "qa_log": ["..."]}}

C7 = {"grant_id": "g-51a0", "owner": "an", "consumer": "binh", "stream": "location",
      "record_interval": {"from": "2026-11-03T03:45:00Z", "to": "2026-11-03T04:10:00Z"},
      "expires_utc": "2026-11-04T08:05:00Z", "nonce": "b6f1...", "sig": "ed25519:..."}

C8_TICKET = {"ticket_id": "t-9d2e", "request_id": "q-7f1c", "owner": "an", "consumer": "binh",
             "policy_versions": ["an/v1#9c1e"], "evidence_snapshot": "snap-41b7", "issued_utc": "2026-11-03T08:05:10Z",
             "items": [{"segment": {"from": "2026-11-03T03:45:00Z", "to": "2026-11-03T04:10:00Z"},
                        "ask": ["atHome"], "text": "For 10:45-11:09 we could not tell whether you were at home."}],
             "options": ["keep_hidden", "release_part", "testimony"], "timeout_s": 3600}

C8_ANSWER = {"ticket_id": "t-9d2e", "answer": "testimony",
             "testimony": [{"attr": "atHome", "from": "2026-11-03T03:45:00Z", "to": "2026-11-03T04:00:00Z", "set": [True]},
                           {"attr": "atHome", "from": "2026-11-03T04:00:00Z", "to": "2026-11-03T04:10:00Z", "set": [False]}],
             "answered_utc": "2026-11-03T08:21:40Z"}

C9_ENTRY = {"seq": 1042, "prev": "sha256:5be0...", "event": "release_result", "request_id": "q-7f1c",
            "policy_versions": ["an/v1#9c1e"], "counts": {"release": 290, "redact": 45, "withhold": 25},
            "hash": "sha256:a77c..."}

C9_RECEIPT = {"owner": "an", "seq": 1042, "entry_hash": "sha256:a77c...", "chain_head": "sha256:a77c...", "sig": "ed25519:..."}

# FILLED: spec 02 writes "..." for record_id and t_utc.
C10 = {"request_id": "q-7f1c",
       "records": [{"record_id": "an/location/2026-11-03T02:00:00Z", "t_utc": "2026-11-03T02:00:00Z",
                    "payload": {"lat": 10.78, "lon": 106.70}}],
       "unavailable": [["2026-11-03T03:00:00Z", "2026-11-03T04:10:00Z"]], "pending": True}


def _c11_ids() -> list[str]:
    """FILLED: the 300 returned records of q_A after testimony
    (09:00-10:00, 11:00-15:00 local = 02:00-03:00Z, 04:00-08:00Z)."""
    from cpsedge.timecore import Interval, format_utc, iter_records
    spans = [("2026-11-03T02:00:00Z", "2026-11-03T03:00:00Z"), ("2026-11-03T04:00:00Z", "2026-11-03T08:00:00Z")]
    return [f"an/location/{format_utc(t)}" for a, b in spans for t in iter_records(Interval.of(a, b))]


C11 = {"request_id": "q-7f1c", "arm": "FROZEN", "owner": "an", "consumer": "binh", "workload": "W3a", "repeat_index": 0,
       "returned_record_ids": _c11_ids(),
       "returned_count": 300, "unavailable": [["2026-11-03T03:00:00Z", "2026-11-03T04:00:00Z"]],
       "prompts": 1, "machine_resolved_segments": 0, "resolution_s": 980}

EXAMPLES = [
    (Record, C1), (Annotation, C2), (EvidenceItem, C3), (Request, C4), (ReleaseResult, C5),
    (PolicyArtifact, C6), (Grant, C7), (AskTicket, C8_TICKET), (Answer, C8_ANSWER),
    (AuditEntry, C9_ENTRY), (Receipt, C9_RECEIPT), (PEPResponse, C10), (FinalReturn, C11),
]


def _variant(base: dict, **changes) -> str:
    d = json.loads(json.dumps(base))
    d.update(changes)
    return json.dumps(d)


# --------------------------------------------------------------------------
# Roundtrip: every spec example unchanged
# --------------------------------------------------------------------------
@pytest.mark.parametrize("model,example", EXAMPLES, ids=[m.__name__ for m, _ in EXAMPLES])
def test_spec_example_roundtrip_unchanged(model, example):
    raw = json.dumps(example)
    obj = model.model_validate_json(raw)
    out = obj.model_dump_json(exclude_unset=True)
    assert json.loads(out) == example
    # and the dump parses again to an equal object
    assert model.model_validate_json(out) == obj


def test_every_contract_has_an_example():
    assert {m for m, _ in EXAMPLES} == set(CONTRACTS.values())


# --------------------------------------------------------------------------
# Wrong variants are rejected
# --------------------------------------------------------------------------
@pytest.mark.parametrize("model,raw", [
    (EvidenceItem, _variant(C3, set=[])),                                   # empty set
    (Annotation, _variant(C2, set=[])),
    (EvidenceItem, _variant(C3, set=[True, True])),                         # duplicate
    (EvidenceItem, _variant(C3, provenance="guessed")),                     # unknown provenance
    (Request, _variant(C4, interval={"from": "2026-11-03T08:00:00Z", "to": "2026-11-03T08:00:00Z"})),  # from == to
    (Request, _variant(C4, interval={"from": "2026-11-03T09:00:00Z", "to": "2026-11-03T08:00:00Z"})),  # from > to
    (Request, _variant(C4, t_access="2026-11-03T08:05:00")),               # naive instant
    (Request, _variant(C4, action="write")),
    (Request, _variant(C4, consumer={"id": "binh", "roles": []})),
    (Record, _variant(C1, record_id="an/location/2026-11-03T03:31:00Z")),   # id does not match t_utc
    (PEPResponse, _variant(C10, reason="redacted:atHome")),                # no reason codes in public output
    (PEPResponse, _variant(C10, unavailable=[["2026-11-03T04:10:00Z", "2026-11-03T03:00:00Z"]])),
    (PEPResponse, _variant(C10, unavailable=[["2026-11-03T03:00:00Z", "2026-11-03T04:10:00Z"],
                                             ["2026-11-03T04:00:00Z", "2026-11-03T05:00:00Z"]])),  # overlap
    (FinalReturn, _variant(C11, returned_count=299)),
    (Answer, _variant(C8_ANSWER, testimony=None)),                          # testimony answer without testimony
    (Answer, _variant(C8_ANSWER, answer="keep_hidden")),                    # testimony with wrong kind
    (AskTicket, _variant(C8_TICKET, options=["release_all"])),
    (AuditEntry, _variant(C9_ENTRY, prev=None)),                            # seq > 0 needs prev
    (Grant, _variant(C7, sig="rsa:...")),
    (PolicyArtifact, _variant(C6, change={"kind": "expansion", "witness": None, "retroactive_from": None})),
    (PolicyArtifact, _variant(C6, policy_id="binh/v1")),
])
def test_wrong_variants_rejected(model, raw):
    with pytest.raises(ValidationError):
        model.model_validate_json(raw)


def test_release_result_counts_must_match_segments():
    bad = json.loads(json.dumps(C5))
    bad["counts"]["release"] = 291
    with pytest.raises(ValidationError):
        ReleaseResult.model_validate(bad)
    bad = json.loads(json.dumps(C5))
    bad["stats"]["records"] = 361
    with pytest.raises(ValidationError):
        ReleaseResult.model_validate(bad)
    bad = json.loads(json.dumps(C5))
    bad["segments"][0], bad["segments"][1] = bad["segments"][1], bad["segments"][0]
    with pytest.raises(ValidationError):
        ReleaseResult.model_validate(bad)


# --------------------------------------------------------------------------
# Field behaviour
# --------------------------------------------------------------------------
def test_set_value_types_are_kept():
    item = EvidenceItem.model_validate({"set": [1170], "provenance": "attested"})
    assert item.set_ == [1170] and type(item.set_[0]) is int
    item = EvidenceItem.model_validate({"set": [True, False], "provenance": "estimated"})
    assert [type(v) for v in item.set_] == [bool, bool]
    item = EvidenceItem.model_validate({"set": ["work"], "provenance": "attested"})
    assert item.set_ == ["work"] and item.is_singleton()


def test_qhat_infinity_roundtrip():
    d = json.loads(json.dumps(C2))
    d["q_hat"] = {"true": "inf", "false": 0.80}
    ann = Annotation.model_validate(d)
    assert math.isinf(ann.q_hat["true"])
    assert json.loads(ann.model_dump_json(exclude_unset=True))["q_hat"]["true"] == "inf"


def test_effective_set_is_intersection():
    d = json.loads(json.dumps(C2))
    d["refinements"] = [{"set": [True], "provenance": "testimony", "source": "owner-app", "ts": "2026-11-03T08:21:40Z"}]
    assert Annotation.model_validate(d).effective_set() == [True]
    d["refinements"].append({"set": [False], "provenance": "testimony", "source": "owner-app", "ts": "2026-11-03T08:22:00Z"})
    assert Annotation.model_validate(d).effective_set() == []  # -> conflicted in M7


def test_request_without_workload():
    r = Request.model_validate(C4)
    assert r.without_workload().workload is None
    assert r.interval.to_interval().duration_s == 6 * 3600


def test_defaults_are_dumped_when_not_excluding_unset():
    ann = Annotation.model_validate(C2)
    full = json.loads(ann.model_dump_json())
    assert full["conflicted"] is False and full["p_hat"] is None
    assert "set" in full and "set_" not in full


# --------------------------------------------------------------------------
# JSON Schema export
# --------------------------------------------------------------------------
def test_every_contract_exports_json_schema(tmp_path):
    schemas = json_schemas()
    assert set(schemas) == set(CONTRACTS)
    assert "from" in json.dumps(schemas["C4_Request"])  # aliases, not Python names
    paths = export_json_schemas(tmp_path)
    assert len(paths) == len(CONTRACTS)
    assert all(json.loads(p.read_text(encoding="utf-8")) for p in paths)


# --------------------------------------------------------------------------
# Config files (spec 02 §2.1)
# --------------------------------------------------------------------------
ATTRS_YAML = {
    "attributes": {
        "role": {"scope": "access", "type": "enum", "domain": ["supervisor", "customer", "hr"]},
        "dayType": {"scope": "record", "type": "enum", "domain": ["work", "off"]},
        "minute": {"scope": "record", "type": "int", "domain": [0, 1439]},
        "onCall": {"scope": "record", "type": "bool"},
        "atHome": {"scope": "record", "type": "bool", "estimated": True},
        "accessMinute": {"scope": "access", "type": "int", "domain": [0, 1439]},
    },
    "protected_values": [{"attr": "atHome", "value": True}],
}


def test_attribute_schema_domains():
    s = AttributeSchema.model_validate(ATTRS_YAML)
    s.check_set("dayType", ["work"])
    s.check_set("minute", [0, 1439])
    with pytest.raises(ValueError):
        s.check_set("dayType", ["holiday"])          # out of domain
    with pytest.raises(ValueError):
        s.check_set("minute", [1440])
    with pytest.raises(ValueError):
        s.check_set("onCall", ["yes"])
    assert s.full_domain("atHome") == [True, False]
    assert s.estimated_attributes() == ["atHome"]


@pytest.mark.parametrize("bad", [
    {"attributes": {"x": {"scope": "record", "type": "enum", "domain": []}}},
    {"attributes": {"x": {"scope": "record", "type": "int", "domain": [5, 1]}}},
    {"attributes": {"x": {"scope": "record", "type": "bool", "domain": [True]}}},
    {"attributes": {"x": {"scope": "record", "type": "bool"}}, "protected_values": [{"attr": "x", "value": True}]},  # not estimated
    {"attributes": {"x": {"scope": "record", "type": "bool", "estimated": True}}, "protected_values": [{"attr": "y", "value": True}]},
])
def test_attribute_schema_rejects_bad_files(bad):
    with pytest.raises(ValidationError):
        AttributeSchema.model_validate(bad)


def test_repo_config_files_load():
    attrs = load_attributes(REPO / "schema/attributes.yaml")
    srcs = load_sources(REPO / "schema/sources.yaml")
    common = load_common(REPO / "configs/common.yaml")
    srcs.check_against(attrs)
    assert srcs.for_attr("onCall").accepts("testimony")
    assert not srcs.for_attr("atHome").accepts("attested")       # M7 example: attested refine -> rejected
    assert [s.name for s in srcs.for_attr("onCall").machine_sources()] == ["roster"]
    assert common.protected_attribute == "atHome"
    assert common.seed == 20261106
    assert isinstance(attrs, AttributeSchema) and isinstance(srcs, SourcesConfig) and isinstance(common, CommonConfig)


def test_yaml_off_is_a_string_not_false(tmp_path):
    """YAML 1.1 reads `off` as False; our loader must keep it as the string 'off'."""
    from cpsedge.contracts.config import read_yaml
    p = tmp_path / "x.yaml"
    p.write_text("domain: [work, off, on, yes, no]\nflag: true\nother: False\n", encoding="utf-8")
    d = read_yaml(p)
    assert d["domain"] == ["work", "off", "on", "yes", "no"]
    assert d["flag"] is True and d["other"] is False


def test_config_sha256_ignores_line_endings(tmp_path):
    a, b = tmp_path / "a.yaml", tmp_path / "b.yaml"
    a.write_bytes(b"seed: 1\nyear: 2026\n")
    b.write_bytes(b"seed: 1\r\nyear: 2026\r\n")
    assert config_sha256(a) == config_sha256(b)
    assert config_sha256(a).startswith("sha256:")


# --------------------------------------------------------------------------
# Parquet schemas (needs pyarrow)
# --------------------------------------------------------------------------
def test_parquet_schemas():
    pa = pytest.importorskip("pyarrow")
    from cpsedge.contracts.parquet_schemas import FIXED_SCHEMAS, check_table, features_schema, truth_schema

    t = pa.table({"owner": ["an"], "date_local": ["2026-11-03"], "dayType": ["work"]},
                 schema=FIXED_SCHEMAS["hr_calendar"])
    check_table(t, FIXED_SCHEMAS["hr_calendar"])
    with pytest.raises(ValueError):
        check_table(pa.table({"owner": ["an"]}), FIXED_SCHEMAS["hr_calendar"])
    assert truth_schema().names[:4] == ["t_utc", "date_local", "weekday", "minute_local"]
    assert len(features_schema(225, 11)) == 1 + 225 + 11
