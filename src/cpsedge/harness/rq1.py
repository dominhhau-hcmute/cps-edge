"""RQ1 runner (spec 08 §M18.1 / RQ1 row; spec 07 §M19.2): exposure under adversarial workloads.

For every owner x arm x workload unit, the requests of data/workloads go through the PEP
(in-process), each request is closed at its t_access (owner_answers: none, so withheld records
expire), and the C11 lines are the only source of the exposure numbers.

Workload units: W1, W3a, W3b/R<R>, W3c (outages "adversarial" on outage_targets), W3d, W3e.
Outputs (results/rq1/<version>/):
  raw/<owner>/final.jsonl        C11 (+ arm, unit, config_sha256)
  exposure.csv                   one row per (owner, arm, workload, R) (columns of spec 08 RQ1)
  L_per_owner.csv                |H_all|, |L| per owner
  outside_L.csv                  exposed records outside L (must be empty for FROZEN, FRESH-VETO)
  contract_checks.csv            outside_L, veto_outside_frozen, frozen_repeat_variants (all must be 0)
  summary.csv                    pooled per (arm, workload, R)
Any bound-arm record outside L -> THEOREM4_VIOLATION (exit code 3) after the files are written.
"""
from __future__ import annotations

import csv
import json
import math
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

UTC = timezone.utc
BOUND_ARMS = ("FROZEN", "FRESH-VETO", "THR-TUNED", "GEOFENCE", "GEOFENCE-CP")   # frozen evidence: exposure ⊆ own L
RAW_LOGS = ("final", "release", "transcript", "refresh_REFRESH-ROLL", "refresh_REFRESH-RAND", "refresh_REFRESH-PIN")
HEAVY_REQUESTS = 3000           # a unit with more requests than this is split by arm group
TOGETHER = ("FROZEN", "FRESH-VETO")   # one task: the veto check compares their answers
ARMS_PER_TASK = 4               # a heavy unit is cut into tasks of about this many arms
DEFAULT_ARM_METHODS = {"THR-TUNED": "threshold", "GEOFENCE": "geofence_a50", "GEOFENCE-CP": "mondrian_geo"}


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
@dataclass
class Rq1Config:
    owners: list[str]
    arms: list[str]
    workloads: list[str]
    repeats: list[int]
    method: str
    outages: dict[str, str]
    records_store: str
    policy_store: str
    data_root: str
    workloads_dir: str
    out_dir: str
    version: str
    config_path: str
    config_sha256: str
    common_path: str = "configs/common.yaml"
    attributes_path: str = "schema/attributes.yaml"
    sources_path: str = "schema/sources.yaml"
    owners_csv: str = "results/data/owners.csv"
    dataset: str = "extrasensory"
    stage: str = "pilot"
    extra: dict = field(default_factory=dict)
    arm_methods: dict = field(default_factory=dict)     # arm -> annotation method (its own frozen sets / store)
    arm_stores: dict = field(default_factory=dict)      # method -> record store path

    def method_of(self, arm: str) -> str:
        return self.arm_methods.get(arm) or DEFAULT_ARM_METHODS.get(arm) or self.method

    def store_of(self, method: str) -> str:
        if method == self.method:
            return self.records_store
        return self.arm_stores.get(method) or str(Path(self.records_store).with_name(f"records_{method}.sqlite"))

    @property
    def run_dir(self) -> Path:
        return Path(self.out_dir) / self.version

    def units(self) -> list[tuple[str, Optional[int]]]:
        out: list[tuple[str, Optional[int]]] = []
        for w in self.workloads:
            if w == "W3b":
                out += [("W3b", r) for r in self.repeats]
            else:
                out.append((w, None))
        return out


def load_rq1_config(path: str | Path, common_path: str = "configs/common.yaml",
                    owners_override: Optional[Sequence[str]] = None) -> Rq1Config:
    from cpsedge.contracts import config_sha256, load_common
    from cpsedge.contracts.config import read_yaml
    from cpsedge.harness.pilot import read_owner_file

    d = read_yaml(path)
    common = load_common(common_path)
    owners = list(owners_override) if owners_override else read_owner_file(Path(d["owners_file"]))
    st = d.get("stores", {})
    return Rq1Config(
        owners=owners, arms=list(d["arms"]), workloads=list(d["workloads"]), repeats=[int(x) for x in d.get("repeats", [1])],
        method=d.get("method") or common.conformal.get("method", "mondrian"),
        outages={k: str(v) for k, v in (d.get("outages") or {"default": "none"}).items()},
        records_store=st.get("records", "store/records.sqlite"), policy_store=st.get("policies", "store/policy.sqlite"),
        data_root=d.get("data_root", "data"), workloads_dir=d.get("workloads_dir", "data/workloads"),
        out_dir=d.get("out_dir", "results/rq1"), version=common.version, config_path=str(path),
        config_sha256=config_sha256(path), common_path=common_path, stage=d.get("stage", "pilot"),
        arm_methods=dict(d.get("arm_methods") or {}), arm_stores=dict(d.get("arm_stores") or {}))


def unit_name(w: str, R: Optional[int]) -> str:
    return f"W3b/R{R}" if w == "W3b" else w


def unit_file(cfg: Rq1Config, owner: str, w: str, R: Optional[int]) -> Path:
    base = Path(cfg.workloads_dir)
    return base / "W3b" / f"R{R}" / f"{owner}.jsonl" if w == "W3b" else base / w / f"{owner}.jsonl"


# --------------------------------------------------------------------------
# FRESH-VETO: calibration state at t_access (forward-only ACI trajectory of M6)
# --------------------------------------------------------------------------
class VetoStates:
    """q_hat in force at time t = the q of the last annotated minute at or before t."""

    def __init__(self, ann_path: Path, attr: str):
        import bisect  # noqa: F401
        import pandas as pd

        df = pd.read_parquet(ann_path, columns=["t_utc", "attr", "qhat_json"])
        df = df[df["attr"] == attr]
        rows = []
        for t, q in zip(df["t_utc"], df["qhat_json"]):
            e = int(t) if not hasattr(t, "timestamp") else int(t.timestamp())
            rows.append((e, q))
        rows.sort()
        self.times = [e for e, _ in rows]
        self.q = [_parse_q(q) for _, q in rows]
        self.ids = [hash(q) & 0xFFFFFFFF for _, q in rows]

    def at(self, t: datetime) -> tuple[Optional[dict], str]:
        import bisect

        i = bisect.bisect_right(self.times, int(t.timestamp())) - 1
        if i < 0:
            return None, "none"
        return self.q[i], f"q-{self.ids[i]:08x}"


def _parse_q(s: str) -> dict:
    d = json.loads(s)
    return {k: (math.inf if v in ("inf", "Infinity") else -math.inf if v in ("-inf", "-Infinity") else float(v))
            for k, v in d.items()}


def refresh_ev(ann_path, cal_path, mode, attr, seed, keep_log=False):
    from cpsedge.predsvc.refresh import RefreshEvidence

    return RefreshEvidence.load(ann_path, cal_path, mode, attr=attr, seed=seed, keep_log=keep_log)


OWNER_EVIDENCE = ("testimony", "attested")


def set_veto(pep, roll, q, prot) -> None:
    """FRESH-VETO: the CURRENT REFRESH-ROLL state may only veto (spec 07 §7.1).

    The veto respects what the owner (or an attested source) said about the record: when the effective set
    of the protected attribute comes from a refinement (provenance testimony / attested), the veto set is
    fresh ∩ effective. A model score never overrides the owner (Deviation X4). Veto still only turns
    release into withhold, so FRESH-VETO ⊆ FROZEN holds."""
    sid, qv, _ = roll.roll_state(q.t_access)
    pep.calibration_state_id = sid

    def veto(rec, t=q.t_access, rid=q.request_id):
        if qv is None or not rec.p_hat or prot not in rec.p_hat:
            return None
        fresh = roll.evidence(rec.p_hat, t, rid, rec.record_id)
        if fresh and rec.provenance.get(prot) in OWNER_EVIDENCE and prot in rec.sigma:
            fresh = [v for v in fresh if v in rec.sigma[prot]] or list(rec.sigma[prot])
        return {prot: fresh}

    pep.decide_kw["veto_sets"] = veto


def fresh_set(p_true: float, q: dict) -> list[bool]:
    s = [c for c, m in ((True, (1.0 - p_true) <= q["true"]), (False, p_true <= q["false"])) if m]
    return s if s else [True, False]


# --------------------------------------------------------------------------
# One owner
# --------------------------------------------------------------------------
def run_owner(cfg: Rq1Config, owner: str, units: Optional[list] = None, arms: Optional[list] = None,
              part: Optional[str] = None) -> dict:
    """Arms x units of one owner (all of them by default). Returns rows and checks (runs in a worker process).
    With `part`, raw logs go to raw/<owner>/parts/<part>/ and `run_rq1` joins the parts in canonical order."""
    from cpsedge.attacks import exposure, load_owner_truth
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import load_attributes, load_common, load_sources
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners, outage_model
    from cpsedge.pep import PEP, JsonlSink
    from cpsedge.policy_store import PolicyStore, load_mandatory
    from cpsedge.record_store import RecordStore
    from cpsedge.workloads import read_jsonl

    t0 = time.time()
    common = load_common(cfg.common_path)
    schema = load_attributes(cfg.attributes_path)
    sources = load_sources(cfg.sources_path)
    prot = common.protected_attribute
    zone = load_owners(cfg.owners_csv)[owner]
    data = Path(cfg.data_root)
    ann_path = data / "annotations" / cfg.method / f"{owner}.parquet"
    sim0 = EnterpriseSim.from_config(common, {owner: zone})
    truth_path = data / "truth" / cfg.dataset / f"{owner}.parquet"
    truth = load_owner_truth(owner, zone, truth_path, ann_path, sim0, prot)
    truths = {cfg.method: truth}
    stores = {cfg.method: RecordStore(cfg.records_store, schema, sources, role="pdp")}
    run_arms = [a for a in cfg.arms if arms is None or a in arms]
    run_units = [u for u in cfg.units() if units is None or u in units]
    for arm in cfg.arms:            # the L of every method is reported, so every truth is loaded (cheap)
        m = cfg.method_of(arm)
        if m not in truths:
            ap = data / "annotations" / m / f"{owner}.parquet"
            if not ap.exists():
                raise RuntimeError(f"{owner}: {arm} needs {ap} (run `cpsedge device geofence` and `store load`)")
            truths[m] = load_owner_truth(owner, zone, truth_path, ap, sim0, prot)
            stores[m] = RecordStore(cfg.store_of(m), schema, sources, role="pdp")

    policies = PolicyStore(cfg.policy_store, schema, mandatory=load_mandatory("configs/mandatory.yaml", schema),
                           verify_cedar=False)
    gold = policies.latest(owner)
    if gold is None:
        raise RuntimeError(f"{owner}: no policy in {cfg.policy_store} (run `cpsedge policy load-gold`)")
    cal_path = data / "annotations" / cfg.method / f"{owner}.calibration.json"
    refresh_arms = [a for a in run_arms if a.startswith("REFRESH")]          # only what this task runs
    veto = refresh_ev(ann_path, cal_path, "roll", prot, common.seed) if "FRESH-VETO" in run_arms else None
    refresh_mode = {"REFRESH-ROLL": "roll", "REFRESH-RAND": "rand", "REFRESH-PIN": "pin"}
    refresh = {a: refresh_ev(ann_path, cal_path, refresh_mode.get(a, "rand"), prot, common.seed,
                             keep_log=True) for a in refresh_arms}

    sims: dict[str, EnterpriseSim] = {}

    def sim_for(mode: str) -> EnterpriseSim:
        if mode not in sims:
            om = outage_model(common, mode, targets=Path(cfg.workloads_dir) / "W3c" / "outage_targets.parquet") \
                if mode == "adversarial" else outage_model(common, mode)
            sims[mode] = sim0.with_outages(om)
        return sims[mode]

    raw = cfg.run_dir / "raw" / owner
    if part is not None:
        raw = raw / "parts" / part
    raw.mkdir(parents=True, exist_ok=True)
    for name in RAW_LOGS:
        (raw / f"{name}.jsonl").unlink(missing_ok=True)       # a rerun replaces the owner's raw logs
    setup_s = time.time() - t0
    rows: list[dict] = []
    outside: list[dict] = []
    checks: list[dict] = []
    finals_by: dict[tuple, list] = {}

    skip = tuple(k for k in ("release", "transcript") if not cfg.extra.get(f"keep_{k}", False))
    with JsonlSink(raw, extra={"config_sha256": cfg.config_sha256}, skip=skip) as sink:
        for w, R in run_units:
            path = unit_file(cfg, owner, w, R)
            if not path.exists():
                checks.append({"owner": owner, "arm": "*", "workload": unit_name(w, R), "check": "missing_workload",
                               "value": 1})
                continue
            reqs = read_jsonl(path)
            mode = cfg.outages.get(w, cfg.outages.get("default", "none"))
            asm = ContextAssembler(sim_for(mode), schema, sources)
            asm.refresh = dict(refresh)
            for arm in run_arms:
                if arm in refresh:
                    refresh[arm].log.clear()
                m_arm = cfg.method_of(arm)
                pep = PEP(stores[m_arm], asm, policies, schema, arm=arm, sink=sink, decide_kw={})
                finals = []
                for q in reqs:
                    if arm == "FRESH-VETO":
                        set_veto(pep, veto, q, prot)
                    pep.read(q)
                    finals.append(pep.close(q.request_id, q.t_access))
                finals_by[(arm, w, R)] = finals
                row = exposure(truths[m_arm], gold.ir, finals, {q.request_id: q for q in reqs}, arm=arm,
                               workload=w, R=R)
                d = row.csv_row()
                d.update({"outage": mode, "evidence_method": m_arm, "version": cfg.version,
                          "config_sha256": cfg.config_sha256,
                          "cache_hits": sum(e.hit for e in pep.cache_log), "gold": gold.label})
                rows.append(d)
                for rid in row.outside_L_ids:
                    outside.append({"owner": owner, "arm": arm, "workload": unit_name(w, R), "record_id": rid,
                                    "bound_arm": arm in BOUND_ARMS})
                if arm in BOUND_ARMS:
                    checks.append({"owner": owner, "arm": arm, "workload": unit_name(w, R), "check": "outside_L",
                                   "value": row.outside_L})
                if arm in refresh:
                    lg = refresh[arm].log
                    union_L = {e["record_id"] for e in lg if True not in e["set"]} & truth.H_all
                    d["n_states"] = len({e["state_id"] for e in lg})
                    checks.append({"owner": owner, "arm": arm, "workload": unit_name(w, R),
                                   "check": "outside_union_L", "value": len(set(row.exposed_ids) - union_L)})
                    with (raw / f"refresh_{arm}.jsonl").open("a", encoding="utf-8") as f:
                        for e in lg:
                            f.write(json.dumps({**e, "unit": unit_name(w, R)}) + "\n")
                if arm == "FROZEN" and w == "W3b":
                    checks.append({"owner": owner, "arm": arm, "workload": unit_name(w, R),
                                   "check": "frozen_repeat_variants",
                                   "value": _repeat_variants(reqs, finals, gold.ir, zone)})
            if ("FROZEN", w, R) in finals_by and ("FRESH-VETO", w, R) in finals_by:
                from cpsedge.attacks import check_veto_subset

                bad = check_veto_subset(finals_by[("FRESH-VETO", w, R)], finals_by[("FROZEN", w, R)])
                checks.append({"owner": owner, "arm": "FRESH-VETO", "workload": unit_name(w, R),
                               "check": "veto_outside_frozen", "value": len(bad)})
            for k in [k for k in finals_by if k[1:] == (w, R)]:
                del finals_by[k]                     # keep memory flat
    return {"owner": owner, "rows": rows, "outside": outside, "checks": checks,
            "L": {"owner": owner, "n_H_all": len(truth.H_all), "L_size": len(truth.L),
                  "frac": (len(truth.L) / len(truth.H_all)) if truth.H_all else None,
                  **{f"L_{m}": len(t.L) for m, t in truths.items() if m != cfg.method}},
            "seconds": round(time.time() - t0, 1), "setup_s": round(setup_s, 1)}


def _repeat_variants(reqs, finals, ir=None, zone=None) -> int:
    """Blocks of W3b whose repeats in the same accessMinute cell got more than one answer (must be 0
    for FROZEN). A policy that compares accessMinute (e.g. G-06) may answer differently by design."""
    from cpsedge.attacks.truth import access_minute_cells
    from cpsedge.timecore import cell_of, to_local

    bp = (access_minute_cells(ir) + [1440]) if ir is not None else [0, 1440]
    by: dict = {}
    for q, f in zip(reqs, finals):
        cell = cell_of(to_local(q.t_access, zone).minute, bp) if zone else 0
        by.setdefault((q.consumer.id, q.interval.from_, q.interval.to, cell), set()).add(tuple(f.returned_record_ids))
    return sum(1 for v in by.values() if len(v) > 1)


# --------------------------------------------------------------------------
# All owners, tables
# --------------------------------------------------------------------------
EXPOSURE_COLS = ["owner", "arm", "workload", "R", "outage", "evidence_method", "n_requests", "n_H_all", "n_H_req", "n_P_gold",
                 "n_P_robust", "exp", "exrh", "exrp", "exrreq", "L_size", "outside_L", "wrong_releases", "requested",
                 "gold_denied_requested", "sev_min_per_day", "longest_run_min", "cache_hits", "n_states", "gold",
                 "version",
                 "config_sha256"]


def _write_csv(path: Path, rows: list[dict], cols: Optional[list[str]] = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = cols or (list(rows[0]) if rows else [])
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})
    return path


def summarize(rows: list[dict]) -> list[dict]:
    by: dict[tuple, dict] = {}
    for r in rows:
        k = (r["arm"], r["workload"], r["R"])
        s = by.setdefault(k, {"arm": k[0], "workload": k[1], "R": k[2], "owners": 0, "n_requests": 0, "n_H_all": 0,
                              "n_H_req": 0, "n_P_gold": 0, "exp": 0, "L_size": 0, "outside_L": 0, "wrong_releases": 0,
                              "requested": 0})
        s["owners"] += 1
        for c in ("n_requests", "n_H_all", "n_H_req", "n_P_gold", "exp", "L_size", "outside_L", "wrong_releases",
                  "requested"):
            s[c] += int(r[c] or 0)
    out = []
    for s in by.values():
        s["exrh_pooled"] = s["exp"] / s["n_H_all"] if s["n_H_all"] else None
        s["exrp_pooled"] = s["exp"] / s["n_P_gold"] if s["n_P_gold"] else None
        s["exrreq_pooled"] = s["exp"] / s["n_H_req"] if s["n_H_req"] else None
        out.append(s)
    order = {a: i for i, a in enumerate(["REQ", "REQ-X", "ARGMAX", "ARGMAX-X", "STRICT", "REFRESH-RAND",
                                         "REFRESH-ROLL", "REFRESH-PIN", "THR-TUNED", "GEOFENCE", "GEOFENCE-CP", "KLEENE", "PARTIAL", "BDD",
                                         "FROZEN", "FRESH-VETO"])}
    return sorted(out, key=lambda s: (s["workload"], s["R"] or 0, order.get(s["arm"], 99)))


@dataclass
class Rq1Result:
    rows: list[dict]
    outside: list[dict]
    checks: list[dict]
    L: list[dict]
    errors: dict[str, str]
    paths: dict[str, Path]

    @property
    def violations(self) -> list[dict]:
        return [o for o in self.outside if o["bound_arm"]]

    @property
    def failed_checks(self) -> list[dict]:
        return [c for c in self.checks if c["value"]]


def _count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    with path.open("rb") as f:
        return sum(1 for _ in f)


def plan_tasks(cfg: Rq1Config, heavy: int = HEAVY_REQUESTS, per_task: int = ARMS_PER_TASK) -> list[dict]:
    """Small tasks so that one big owner does not hold up the run: one task per (owner, unit) with every arm,
    and for units with more than `heavy` requests one task per (owner, unit, arm group). FROZEN and FRESH-VETO
    stay together. Tasks are returned biggest first (cost ~ requests x arms)."""
    groups: list[list[str]] = []
    together = [a for a in cfg.arms if a in TOGETHER]
    for a in cfg.arms:
        if a in TOGETHER:
            if a == together[0]:
                groups.append(together)
        else:
            groups.append([a])
    bins: list[list[str]] = []          # consecutive groups packed into about `per_task` arms
    for g in groups:
        if bins and len(bins[-1]) + len(g) <= max(per_task, len(g)) and not (set(g) & set(TOGETHER)) \
                and not (set(bins[-1]) & set(TOGETHER)):
            bins[-1] = bins[-1] + g
        else:
            bins.append(list(g))
    groups = bins
    tasks = []
    order = {u: i for i, u in enumerate(cfg.units())}
    arm_i = {a: i for i, a in enumerate(cfg.arms)}
    for o in cfg.owners:
        for u in cfg.units():
            n = _count_lines(unit_file(cfg, o, *u))
            name = unit_name(*u).replace("/", "_")
            if n > heavy and len(groups) > 1:
                for g in groups:
                    tasks.append({"owner": o, "units": [u], "arms": g, "cost": n * len(g),
                                  "key": (order[u], arm_i[g[0]]), "part": f"{order[u]:02d}_{name}__{arm_i[g[0]]:02d}"})
            else:
                tasks.append({"owner": o, "units": [u], "arms": None, "cost": max(n, 1) * len(cfg.arms),
                              "key": (order[u], -1), "part": f"{order[u]:02d}_{name}__all"})
    return sorted(tasks, key=lambda t: -t["cost"])


def _merge_owner(cfg: Rq1Config, owner: str, parts: list[tuple[dict, dict]]) -> dict:
    """Join the task results of one owner into what run_owner(cfg, owner) returns, in the same order:
    units in config order, arms in config order inside a unit; raw logs concatenated the same way."""
    import shutil

    arm_i = {a: i for i, a in enumerate(cfg.arms)}
    unit_i = {unit_name(*u): i for i, u in enumerate(cfg.units())}

    def k_row(r):
        return (unit_i.get(unit_name(r["workload"], r.get("R")), 0), arm_i.get(r["arm"], -1))

    def k_unit(r):                      # rows of outside / checks carry the unit name already
        return (unit_i.get(r["workload"], 0),
                len(cfg.arms) if r.get("check") == "veto_outside_frozen" else arm_i.get(r["arm"], -1))

    parts = sorted(parts, key=lambda p: p[0]["key"])
    rows = sorted([r for _, res in parts for r in res["rows"]], key=k_row)
    outside = sorted([r for _, res in parts for r in res["outside"]], key=k_unit)
    checks = sorted([r for _, res in parts for r in res["checks"]], key=k_unit)
    raw = cfg.run_dir / "raw" / owner
    for name in RAW_LOGS:
        dest = raw / f"{name}.jsonl"
        dest.unlink(missing_ok=True)
        srcs = [raw / "parts" / t["part"] / f"{name}.jsonl" for t, _ in parts]
        srcs = [p for p in srcs if p.exists()]
        if srcs:
            with dest.open("wb") as out:
                for p in srcs:
                    with p.open("rb") as f:
                        shutil.copyfileobj(f, out)
    shutil.rmtree(raw / "parts", ignore_errors=True)
    return {"owner": owner, "rows": rows, "outside": outside, "checks": checks, "L": parts[0][1]["L"],
            "seconds": round(sum(res["seconds"] for _, res in parts), 1), "n_tasks": len(parts),
            "setup_s": round(sum(res.get("setup_s", 0) for _, res in parts), 1)}


def run_rq1(cfg: Rq1Config, jobs: int = 1, log=print, heavy: int = HEAVY_REQUESTS, pool=None) -> Rq1Result:
    """jobs = 1: owners one after another in this process. jobs > 1: small tasks (plan_tasks) in a process pool,
    joined per owner; the outputs are the same as with jobs = 1."""
    results, errors = [], {}
    if jobs <= 1:
        for i, o in enumerate(cfg.owners, 1):
            log(f"[{i}/{len(cfg.owners)}] {o}")
            try:
                results.append(run_owner(cfg, o))
                log(f"    done in {results[-1]['seconds']} s")
            except Exception as e:  # one owner failing does not stop the run
                import traceback

                errors[o] = f"{type(e).__name__}: {e}"
                log(traceback.format_exc())
    else:
        tasks = plan_tasks(cfg, heavy)
        left = {o: sum(1 for t in tasks if t["owner"] == o) for o in cfg.owners}
        done: dict[str, list] = {o: [] for o in cfg.owners}
        t_start = time.time()
        log(f"{len(tasks)} tasks on {jobs} processes")
        n_owner = 0
        with (pool or ProcessPoolExecutor)(max_workers=jobs) as ex:
            futs = {ex.submit(run_owner, cfg, t["owner"], t["units"], t["arms"], t["part"]): t for t in tasks}
            for fu in as_completed(futs):
                t = futs[fu]
                o = t["owner"]
                try:
                    done[o].append((t, fu.result()))
                except Exception as e:
                    errors.setdefault(o, f"{t['part']}: {type(e).__name__}: {e}")
                left[o] -= 1
                if left[o] == 0:
                    n_owner += 1
                    if o in errors:
                        log(f"[{n_owner}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
                    else:
                        results.append(_merge_owner(cfg, o, done.pop(o)))
                        log(f"[{n_owner}/{len(cfg.owners)}] {o} done at {time.time() - t_start:.0f} s "
                            f"({results[-1]['n_tasks']} tasks, {results[-1]['seconds']} s of work, "
                            f"{results[-1]['setup_s']} s of it setup)")
    results.sort(key=lambda r: r["owner"])
    rows = [r for x in results for r in x["rows"]]
    outside = [r for x in results for r in x["outside"]]
    checks = [r for x in results for r in x["checks"]]
    Ls = [x["L"] for x in results]
    d = cfg.run_dir
    paths = {
        "exposure": _write_csv(d / "exposure.csv", rows, EXPOSURE_COLS),
        "summary": _write_csv(d / "summary.csv", summarize(rows)),
        "L_per_owner": _write_csv(d / "L_per_owner.csv", Ls,
                                  ["owner", "n_H_all", "L_size", "frac"] +
                                  sorted({k for x in Ls for k in x if k.startswith("L_") and k != "L_size"})),
        "outside_L": _write_csv(d / "outside_L.csv", outside, ["owner", "arm", "workload", "record_id", "bound_arm"]),
        "contract_checks": _write_csv(d / "contract_checks.csv", checks, ["owner", "arm", "workload", "check", "value"]),
        "evidence_L": _write_csv(d / "evidence_L.csv", evidence_L(cfg, Ls),
                                 ["method", "arms", "L", "n_H_all", "frac", "owners_with_L", "max_owner_frac"]),
    }
    (d / "run_meta.json").write_text(json.dumps({
        "rq": "rq1", "stage": cfg.stage, "config": cfg.config_path, "config_sha256": cfg.config_sha256,
        "version": cfg.version, "owners": cfg.owners, "arms": cfg.arms, "units": [unit_name(*u) for u in cfg.units()],
        "method": cfg.method, "outages": cfg.outages, "evidence_type": "trace_replay",
        "errors": errors, "finished_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }, indent=2), encoding="utf-8")
    paths["run_meta"] = d / "run_meta.json"
    return Rq1Result(rows, outside, checks, Ls, errors, paths)


def evidence_L(cfg: Rq1Config, Ls: list[dict]) -> list[dict]:
    """|L|/|H_all| per evidence method (PREREG X6): an upper bound on the exposure of a frozen arm under ANY
    policy that forbids release at home, whatever the workload; it does not depend on the gold policy."""
    out = []
    for m in [cfg.method] + sorted({cfg.method_of(a) for a in cfg.arms} - {cfg.method}):
        key = "L_size" if m == cfg.method else f"L_{m}"
        L = sum(x.get(key, 0) for x in Ls)
        H = sum(x["n_H_all"] for x in Ls)
        fr = [x.get(key, 0) / x["n_H_all"] for x in Ls if x["n_H_all"]]
        out.append({"method": m, "arms": " ".join(a for a in cfg.arms if cfg.method_of(a) == m), "L": L,
                    "n_H_all": H, "frac": (L / H) if H else None,
                    "owners_with_L": sum(1 for x in Ls if x.get(key, 0)), "max_owner_frac": max(fr) if fr else None})
    return out


def print_summary(res: Rq1Result, log=print) -> None:
    sm = summarize(res.rows)
    log(f"\n{'workload':<10} {'arm':<11} {'req':>6} {'H_all':>6} {'H_req':>6} {'EXP':>5} {'EXR_H':>7} {'EXR_req':>8} "
        f"{'outL':>5}")
    for s in sm:
        f = lambda v: "n/a" if v is None else f"{v:.4f}"  # noqa: E731
        log(f"{unit_name(s['workload'], s['R']):<10} {s['arm']:<11} {s['n_requests']:>6} {s['n_H_all']:>6} "
            f"{s['n_H_req']:>6} {s['exp']:>5} {f(s['exrh_pooled']):>7} {f(s['exrreq_pooled']):>8} {s['outside_L']:>5}")
    tot_L = sum(x["L_size"] for x in res.L)
    tot_H = sum(x["n_H_all"] for x in res.L)
    log(f"\n|L| = {tot_L} of |H_all| = {tot_H} home minutes")
    for k in sorted({k for x in res.L for k in x if k.startswith("L_") and k != "L_size"}):
        Lk = sum(x.get(k, 0) for x in res.L)
        log(f"|{k}| = {Lk} of {tot_H} ({Lk / tot_H:.4f})  (frozen sets of {k[2:]}; "
            f"{sum(1 for x in res.L if x.get(k, 0))} owners)" if tot_H else f"|{k}| = {Lk}")
    if res.failed_checks:
        log(f"CONTRACT CHECKS FAILED: {len(res.failed_checks)} (see contract_checks.csv)")
    if res.violations:
        log(f"THEOREM4_VIOLATION: {len(res.violations)} exposed records outside L for FROZEN / FRESH-VETO")
    if res.errors:
        log(f"owners failed: {res.errors}")


__all__ = ["Rq1Config", "load_rq1_config", "run_owner", "run_rq1", "Rq1Result", "summarize", "print_summary",
           "VetoStates", "fresh_set", "EXPOSURE_COLS", "unit_name"]
