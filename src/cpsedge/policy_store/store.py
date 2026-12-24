"""M12 policy store: versions, mandatory rules, grants (spec 05 §M12, Eq. 3, Proposition 2).

- Versions are immutable rows (owner, n, effective_from, cedar, ir, hash, retroactive_from).
  `add_version` classifies the change with one SMT query:
    narrowing -> applies at once, also to records collected earlier (through phi_v(t_a));
    expansion -> applies to new records only, unless the owner declared it retroactive
                 (`retroactive_from`; default None = "No").
- v(t_a): the version in force at the time of access.
  v_d(r): the version in force at the record time, where a retroactive version counts from
  its retroactive_from (see VersionTimeline.record_version).
- Mandatory rules M_j come from configs/mandatory.yaml; M = OR of them (F if none). They are
  not per-owner versions and a grant never overrides them (the PDP builds phi_eff).
- Grants: Ed25519 signature by a registered device key of the owner; rejected if the nonce or
  grant_id was seen (S3), expired (S4) or longer than `max_grant_s` (default 24 h). Revocation
  is an appended tombstone. Rejections are logged in `grant_rejections`.
- Nothing is updated or deleted: triggers abort UPDATE / DELETE on every table.

Times are passed in (simulated clocks): `now=` on writes; default the wall clock.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from cpsedge.compiler import KSpec, PolicyIR, compile_cedar, typecheck
from cpsedge.contracts import Grant, PolicyArtifact
from cpsedge.policy_store.artifact import version_label
from cpsedge.policy_store.classify import classify_change
from cpsedge.policy_store.grants import verify_grant
from cpsedge.policy_store.types import (
    ChangeResult,
    Effective,
    GrantResult,
    PolicyStoreError,
    StoredVersion,
    VersionTimeline,
)
from cpsedge.timecore import format_utc

UTC = timezone.utc

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS versions (
  owner            TEXT NOT NULL,
  n                INTEGER NOT NULL CHECK (n >= 1),
  policy_id        TEXT NOT NULL UNIQUE,
  label            TEXT NOT NULL UNIQUE,
  effective_from   INTEGER NOT NULL,          -- epoch seconds
  retroactive_from INTEGER,
  change_kind      TEXT NOT NULL CHECK (change_kind IN ('initial', 'narrowing', 'expansion')),
  witness_json     TEXT,
  cedar            TEXT NOT NULL,
  ir_json          TEXT NOT NULL,
  hash             TEXT NOT NULL,
  artifact_json    TEXT NOT NULL,
  added_utc        INTEGER NOT NULL,
  PRIMARY KEY (owner, n)
);

CREATE TABLE IF NOT EXISTS device_keys (
  owner          TEXT NOT NULL,
  key_id         TEXT NOT NULL,
  public_hex     TEXT NOT NULL,
  registered_utc INTEGER NOT NULL,
  PRIMARY KEY (owner, key_id)
);

CREATE TABLE IF NOT EXISTS grants (
  grant_id    TEXT PRIMARY KEY,
  owner       TEXT NOT NULL,
  consumer    TEXT NOT NULL,
  stream      TEXT NOT NULL,
  from_utc    INTEGER NOT NULL,
  to_utc      INTEGER NOT NULL,
  expires_utc INTEGER NOT NULL,
  nonce       TEXT NOT NULL UNIQUE,
  grant_json  TEXT NOT NULL,
  added_utc   INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS grants_by_owner ON grants(owner, consumer, stream);

CREATE TABLE IF NOT EXISTS grant_rejections (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  grant_id   TEXT NOT NULL,
  owner      TEXT NOT NULL,
  nonce      TEXT NOT NULL,
  status     TEXT NOT NULL,
  detail     TEXT NOT NULL,
  at_utc     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS revocations (
  grant_id    TEXT PRIMARY KEY REFERENCES grants(grant_id),
  revoked_utc INTEGER NOT NULL
);
"""

TABLES = ("versions", "device_keys", "grants", "grant_rejections", "revocations")


def _triggers() -> str:
    out = []
    for t in TABLES:
        for op in ("UPDATE", "DELETE"):
            out.append(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                       f"BEGIN SELECT RAISE(ABORT, 'append-only: {op} on {t}'); END;")
    return "\n".join(out)


def _ep(t: datetime) -> int:
    if t.tzinfo is None:
        raise ValueError("naive datetime; use aware UTC")
    return int(t.timestamp())


def _dt(s: Optional[int]) -> Optional[datetime]:
    return None if s is None else datetime.fromtimestamp(s, UTC)


def _n_of(policy_id: str) -> int:
    return int(policy_id.rsplit("/v", 1)[1])


class PolicyStore:
    def __init__(self, path: str | Path, schema, *, k: Optional[KSpec] = None,
                 mandatory: Sequence[StoredVersion] = (), max_grant_s: int = 24 * 3600,
                 verify_cedar: bool = True, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.schema = schema
        self.k = k
        self.mandatory = tuple(mandatory)
        self.max_grant_s = int(max_grant_s)
        self.verify_cedar = verify_cedar
        self.clock = clock
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA_SQL + _triggers())
        self._timelines: dict[str, VersionTimeline] = {}
        for m in self.mandatory:
            if any(r.effect != "forbid" for r in m.ir.rules):
                raise PolicyStoreError("NOT_MANDATORY", f"{m.label} contains a permit rule")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "PolicyStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ versions
    def _check(self, owner: str, policy: PolicyArtifact) -> tuple[PolicyIR, Optional[StoredVersion]]:
        if policy.owner != owner:
            raise PolicyStoreError("OWNER_MISMATCH", f"{policy.policy_id} belongs to {policy.owner!r}, not {owner!r}")
        last = self.latest(owner)
        n = _n_of(policy.policy_id)
        expected = 1 if last is None else last.n + 1
        if n != expected:
            raise PolicyStoreError("BAD_SEQUENCE", f"{policy.policy_id}: next version of {owner!r} is v{expected}")
        if last is not None and policy.effective_from <= last.effective_from:
            raise PolicyStoreError("BAD_SEQUENCE", f"{policy.policy_id}: effective_from must be after "
                                                   f"{format_utc(last.effective_from)}")
        ir = PolicyIR.from_json(policy.ir)
        if ir.sha256() != policy.hash:
            raise PolicyStoreError("INTEGRITY", f"{policy.policy_id}: hash does not match the IR")
        typecheck(ir, self.schema)
        if self.verify_cedar and compile_cedar(policy.cedar, self.schema).canonical() != ir.canonical():
            raise PolicyStoreError("INTEGRITY", f"{policy.policy_id}: IR is not the compilation of the Cedar text")
        return ir, last

    def classify(self, owner: str, policy: PolicyArtifact) -> ChangeResult:
        """Kind and witness of a change, without writing (M14 asks the owner with the witness)."""
        ir, last = self._check(owner, policy)
        return classify_change(None if last is None else last.ir, ir, self.schema, self.k)

    def add_version(self, owner: str, policy: PolicyArtifact, *, retroactive_from: Optional[datetime] = None,
                    now: Optional[datetime] = None) -> ChangeResult:
        ir, last = self._check(owner, policy)
        ch = classify_change(None if last is None else last.ir, ir, self.schema, self.k)
        if retroactive_from is not None:
            if ch.kind != "expansion":
                raise PolicyStoreError("BAD_RETROACTIVE", f"{policy.policy_id} is a {ch.kind}; only an expansion "
                                                          "can be declared retroactive")
            if retroactive_from >= policy.effective_from:
                raise PolicyStoreError("BAD_RETROACTIVE", "retroactive_from must be before effective_from")
        label = version_label(policy.policy_id, policy.hash)
        change = {"kind": ch.kind, "witness": ch.witness,
                  "retroactive_from": format_utc(retroactive_from) if retroactive_from else None}
        stored = policy.model_copy(update={"change": type(policy.change).model_validate(change)})
        with self.db:
            self.db.execute(
                "INSERT INTO versions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (owner, _n_of(policy.policy_id), policy.policy_id, label, _ep(policy.effective_from),
                 _ep(retroactive_from) if retroactive_from else None, ch.kind,
                 json.dumps(ch.witness) if ch.witness is not None else None, policy.cedar,
                 ir.canonical(), policy.hash, stored.model_dump_json(), _ep(now or self.clock())))
        self._timelines.pop(owner, None)
        return ChangeResult(ch.kind, ch.witness, label, retroactive_from)

    def timeline(self, owner: str) -> VersionTimeline:
        tl = self._timelines.get(owner)
        if tl is None:
            rows = self.db.execute(
                "SELECT n, label, effective_from, retroactive_from, change_kind, cedar, ir_json, hash "
                "FROM versions WHERE owner = ? ORDER BY n", (owner,)).fetchall()
            tl = VersionTimeline(owner, [
                StoredVersion(owner, n, label, PolicyIR.from_json(json.loads(ir)), cedar, h,
                              _dt(ef), _dt(rf), kind)
                for n, label, ef, rf, kind, cedar, ir, h in rows])
            self._timelines[owner] = tl
        return tl

    def latest(self, owner: str) -> Optional[StoredVersion]:
        v = self.timeline(owner).versions
        return v[-1] if v else None

    def versions(self, owner: str) -> list[StoredVersion]:
        return list(self.timeline(owner).versions)

    def artifact(self, label_or_id: str) -> PolicyArtifact:
        row = self.db.execute("SELECT artifact_json FROM versions WHERE label = ? OR policy_id = ?",
                              (label_or_id, label_or_id)).fetchone()
        if row is None:
            raise PolicyStoreError("NO_POLICY", f"no version {label_or_id!r}")
        return PolicyArtifact.model_validate_json(row[0])

    def owners(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT owner FROM versions ORDER BY owner")]

    # ------------------------------------------------------------------ selection (Definition 3, Eq. 3)
    def effective(self, owner: str, t_access: datetime, t_record: datetime, *,
                  consumer: Optional[str] = None, stream: Optional[str] = None) -> Effective:
        tl = self.timeline(owner)
        grants = self.grants_for(owner, t_access, consumer=consumer, stream=stream, t_record=t_record)
        return Effective(tl.access_version(t_access), tl.record_version(t_access, t_record),
                         self.mandatory, tuple(grants))

    # ------------------------------------------------------------------ grants
    def register_device_key(self, owner: str, key_id: str, public_hex: str, *, now: Optional[datetime] = None) -> None:
        bytes.fromhex(public_hex)  # raises on bad hex
        with self.db:
            self.db.execute("INSERT INTO device_keys VALUES (?,?,?,?)",
                            (owner, key_id, public_hex, _ep(now or self.clock())))

    def _keys(self, owner: str) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT public_hex FROM device_keys WHERE owner = ?", (owner,))]

    def add_grant(self, g: Grant, *, now: Optional[datetime] = None, owner: Optional[str] = None) -> GrantResult:
        """Accept a signed grant or reject it (S3 replay, S4 expiry, too long, bad signature).

        `owner`, when given, is the owner the caller expects (the ticket's owner)."""
        now = now or self.clock()
        status, detail = "ACCEPTED", ""
        keys = self._keys(g.owner)
        if owner is not None and g.owner != owner:
            status, detail = "OWNER_MISMATCH", f"grant is for {g.owner!r}, expected {owner!r}"
        elif not keys:
            status, detail = "NO_KEY", f"no device key registered for {g.owner!r}"
        elif not any(verify_grant(g, k) for k in keys):
            status, detail = "BAD_SIGNATURE", "signature does not verify with any registered key"
        elif self.db.execute("SELECT 1 FROM grants WHERE grant_id = ? OR nonce = ?", (g.grant_id, g.nonce)).fetchone():
            status, detail = "REPLAY", "grant_id or nonce already used"
        elif g.expires_utc <= now:
            status, detail = "EXPIRED", f"expired at {format_utc(g.expires_utc)}"
        elif (g.expires_utc - now).total_seconds() > self.max_grant_s:
            status, detail = "TOO_LONG", f"lifetime above {self.max_grant_s} s"
        with self.db:
            if status == "ACCEPTED":
                self.db.execute("INSERT INTO grants VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (g.grant_id, g.owner, g.consumer, g.stream, _ep(g.record_interval.from_),
                                 _ep(g.record_interval.to), _ep(g.expires_utc), g.nonce, g.model_dump_json(),
                                 _ep(now)))
            else:
                self.db.execute("INSERT INTO grant_rejections (grant_id, owner, nonce, status, detail, at_utc) "
                                "VALUES (?,?,?,?,?,?)", (g.grant_id, g.owner, g.nonce, status, detail, _ep(now)))
        return GrantResult(status, g.grant_id, detail)

    def revoke(self, grant_id: str, *, now: Optional[datetime] = None) -> bool:
        """Append a tombstone. False if the grant was already revoked."""
        if not self.db.execute("SELECT 1 FROM grants WHERE grant_id = ?", (grant_id,)).fetchone():
            raise PolicyStoreError("UNKNOWN_GRANT", grant_id)
        if self.db.execute("SELECT 1 FROM revocations WHERE grant_id = ?", (grant_id,)).fetchone():
            return False
        with self.db:
            self.db.execute("INSERT INTO revocations VALUES (?,?)", (grant_id, _ep(now or self.clock())))
        return True

    def grants_for(self, owner: str, t_access: datetime, *, consumer: Optional[str] = None,
                   stream: Optional[str] = None, t_record: Optional[datetime] = None) -> list[Grant]:
        """Grants valid at t_access: accepted by then, not expired, not revoked by then;
        optionally only those for `consumer`, `stream` and covering `t_record`."""
        ta = _ep(t_access)
        q = ("SELECT g.grant_json FROM grants g LEFT JOIN revocations r ON r.grant_id = g.grant_id "
             "WHERE g.owner = ? AND g.added_utc <= ? AND g.expires_utc > ? "
             "AND (r.revoked_utc IS NULL OR r.revoked_utc > ?)")
        args: list = [owner, ta, ta, ta]
        if consumer is not None:
            q += " AND g.consumer = ?"
            args.append(consumer)
        if stream is not None:
            q += " AND g.stream = ?"
            args.append(stream)
        if t_record is not None:
            q += " AND g.from_utc <= ? AND g.to_utc > ?"
            args += [_ep(t_record), _ep(t_record)]
        q += " ORDER BY g.grant_id"
        return [Grant.model_validate_json(r[0]) for r in self.db.execute(q, args)]

    def rejections(self) -> list[dict]:
        cols = ("grant_id", "owner", "nonce", "status", "detail", "at_utc")
        return [dict(zip(cols, r)) for r in self.db.execute(
            "SELECT grant_id, owner, nonce, status, detail, at_utc FROM grant_rejections ORDER BY id")]


def add_versions(store: PolicyStore, owner: str, policies: Iterable[PolicyArtifact]) -> list[ChangeResult]:
    """Load gold policies in order (RQ1-RQ4); expansions are not retroactive."""
    return [store.add_version(owner, p) for p in policies]


__all__ = ["PolicyStore", "add_versions", "SCHEMA_SQL", "TABLES"]
