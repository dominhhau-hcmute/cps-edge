"""Tests for M7 record_store (spec 04 §M7 examples, 09 §9.2 row M7, 09 §9.1 conflict row)."""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from cpsedge.contracts import Annotation, AttributeSchema, Record, SourcesConfig
from cpsedge.record_store import AlreadyStored, RecordStore
from cpsedge.timecore import Interval, format_utc, parse_utc

REPO = Path(__file__).resolve().parents[1]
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
SOURCES = SourcesConfig.model_validate({
    "dayType": {"accept": ["attested"], "sources": [{"name": "hr_calendar", "kind": "machine", "cost": 1}]},
    "onCall": {"accept": ["attested", "testimony"], "sources": [{"name": "roster", "kind": "machine", "cost": 1},
                                                                {"name": "owner", "kind": "owner", "cost": 10}]},
    "atHome": {"accept": ["estimated", "testimony"], "sources": [{"name": "owner", "kind": "owner", "cost": 10}]},
    "role": {"accept": ["attested"], "sources": [{"name": "idp", "kind": "machine", "cost": 1}]},
    "minute": {"accept": ["attested"], "sources": [{"name": "clock", "kind": "machine", "cost": 0}]},
    "accessMinute": {"accept": ["attested"], "sources": [{"name": "clock", "kind": "machine", "cost": 0}]},
})
T0 = parse_utc("2026-11-03T02:00:00Z")      # 09:00 local, Tuesday


def athome(minute_local: int) -> list:
    if minute_local < 600:
        return [False]
    if minute_local < 645:
        return [True]
    if minute_local < 670:
        return [True, False]
    return [False]


def rid(i: int) -> str:
    return f"an/location/{format_utc(T0 + timedelta(minutes=i))}"


@pytest.fixture()
def store(tmp_path):
    s = RecordStore(tmp_path / "records.sqlite", SCHEMA, SOURCES, role="admin")
    items = []
    for i in range(360):                          # 09:00-15:00 local
        t = format_utc(T0 + timedelta(minutes=i))
        rec = Record.model_validate({"record_id": rid(i), "owner": "an", "stream": "location", "t_utc": t,
                                     "payload": {"payload": "synthetic"}})
        ann = Annotation.model_validate({"record_id": rid(i), "attr": "atHome", "set": athome(540 + i),
                                         "provenance": "estimated", "method": "aci",
                                         "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
                                         "model": "predsvc-0.1.0/an/test", "created_utc": t})
        items.append((rec, [ann], {"atHome": {"true": 0.4, "false": 0.6}}))
    assert s.put_many(items) == 360
    return s


def ids(lo: int, hi: int) -> list[str]:
    """Record ids of local minutes [lo, hi) given as HHMM ints, e.g. 1045."""
    to_i = lambda hhmm: (hhmm // 100) * 60 + hhmm % 100 - 540  # noqa: E731
    return [rid(i) for i in range(to_i(lo), to_i(hi))]


QA = Interval.of("2026-11-03T02:00:00Z", "2026-11-03T08:00:00Z")


def effective(store, minute_hhmm):
    return store.as_role("pdp").effective_set(ids(minute_hhmm, minute_hhmm + 1)[0], "atHome")


# --------------------------------------------------------------------------
# write once
# --------------------------------------------------------------------------
def test_second_write_rejected(store):
    rec = Record.model_validate({"record_id": rid(0), "owner": "an", "stream": "location",
                                 "t_utc": format_utc(T0), "payload": {}})
    with pytest.raises(AlreadyStored):
        store.as_role("device").put_record(rec)


@pytest.mark.parametrize("sql", [
    "UPDATE annotations SET set_json='[false]'",
    "DELETE FROM records",
    "UPDATE records SET payload_json='{}'",
    "DELETE FROM refinements",
    "UPDATE conflicts SET source='x'",
])
def test_triggers_block_update_and_delete(store, sql):
    acq = store.as_role("acquisition")
    acq.refine(ids(1045, 1046), "atHome", {True}, "testimony", "owner-app")      # a refinement row
    acq.refine(ids(1020, 1021), "atHome", {False}, "testimony", "owner-app")     # a conflict row
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.db.execute(sql)


# --------------------------------------------------------------------------
# refine: the four branches (04 §M7 examples)
# --------------------------------------------------------------------------
def test_refine_accepted_testimony_true_on_uncertain_minutes(store):
    r = store.as_role("acquisition").refine(ids(1045, 1100), "atHome", {True}, "testimony", "owner-app")
    assert r.counts() == {"ACCEPTED": 15}
    assert effective(store, 1050) == [True]


def test_refine_conflict_marks_conflicted_and_redaction_is_permanent(store):
    acq = store.as_role("acquisition")
    r = acq.refine(ids(1020, 1021), "atHome", {False}, "testimony", "owner-app")
    assert r.counts() == {"CONFLICT": 1}
    rows = store.as_role("pdp").query("an", "location", QA)
    conflicted = [x for x in rows if x.conflicted]
    assert [x.record_id for x in conflicted] == ids(1020, 1021)
    # never opened again, even by a later testimony that would agree with the frozen set
    assert acq.refine(ids(1020, 1021), "atHome", {True}, "testimony", "owner-app").counts() == {"ALREADY_CONFLICTED": 1}
    assert store.as_role("admin").stats()["conflicts"] == 1


def test_refine_no_change(store):
    r = store.as_role("acquisition").refine(ids(1045, 1100), "atHome", {True, False}, "testimony", "owner-app")
    assert r.counts() == {"NO_CHANGE": 15}
    assert effective(store, 1050) == [True, False]


def test_refine_rejected_provenance_writes_nothing(store):
    r = store.as_role("acquisition").refine(ids(1045, 1100), "atHome", {False}, "attested", "hr")
    assert r.counts() == {"REJECTED_PROVENANCE": 15}
    assert store.as_role("admin").stats()["refinements"] == 0


def test_broader_testimony_is_a_valid_intersection(store):
    """Not a subset test: {true,false} over a frozen {true} is accepted as NO_CHANGE, not rejected."""
    r = store.as_role("acquisition").refine(ids(1000, 1001), "atHome", {True, False}, "testimony", "owner-app")
    assert r.counts() == {"NO_CHANGE": 1}


def test_effective_set_is_intersection_of_all_refinements(store):
    acq = store.as_role("acquisition")
    acq.refine(ids(1100, 1101), "atHome", {True, False}, "testimony", "owner-app")
    acq.refine(ids(1100, 1101), "atHome", {False}, "testimony", "owner-app")
    assert effective(store, 1100) == [False]


def test_attested_late_value_without_annotation(store):
    """A late roster value refines onCall from the full domain."""
    acq = store.as_role("acquisition")
    assert acq.refine(ids(900, 901), "onCall", {True}, "attested", "roster").counts() == {"ACCEPTED": 1}
    row = store.as_role("pdp").query("an", "location", Interval.of("2026-11-03T02:00:00Z", "2026-11-03T02:01:00Z"))[0]
    assert row.evidence["onCall"].set_ == [True] and row.evidence["onCall"].provenance == "attested"


def test_out_of_domain_refinement_rejected(store):
    with pytest.raises(ValueError):
        store.as_role("acquisition").refine(ids(900, 901), "dayType", {"holiday"}, "attested", "hr")


# --------------------------------------------------------------------------
# query (PDP only)
# --------------------------------------------------------------------------
def test_query_is_half_open_ordered_and_carries_scores(store):
    rows = store.as_role("pdp").query("an", "location", Interval.of("2026-11-03T02:00:00Z", "2026-11-03T02:10:00Z"))
    assert [r.record_id for r in rows] == [rid(i) for i in range(10)]
    r0 = rows[0]
    assert r0.evidence["atHome"].set_ == [False] and r0.evidence["atHome"].provenance == "estimated"
    assert r0.p_hat == {"atHome": {"true": 0.4, "false": 0.6}}
    assert r0.record.payload == {"payload": "synthetic"} and not r0.conflicted


def test_q_a_counts_of_frozen_sets(store):
    rows = store.as_role("pdp").query("an", "location", QA)
    sets = [tuple(r.evidence["atHome"].set_) for r in rows]
    assert (sets.count((False,)), sets.count((True,)), sets.count((True, False))) == (290, 45, 25)


def test_evidence_version_changes_with_refinement(store):
    pdp = store.as_role("pdp")
    before = {r.record_id: r.evidence_version for r in pdp.query("an", "location", QA)}
    store.as_role("acquisition").refine(ids(1045, 1046), "atHome", {True}, "testimony", "owner-app")
    after = {r.record_id: r.evidence_version for r in pdp.query("an", "location", QA)}
    changed = [k for k in before if before[k] != after[k]]
    assert changed == ids(1045, 1046)


@pytest.mark.parametrize("role,call", [
    ("device", lambda s: s.query("an", "location", QA)),
    ("acquisition", lambda s: s.query("an", "location", QA)),
    ("pdp", lambda s: s.refine([rid(0)], "atHome", {True}, "testimony", "x")),
    ("pdp", lambda s: s.put_suppressed("an/location/x", "an", "location", "2026-11-03T02:00:00Z")),
])
def test_roles(store, role, call):
    with pytest.raises(PermissionError):
        call(store.as_role(role))


def test_source_suppression(store):
    store.as_role("device").put_suppressed("an/location/2026-11-03T09:00:00Z", "an", "location",
                                           "2026-11-03T09:00:00Z")
    rows = store.as_role("pdp").query("an", "location", Interval.of("2026-11-03T09:00:00Z", "2026-11-03T09:01:00Z"))
    assert len(rows) == 1 and rows[0].suppressed and rows[0].record is None and rows[0].evidence == {}


def test_repo_schema_files_work_with_the_store(tmp_path):
    from cpsedge.contracts import load_attributes, load_sources
    s = RecordStore(tmp_path / "r.sqlite", load_attributes(REPO / "schema/attributes.yaml"),
                    load_sources(REPO / "schema/sources.yaml"))
    assert s.stats()["records"] == 0


def test_store_load_from_m6_annotations(tmp_path):
    """M6 annotations parquet -> store; labels (true_value) are not loaded."""
    pytest.importorskip("pyarrow")
    import sys
    sys.path.insert(0, str(Path(__file__).parent))
    from test_predsvc import EPS, SPLIT, synthetic_owner

    from cpsedge.predsvc import run_owner
    from cpsedge.predsvc.runner import _write_annotations
    from cpsedge.record_store.load import load_all

    truth, feats = synthetic_owner(n_days=4, per_day=300)
    r = run_owner("es_load0001", truth, feats, "atHome", "aci", EPS, SPLIT)
    ann_dir = tmp_path / "annotations" / "aci"
    _write_annotations(r.annotations, ann_dir / "es_load0001.parquet")
    s = RecordStore(tmp_path / "records.sqlite", SCHEMA, SOURCES, role="device")
    assert load_all(s, ann_dir, ["es_load0001"], EPS) == {"es_load0001": len(r.annotations)}
    assert load_all(s, ann_dir, ["es_load0001"], EPS) == {"es_load0001": 0}      # second run: skipped
    cols = [c[1] for c in s.db.execute("PRAGMA table_info(annotations)")]
    assert "true_value" not in cols
    first = r.annotations.iloc[0]
    rows = s.as_role("pdp").query("es_load0001", "location",
                                  Interval.of(format_utc(parse_utc(first.record_id.split("/")[-1])),
                                              format_utc(parse_utc(first.record_id.split("/")[-1]) + timedelta(minutes=1))))
    want = [{"true": True, "false": False}[c] for c in first["set"]]
    assert rows[0].evidence["atHome"].set_ == want
    assert rows[0].p_hat["atHome"]["true"] == pytest.approx(float(first.p_hat), abs=1e-6)
