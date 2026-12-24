"""Worlds the service runs on (RQ6).

example_world()   the paper's running example (owner `an`, phi1, Tuesday 2026-11-03 08:00-15:00 with the frozen
                  atHome sets of spec 09 §9.1); S1-S13 run on it, like the module tests, but through the service.
clone_world()     the latency grid (chosen 2026-11-28): N owners, each a COPY of one confirmatory ExtraSensory owner's
                  real frozen ACI sets (data/annotations/aci): clone k copies base owner k mod B, day by day, at the
                  same LOCAL minute of day (base zone -> Asia/Ho_Chi_Minh), starting at a different base day for
                  every round over the bases; the real scores go with the sets (FRESH-VETO). Sampling gaps of the
                  base of at most `gap_fill_min` minutes are filled with the previous set of the same day (sensor
                  dropouts); longer gaps stay gaps (n_records is logged per request). Policy: n_rules rules per
                  owner. Copies: latency only, never used for claims about data (PREREG §2).
synthetic_world() a generated home/away day pattern instead of real sets (tests, fallback).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

UTC = timezone.utc
ZONE = "Asia/Ho_Chi_Minh"


@dataclass
class World:
    schema: object
    sources: object
    records: object           # RecordStore, role admin (the service opens it as "pdp")
    policies: object          # PolicyStore
    assembler: object         # ContextAssembler
    owners: list
    start: datetime           # first record (UTC)
    days: int
    n_rules: int = 2


def _ann(rid: str, t: datetime, s: list):
    from cpsedge.contracts import Annotation
    from cpsedge.timecore import format_utc

    return Annotation.model_validate({
        "record_id": rid, "attr": "atHome", "set": s, "provenance": "estimated", "method": "aci",
        "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
        "model": "predsvc-rq6/synthetic", "created_utc": format_utc(t)})


def _scores(s: list) -> dict:
    p = 0.40 if len(s) == 2 else (0.95 if s == [True] else 0.03)
    return {"atHome": {"true": p, "false": round(1 - p, 2)}}


def athome_pattern(local_min: int, offset: int) -> list:
    """Home 19:00-07:30 (shifted by offset minutes), away in between, 15-minute 'both' transitions."""
    m = (local_min - offset) % 1440
    if 450 <= m < 465 or 1125 <= m < 1140:
        return [True, False]
    return [False] if 465 <= m < 1125 else [True]


def rules_policy(owner: str, n_rules: int):
    """(cedar, PolicyIR): n_rules - 1 permit windows tiling 08:00-18:00 on working days, + forbid atHome."""
    from cpsedge.compiler import PolicyIR, Rule

    k = max(1, n_rules - 1)
    lo, hi = 480, 1080
    cuts = [lo + (hi - lo) * i // k for i in range(k + 1)]
    rules, cedar = [], []
    for i in range(k):
        a, b = cuts[i], cuts[i + 1]
        rules.append(Rule(f"policy{i}", "permit", {"op": "in_role", "role": "supervisor"},
                          {"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "work"},
                                                 {"op": "cmp", "attr": "minute", "rel": ">=", "val": a},
                                                 {"op": "cmp", "attr": "minute", "rel": "<", "val": b}]},
                          action="read"))
        cedar.append(f'permit (principal in Role::"supervisor", action == Action::"read", resource)\n'
                     f'when {{ context.dayType == "work" && context.minute >= {a} && context.minute < {b} }};')
    rules.append(Rule(f"policy{k}", "forbid", {"op": "const", "val": True}, {"op": "bool", "attr": "atHome"},
                      action="read"))
    cedar.append('forbid (principal, action == Action::"read", resource)\nwhen { context.atHome };')
    return "\n\n".join(cedar) + "\n", PolicyIR(tuple(rules))


def synthetic_world(root: Path, n_owners: int, days: int, n_rules: int, *, schema=None, sources=None,
                    start_day: str = "2026-11-02", seed: int = 20261106, rebuild: bool = False) -> World:
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import Record, load_attributes, load_sources
    from cpsedge.enterprise_sim import EnterpriseSim
    from cpsedge.policy_store import PolicyStore, make_artifact
    from cpsedge.record_store import RecordStore
    from cpsedge.contracts.records import record_id_of
    from cpsedge.timecore import format_utc

    schema = schema or load_attributes("schema/attributes.yaml")
    sources = sources or load_sources("schema/sources.yaml")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    owners = [f"syn{i:04d}" for i in range(n_owners)]
    start = (datetime.fromisoformat(start_day + "T00:00:00") - timedelta(hours=7)).replace(tzinfo=UTC)
    rpath = root / f"records_n{n_owners}_d{days}.sqlite"
    ppath = root / f"policies_n{n_owners}_r{n_rules}.sqlite"
    done = rpath.with_suffix(".done")
    if rebuild:
        for p in (rpath, ppath, done):
            p.unlink(missing_ok=True)
    rs = RecordStore(rpath, schema, sources, role="admin")
    if not done.exists():
        dev = rs.as_role("device")
        for o in owners:
            off = int(hashlib.sha256(f"{seed}/{o}".encode()).hexdigest()[:4], 16) % 61 - 30
            items = []
            for i in range(days * 1440):
                t = start + timedelta(minutes=i)
                s = athome_pattern((i % 1440), off)
                rid = record_id_of(o, "location", t)
                rec = Record.model_validate({"record_id": rid, "owner": o, "stream": "location",
                                             "t_utc": format_utc(t), "payload": {"lat": 10.78, "lon": 106.70}})
                items.append((rec, [_ann(rid, t, s)], _scores(s)))
                if len(items) >= 5000:
                    dev.put_many(items)
                    items = []
            if items:
                dev.put_many(items)
        done.write_text("ok\n")
    ps = PolicyStore(ppath, schema, verify_cedar=False)
    cedar, ir = rules_policy("x", n_rules)
    for o in owners:
        if ps.latest(o) is None:
            ps.add_version(o, make_artifact(o, 1, start - timedelta(days=1), cedar, schema, ir=ir))
    ent = EnterpriseSim(seed, {o: ZONE for o in owners}, 2026)
    return World(schema, sources, rs, ps, ContextAssembler(ent, schema, sources), owners, start, days, n_rules)


def base_days(ann, zone: str, gap_fill_min: int = 10) -> list[dict]:
    """Annotation rows of one owner -> [{local minute: (set, p_true)}] per local day, gaps <= gap_fill_min filled."""
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(zone)
    days: dict = {}
    for t, st, p in zip(ann["t_utc"], ann["set"], ann["p_hat"]):
        lt = datetime.fromtimestamp(int(t), tz)
        vals = sorted({v == "true" if isinstance(v, str) else bool(v) for v in st}, reverse=True)
        p = float(p) if p is not None and p == p else 0.5          # missing score: neutral (no veto signal)
        days.setdefault(lt.date(), {})[lt.hour * 60 + lt.minute] = (vals or [True, False], p)
    out = []
    for d in sorted(days):
        m = days[d]
        keys = sorted(m)
        for a, b in zip(keys, keys[1:]):
            if 1 < b - a <= gap_fill_min + 1:
                for k in range(a + 1, b):
                    m[k] = m[a]
        out.append(m)
    return out


def clone_world(root: Path, n_owners: int, days: int, n_rules: int, *, owners_file: str, annotations_dir: str,
                owners_csv: str, gap_fill_min: int = 10, schema=None, sources=None, start_day: str = "2026-11-02",
                seed: int = 20261106, read=None) -> World:
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import Record, load_attributes, load_sources
    from cpsedge.contracts.records import record_id_of
    from cpsedge.enterprise_sim import EnterpriseSim
    from cpsedge.enterprise_sim.sim import load_owners
    from cpsedge.policy_store import PolicyStore, make_artifact
    from cpsedge.record_store import RecordStore
    from cpsedge.timecore import format_utc

    if read is None:
        from cpsedge.predsvc.runner import _read as read
    schema = schema or load_attributes("schema/attributes.yaml")
    sources = sources or load_sources("schema/sources.yaml")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    bases = [ln.strip() for ln in Path(owners_file).read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    zones = load_owners(owners_csv, included_only=False)
    owners = [f"clone{i:04d}" for i in range(n_owners)]
    start = (datetime.fromisoformat(start_day + "T00:00:00") - timedelta(hours=7)).replace(tzinfo=UTC)
    rpath = root / f"records_es_n{n_owners}_d{days}_g{gap_fill_min}.sqlite"
    ppath = root / f"policies_es_n{n_owners}_r{n_rules}.sqlite"
    done = rpath.with_suffix(".done")
    rs = RecordStore(rpath, schema, sources, role="admin")
    if not done.exists():
        cache: dict = {}
        dev = rs.as_role("device")
        manifest = []
        for k, o in enumerate(owners):
            b = bases[k % len(bases)]
            if b not in cache:
                cache[b] = base_days(read(Path(annotations_dir) / f"{b}.parquet"), zones.get(b, ZONE), gap_fill_min)
            bd = cache[b]
            if not bd:
                continue
            shift = k // len(bases)
            items = []
            for d in range(days):
                day = bd[(d + shift) % len(bd)]
                for minute, (st, p) in sorted(day.items()):
                    t = start + timedelta(days=d, minutes=minute)
                    rid = record_id_of(o, "location", t)
                    rec = Record.model_validate({"record_id": rid, "owner": o, "stream": "location",
                                                 "t_utc": format_utc(t), "payload": {"lat": 10.78, "lon": 106.70}})
                    items.append((rec, [_ann(rid, t, st)], {"atHome": {"true": p, "false": round(1 - p, 6)}}))
                    if len(items) >= 5000:
                        dev.put_many(items)
                        items = []
            if items:
                dev.put_many(items)
            manifest.append(f"{o}\t{b}\t{shift}")
        (root / f"records_es_n{n_owners}_d{days}_g{gap_fill_min}.clones.tsv").write_text(
            "clone\tbase\tday_shift\n" + "\n".join(manifest) + "\n", encoding="utf-8")
        done.write_text("ok\n")
    ps = PolicyStore(ppath, schema, verify_cedar=False)
    cedar, ir = rules_policy("x", n_rules)
    for o in owners:
        if ps.latest(o) is None:
            ps.add_version(o, make_artifact(o, 1, start - timedelta(days=1), cedar, schema, ir=ir))
    ent = EnterpriseSim(seed, {o: ZONE for o in owners}, 2026)
    return World(schema, sources, rs, ps, ContextAssembler(ent, schema, sources), owners, start, days, n_rules)


def example_world(schema, sources, *, mandatory=(), with_cedar: bool = False, ir=None, cedar: str = "",
                  athome_fn=None, day: str = "2026-11-03", start: str = "08:00", end: str = "15:00",
                  store_path: str = ":memory:") -> World:
    """Owner `an` with phi1 (pass cedar + ir from tests/running_example.py)."""
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import Record
    from cpsedge.contracts.records import record_id_of
    from cpsedge.enterprise_sim import EnterpriseSim
    from cpsedge.policy_store import PolicyStore, make_artifact
    from cpsedge.record_store import RecordStore
    from cpsedge.timecore import Interval, format_utc, iter_records

    def utc(hhmm: str) -> datetime:
        return (datetime.fromisoformat(f"{day}T{hhmm}:00") - timedelta(hours=7)).replace(tzinfo=UTC)

    rs = RecordStore(store_path, schema, sources, role="admin")
    items = []
    for t in iter_records(Interval(utc(start), utc(end))):
        local_min = (t.hour * 60 + t.minute + 7 * 60) % 1440
        s = athome_fn(local_min)
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {"lat": 10.78, "lon": 106.70}})
        items.append((rec, [_ann(r, t, s)], _scores(s)))
    rs.as_role("device").put_many(items)
    ps = PolicyStore(":memory:", schema, verify_cedar=with_cedar, mandatory=list(mandatory))
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), cedar, schema,
                                       ir=None if with_cedar else ir))
    ent = EnterpriseSim(20261106, {"an": ZONE}, 2026, roster_overrides={"an": []})
    return World(schema, sources, rs, ps, ContextAssembler(ent, schema, sources), ["an"], utc(start), 1)


__all__ = ["World", "clone_world", "synthetic_world", "example_world", "rules_policy", "athome_pattern", "base_days"]
_ = Optional
