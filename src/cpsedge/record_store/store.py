"""M7 record store: append-only records and frozen evidence (spec 04 §M7, Assumption 3 v0.3).

- `put_record` writes a record (C1) and its annotations (C2) ONCE; a second write of the same
  (record_id, attr) is rejected.
- `refine` only narrows evidence by INTERSECTION with the set of an accepted source:
    provenance not accepted for the attribute -> REJECTED_PROVENANCE (nothing written)
    intersection == current effective set      -> NO_CHANGE (row written for the audit trail)
    non-empty intersection                     -> ACCEPTED
    empty intersection                         -> CONFLICT: row in `conflicts`, record conflicted
                                                  for ever (the PDP always redacts it)
  "the new set must be a subset" is NOT the test: a broader testimony is a valid intersection.
- Effective set = stored set AND every accepted refinement.
- Nothing is ever updated or deleted: BEFORE UPDATE / DELETE triggers abort, on every table.
- Roles (in-process stand-in for the service accounts of spec 01 §1.5):
    "device"      put_record / put_suppressed
    "acquisition" refine (M14 testimony, M8 late attested values)
    "pdp"         query  (the ONLY role that reads records)
    "admin"       everything (loading data for experiments, tests)
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal, Optional, Sequence

from cpsedge.contracts import Annotation, EvidenceItem, Record
from cpsedge.timecore import Interval, format_utc, parse_utc

Role = Literal["device", "acquisition", "pdp", "admin"]
RefineStatus = Literal["ACCEPTED", "NO_CHANGE", "CONFLICT", "REJECTED_PROVENANCE", "UNKNOWN_RECORD",
                       "ALREADY_CONFLICTED"]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS records (
  record_id    TEXT PRIMARY KEY,
  owner        TEXT NOT NULL,
  stream       TEXT NOT NULL,
  t_utc        INTEGER NOT NULL,           -- epoch seconds
  payload_json TEXT,                        -- NULL when suppressed at the source
  suppressed   INTEGER NOT NULL DEFAULT 0 CHECK (suppressed IN (0, 1))
);
CREATE INDEX IF NOT EXISTS records_by_time ON records(owner, stream, t_utc);

CREATE TABLE IF NOT EXISTS annotations (
  record_id   TEXT NOT NULL REFERENCES records(record_id),
  attr        TEXT NOT NULL,
  set_json    TEXT NOT NULL,
  provenance  TEXT NOT NULL,
  method      TEXT NOT NULL,
  eps_json    TEXT NOT NULL,
  qhat_json   TEXT NOT NULL,
  model       TEXT NOT NULL,
  created_utc INTEGER NOT NULL,
  p_json      TEXT,                          -- class scores (v0.3.1, for the veto); never the true label
  PRIMARY KEY (record_id, attr)
);

CREATE TABLE IF NOT EXISTS refinements (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id   TEXT NOT NULL REFERENCES records(record_id),
  attr        TEXT NOT NULL,
  set_json    TEXT NOT NULL,
  provenance  TEXT NOT NULL,
  source      TEXT NOT NULL,
  ts          INTEGER NOT NULL,
  status      TEXT NOT NULL CHECK (status IN ('ACCEPTED', 'NO_CHANGE'))
);
CREATE INDEX IF NOT EXISTS refinements_by_record ON refinements(record_id, attr);

CREATE TABLE IF NOT EXISTS conflicts (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id        TEXT NOT NULL REFERENCES records(record_id),
  attr             TEXT NOT NULL,
  stored_set_json  TEXT NOT NULL,
  source_set_json  TEXT NOT NULL,
  provenance       TEXT NOT NULL,
  source           TEXT NOT NULL,
  ts               INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS conflicts_by_record ON conflicts(record_id);
"""

_TRIGGERS = "\n".join(
    f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
    f"BEGIN SELECT RAISE(ABORT, 'append-only: {op} on {t} is not allowed'); END;"
    for t in ("records", "annotations", "refinements", "conflicts") for op in ("UPDATE", "DELETE")
)


class StoreError(Exception):
    pass


class AlreadyStored(StoreError):
    pass


@dataclass(frozen=True)
class RefineOutcome:
    record_id: str
    status: RefineStatus
    effective: Optional[list] = None


@dataclass
class RefineResult:
    outcomes: list[RefineOutcome]

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for o in self.outcomes:
            out[o.status] = out.get(o.status, 0) + 1
        return out


@dataclass
class StoredRecord:
    """What `query` returns for one record. `record` is None when suppressed at the source."""

    record_id: str
    t_utc: datetime
    record: Optional[Record]
    evidence: dict[str, EvidenceItem]
    conflicted: bool = False
    suppressed: bool = False
    p_hat: dict[str, dict[str, float]] = field(default_factory=dict)
    evidence_version: int = 0      # number of refinement / conflict rows: changes when evidence changes


def _qjson(q: dict) -> str:
    def f(v: float):
        if v == float("inf"):
            return "inf"
        if v == float("-inf"):
            return "-inf"
        return v
    return json.dumps({k: f(float(v)) for k, v in q.items()}, sort_keys=True)


def _now() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _ts(t: Any) -> int:
    return int(parse_utc(t).timestamp()) if not isinstance(t, (int, float)) else int(t)


class RecordStore:
    def __init__(self, path: Path | str, schema, sources, role: Role = "admin"):
        """schema: contracts.AttributeSchema; sources: contracts.SourcesConfig."""
        self.path = str(path)
        self.schema = schema
        self.sources = sources
        self.role = role
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA_SQL + _TRIGGERS)

    def close(self) -> None:
        self.db.close()

    def as_role(self, role: Role) -> "RecordStore":
        """Another handle on the same database with another role."""
        return RecordStore(self.path, self.schema, self.sources, role) if self.path != ":memory:" else self._same(role)

    def _same(self, role: Role) -> "RecordStore":
        clone = object.__new__(RecordStore)
        clone.__dict__.update(self.__dict__)
        clone.role = role
        return clone

    def _need(self, *roles: str) -> None:
        if self.role != "admin" and self.role not in roles:
            raise PermissionError(f"role {self.role!r} may not do this (needs {' or '.join(roles)})")

    # -- value sets --------------------------------------------------------------
    def _canon(self, attr: str, values: Iterable) -> list:
        """Domain order, no duplicates; strings 'true'/'false' accepted for bool attributes."""
        spec = self.schema.spec(attr)
        vals = []
        for v in values:
            if spec.type == "bool" and isinstance(v, str):
                v = {"true": True, "false": False}[v.lower()]
            vals.append(v)
        self.schema.check_set(attr, vals)
        if spec.type == "int":
            return sorted(set(vals))
        order = spec.finite_values()
        return [x for x in order if any(type(x) is type(v) and x == v for v in vals)]

    def _full_domain(self, attr: str) -> list:
        spec = self.schema.spec(attr)
        if spec.type == "int":
            raise StoreError(f"{attr!r}: int attributes have no stored evidence")
        return spec.finite_values()

    # -- writes -------------------------------------------------------------------
    def _ann_rows(self, rec: Record, anns: Sequence[Annotation], p_hat: Optional[dict]) -> list[tuple]:
        rows = []
        for a in anns:
            if a.record_id != rec.record_id:
                raise StoreError(f"annotation for {a.record_id} given with record {rec.record_id}")
            if a.refinements or a.conflicted:
                raise StoreError("annotations are written frozen: no refinements or conflict at upload")
            p = (p_hat or {}).get(a.attr)
            rows.append((a.record_id, a.attr, json.dumps(self._canon(a.attr, a.set_)), a.provenance, a.method,
                         json.dumps(a.eps, sort_keys=True), _qjson(a.q_hat), a.model, _ts(a.created_utc),
                         json.dumps(p, sort_keys=True) if p else None))
        return rows

    def put_record(self, rec: Record, anns: Sequence[Annotation] = (),
                   p_hat: Optional[dict[str, dict[str, float]]] = None) -> None:
        self.put_many([(rec, anns, p_hat)])

    def put_many(self, items: Sequence[tuple[Record, Sequence[Annotation], Optional[dict]]]) -> int:
        """Write many records in one transaction; any duplicate rejects the whole batch."""
        self._need("device")
        rec_rows, ann_rows = [], []
        for rec, anns, p_hat in items:
            rec_rows.append((rec.record_id, rec.owner, rec.stream, _ts(rec.t_utc), json.dumps(rec.payload)))
            ann_rows += self._ann_rows(rec, anns, p_hat)
        try:
            self.db.execute("BEGIN")
            self.db.executemany("INSERT INTO records VALUES (?,?,?,?,?,0)", rec_rows)
            self.db.executemany("INSERT INTO annotations VALUES (?,?,?,?,?,?,?,?,?,?)", ann_rows)
            self.db.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            self.db.execute("ROLLBACK")
            raise AlreadyStored(f"already stored ({e})") from None
        return len(rec_rows)

    def has_owner(self, owner: str) -> bool:
        self._need("device")
        return self.db.execute("SELECT 1 FROM records WHERE owner=? LIMIT 1", (owner,)).fetchone() is not None

    def put_suppressed(self, record_id: str, owner: str, stream: str, t_utc) -> None:
        """Source suppression (S10): only {record_id, suppressed: 1}, no payload, no evidence."""
        self._need("device")
        try:
            self.db.execute("INSERT INTO records VALUES (?,?,?,?,NULL,1)", (record_id, owner, stream, _ts(t_utc)))
        except sqlite3.IntegrityError:
            raise AlreadyStored(f"{record_id}: already stored") from None

    def refine(self, record_ids: Sequence[str], attr: str, new_set: Iterable, provenance: str, source: str,
               ts=None) -> RefineResult:
        self._need("acquisition")
        when = _ts(ts) if ts is not None else _now()
        if not self.sources.for_attr(attr).accepts(provenance):
            return RefineResult([RefineOutcome(r, "REJECTED_PROVENANCE") for r in record_ids])
        src = self._canon(attr, new_set)
        outcomes = []
        self.db.execute("BEGIN")
        try:
            for rid in record_ids:
                if self.db.execute("SELECT 1 FROM records WHERE record_id=?", (rid,)).fetchone() is None:
                    outcomes.append(RefineOutcome(rid, "UNKNOWN_RECORD"))
                    continue
                if self._conflicted(rid):
                    outcomes.append(RefineOutcome(rid, "ALREADY_CONFLICTED"))
                    continue
                cur = self._effective(rid, attr)
                inter = [v for v in cur if any(type(v) is type(s) and v == s for s in src)]
                if not inter:
                    self.db.execute("INSERT INTO conflicts (record_id, attr, stored_set_json, source_set_json, "
                                    "provenance, source, ts) VALUES (?,?,?,?,?,?,?)",
                                    (rid, attr, json.dumps(cur), json.dumps(src), provenance, source, when))
                    outcomes.append(RefineOutcome(rid, "CONFLICT", []))
                    continue
                status = "NO_CHANGE" if inter == cur else "ACCEPTED"
                self.db.execute("INSERT INTO refinements (record_id, attr, set_json, provenance, source, ts, status) "
                                "VALUES (?,?,?,?,?,?,?)", (rid, attr, json.dumps(src), provenance, source, when, status))
                outcomes.append(RefineOutcome(rid, status, inter))
            self.db.execute("COMMIT")
        except Exception:
            self.db.execute("ROLLBACK")
            raise
        return RefineResult(outcomes)

    # -- reads ----------------------------------------------------------------------
    def _conflicted(self, rid: str) -> bool:
        return self.db.execute("SELECT 1 FROM conflicts WHERE record_id=? LIMIT 1", (rid,)).fetchone() is not None

    def _effective(self, rid: str, attr: str) -> list:
        row = self.db.execute("SELECT set_json FROM annotations WHERE record_id=? AND attr=?", (rid, attr)).fetchone()
        cur = json.loads(row[0]) if row else self._full_domain(attr)
        for (s,) in self.db.execute("SELECT set_json FROM refinements WHERE record_id=? AND attr=? ORDER BY id",
                                    (rid, attr)):
            ss = json.loads(s)
            cur = [v for v in cur if v in ss]
        return cur

    def effective_set(self, record_id: str, attr: str) -> list:
        self._need("pdp", "acquisition")
        return self._effective(record_id, attr)

    def query(self, owner: str, stream: str, interval: Interval) -> list[StoredRecord]:
        """Records of [from, to) with the EFFECTIVE set of every stored attribute. PDP only."""
        self._need("pdp")
        lo, hi = int(interval.start.timestamp()), int(interval.end.timestamp())
        recs = self.db.execute("SELECT record_id, t_utc, payload_json, suppressed FROM records "
                               "WHERE owner=? AND stream=? AND t_utc>=? AND t_utc<? ORDER BY t_utc",
                               (owner, stream, lo, hi)).fetchall()
        if not recs:
            return []
        ids = [r[0] for r in recs]
        marks = ",".join("?" * len(ids))
        anns: dict[str, dict[str, tuple]] = {}
        for rid, attr, set_json, prov, p_json in self.db.execute(
                f"SELECT record_id, attr, set_json, provenance, p_json FROM annotations WHERE record_id IN ({marks})", ids):
            anns.setdefault(rid, {})[attr] = (json.loads(set_json), prov, json.loads(p_json) if p_json else None)
        refs: dict[str, list[tuple]] = {}
        for rid, attr, set_json, prov, status in self.db.execute(
                f"SELECT record_id, attr, set_json, provenance, status FROM refinements WHERE record_id IN ({marks}) "
                f"ORDER BY id", ids):
            refs.setdefault(rid, []).append((attr, json.loads(set_json), prov, status))
        conf = {r for (r,) in self.db.execute(f"SELECT DISTINCT record_id FROM conflicts WHERE record_id IN ({marks})", ids)}

        out = []
        for rid, t, payload, suppressed in recs:
            t_dt = datetime.fromtimestamp(t, timezone.utc)
            if suppressed:
                out.append(StoredRecord(rid, t_dt, None, {}, suppressed=True))
                continue
            ev: dict[str, list] = {a: list(v[0]) for a, v in anns.get(rid, {}).items()}
            prov: dict[str, str] = {a: v[1] for a, v in anns.get(rid, {}).items()}
            for attr, s, p, status in refs.get(rid, []):
                cur = ev.get(attr, self._full_domain(attr))
                ev[attr] = [v for v in cur if v in s]
                # the source vouches for the set: it narrowed it, or it confirmed it exactly (NO_CHANGE with a
                # set no wider than the stored one, e.g. testimony {false} over a frozen {false})
                if status == "ACCEPTED" or (status == "NO_CHANGE" and all(v in cur for v in s)):
                    prov[attr] = p
            items = {a: EvidenceItem.model_validate({"attr": a, "scope": "record", "set": vals, "provenance": prov[a]})
                     for a, vals in ev.items() if vals}
            n_ver = len(refs.get(rid, [])) + (1 if rid in conf else 0)
            record = Record.model_validate({"record_id": rid, "owner": owner, "stream": stream,
                                            "t_utc": format_utc(t_dt), "payload": json.loads(payload)})
            out.append(StoredRecord(rid, t_dt, record, items, conflicted=rid in conf,
                                    p_hat={a: v[2] for a, v in anns.get(rid, {}).items() if v[2]},
                                    evidence_version=n_ver))
        return out

    def stats(self) -> dict[str, int]:
        self._need("admin")
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {"records": q("SELECT COUNT(*) FROM records"), "suppressed": q("SELECT COUNT(*) FROM records WHERE suppressed=1"),
                "annotations": q("SELECT COUNT(*) FROM annotations"), "refinements": q("SELECT COUNT(*) FROM refinements"),
                "conflicts": q("SELECT COUNT(*) FROM conflicts")}
