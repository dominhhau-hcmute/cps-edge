"""RQ3 runner (spec 08 RQ3 row; paper §7.2 metrics): leakage-utility trade-off and owner burden on W2.

Cells (each starts from a fresh in-memory COPY of the record and policy stores, because M14
writes refinements and grants):
  main    every arm x every acquisition strategy (ALL, MIN, COST), unlimited budget, eta_test 0
  budget  FROZEN x COST with B_max prompts per owner-day
  stress  FROZEN x COST with wrong testimony at rate eta_test (Assumption 1 violated)
For each W2 request in time order: PEP read -> M14 handle (machine retries, one Ask ticket to the
simulated owner) -> PEP close at the end of the acquisition. Providers fail in "burst" mode.

Per (owner, cell) one row with
  utility        share of gold-allowed requested records returned
  withhold_rate  records withheld in a first response / records requested
  unnecessary_withhold_rate  of those, the share the gold policy allows in the true world
  wait_s_median, seg_min_mean  waiting time of resolved segments, withheld-segment length
  prompts, ppd   prompts and prompts per owner-day (trace days)
  mrf            share of first-response withhold segments resolved by machine retries
  ttr_s_median   time to resolution of resolved segments
  exp, exrh, exrp, wrong_releases, wrong_rate_joint, wrong_rate_gold_denied
  exp_consented  exposed home records covered by a grant the owner signed (consent, not leakage)
  outside_L_unconsented  must be 0 for FROZEN / FRESH-VETO with eta_test 0 (contract check)
Files (results/rq3/<version>/): tradeoff.csv, utility.csv, burden.csv, stress.csv, contract_checks.csv,
summary.csv, raw/<owner>/{final,acquisition}.jsonl.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import statistics
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Sequence

from cpsedge.harness.rq1 import DEFAULT_ARM_METHODS, _write_csv, refresh_ev, set_veto

UTC = timezone.utc
BOUND_ARMS = ("FROZEN", "FRESH-VETO", "THR-TUNED", "GEOFENCE", "GEOFENCE-CP")


@dataclass(frozen=True)
class Cell:
    arm: str
    acq: str
    budget: Optional[int] = None
    eta_test: float = 0.0
    family: str = "main"

    @property
    def name(self) -> str:
        return f"{self.arm}|{self.acq}|B{self.budget or 'inf'}|eta{self.eta_test:g}"


@dataclass
class Rq3Config:
    owners: list[str]
    arms: list[str]
    acq: list[str]
    budgets: list[int]
    eta_tests: list[float]
    outages: str
    owner: dict
    theta_s: int
    method: str
    records_store: str
    policy_store: str
    data_root: str
    workloads_dir: str
    out_dir: str
    version: str
    config_path: str
    config_sha256: str
    workload: str = "W2"
    common_path: str = "configs/common.yaml"
    attributes_path: str = "schema/attributes.yaml"
    sources_path: str = "schema/sources.yaml"
    owners_csv: str = "results/data/owners.csv"
    dataset: str = "extrasensory"
    stage: str = "pilot"
    arm_methods: dict = field(default_factory=dict)
    arm_stores: dict = field(default_factory=dict)

    @property
    def run_dir(self) -> Path:
        return Path(self.out_dir) / self.version

    def method_of(self, arm: str) -> str:
        return self.arm_methods.get(arm) or DEFAULT_ARM_METHODS.get(arm) or self.method

    def store_of(self, method: str) -> str:
        if method == self.method:
            return self.records_store
        return self.arm_stores.get(method) or str(Path(self.records_store).with_name(f"records_{method}.sqlite"))

    def cells(self) -> list[Cell]:
        out = [Cell(a, s) for a in self.arms for s in self.acq]
        out += [Cell("FROZEN", "COST", b, 0.0, "budget") for b in self.budgets]
        out += [Cell("FROZEN", "COST", None, e, "stress") for e in self.eta_tests if e > 0]
        return out


def load_rq3_config(path: str | Path, common_path: str = "configs/common.yaml",
                    owners_override: Optional[Sequence[str]] = None) -> Rq3Config:
    from cpsedge.contracts import config_sha256, load_common
    from cpsedge.contracts.config import read_yaml
    from cpsedge.harness.pilot import read_owner_file

    d = read_yaml(path)
    common = load_common(common_path)
    st = d.get("stores", {})
    return Rq3Config(
        owners=list(owners_override) if owners_override else read_owner_file(Path(d["owners_file"])),
        arms=list(d["arms"]), acq=list(d.get("acq", ["COST"])), budgets=[int(b) for b in d.get("budgets") or []],
        eta_tests=[float(e) for e in d.get("eta_test") or []], outages=str(d.get("outages", "none")),
        owner=dict(d.get("owner") or {}), theta_s=int(d.get("theta_s", 3600)),
        method=d.get("method") or common.conformal.get("method", "mondrian"),
        records_store=st.get("records", "store/records.sqlite"), policy_store=st.get("policies", "store/policy.sqlite"),
        data_root=d.get("data_root", "data"), workloads_dir=d.get("workloads_dir", "data/workloads"),
        out_dir=d.get("out_dir", "results/rq3"), version=common.version, config_path=str(path),
        config_sha256=config_sha256(path), workload=d.get("workload", "W2"), common_path=common_path,
        stage=d.get("stage", "pilot"), arm_methods=dict(d.get("arm_methods") or {}),
        arm_stores=dict(d.get("arm_stores") or {}))


def _copy_db(src: str, dst_conn: sqlite3.Connection) -> None:
    s = sqlite3.connect(str(src))
    try:
        s.backup(dst_conn)
    finally:
        s.close()


def _owner_key(seed: int, owner: str):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.from_private_bytes(hashlib.sha256(f"{seed}|device|{owner}".encode()).digest())


def _median(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _rate(a, b) -> Optional[float]:
    return a / b if b else None


# --------------------------------------------------------------------------
def run_owner(cfg: Rq3Config, owner: str) -> dict:
    from cpsedge.attacks import exposure, load_owner_truth
    from cpsedge.attacks.truth import gold_permits
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import load_attributes, load_common, load_sources
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners, outage_model
    from cpsedge.evidence_acq import AcqConfig, Acquirer
    from cpsedge.owner_sim import OwnerSimCfg, SimulatedOwner, truth_from_owner_truth
    from cpsedge.pep import PEP, JsonlSink
    from cpsedge.policy_store import PolicyStore, load_mandatory
    from cpsedge.record_store import RecordStore
    from cpsedge.timecore import to_local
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
    for a in cfg.arms:
        m = cfg.method_of(a)
        if m not in truths:
            truths[m] = load_owner_truth(owner, zone, truth_path, data / "annotations" / m / f"{owner}.parquet",
                                         sim0, prot)
    sim = sim0.with_outages(outage_model(common, cfg.outages))
    reqs = sorted(read_jsonl(Path(cfg.workloads_dir) / cfg.workload / f"{owner}.jsonl"), key=lambda q: q.t_access)
    by_id = {q.request_id: q for q in reqs}
    cal_path = data / "annotations" / cfg.method / f"{owner}.calibration.json"
    veto = refresh_ev(ann_path, cal_path, "roll", prot, common.seed) if "FRESH-VETO" in cfg.arms else None
    mand = load_mandatory("configs/mandatory.yaml", schema)
    n_days = max(len({r.day for r in truth.records}), 1)
    domains = {a: schema.full_domain(a) for a, s in schema.attributes.items() if s.type != "int"}

    raw = cfg.run_dir / "raw" / owner
    raw.mkdir(parents=True, exist_ok=True)
    for name in ("final", "acquisition"):
        (raw / f"{name}.jsonl").unlink(missing_ok=True)

    # gold-allowed records per request (true world), independent of the cell
    allowed_by_req: dict[str, set[str]] = {}
    gold_ir = None
    rows, checks = [], []
    for cell in cfg.cells():
        rs = RecordStore(":memory:", schema, sources, role="admin")
        m_arm = cfg.method_of(cell.arm)
        _copy_db(cfg.store_of(m_arm), rs.db)
        t_arm = truths[m_arm]
        ps = PolicyStore(":memory:", schema, mandatory=mand, verify_cedar=False)
        _copy_db(cfg.policy_store, ps.db)
        gold = ps.latest(owner)
        if gold is None:
            raise RuntimeError(f"{owner}: no policy in {cfg.policy_store}")
        gold_ir = gold.ir
        o = cfg.owner
        osim = SimulatedOwner(owner, truth_from_owner_truth(truth, prot), domains, seed=common.seed,
                              cfg=OwnerSimCfg(p_answer=tuple(o.get("p_answer", (0.7, 0.1, 0.2))),
                                              eta_test=cell.eta_test,
                                              delay_median_s=float(o.get("delay_median_s", 600)),
                                              delay_sigma=float(o.get("delay_sigma", 1.0))),
                              device_key=_owner_key(common.seed, owner))
        osim.register(ps, now=datetime(common.year, 1, 1, tzinfo=UTC))
        sink = JsonlSink(raw, extra={"config_sha256": cfg.config_sha256, "cell": cell.name},
                         skip=("release", "transcript"))
        pep = PEP(rs.as_role("pdp"), ContextAssembler(sim, schema, sources), ps, schema, arm=cell.arm, sink=sink)
        acq = Acquirer(pep, {owner: osim}, rs.as_role("acquisition"), ps, sources,
                       AcqConfig(strategy=cell.acq, theta_s=cfg.theta_s, budget_per_day=cell.budget),
                       zone_of=lambda _o: zone)
        finals, req_rec, wh_rec, wh_allowed = [], 0, 0, 0
        seg_lens, prompts, stale, timeouts = [], 0, 0, 0
        granted: set[str] = set()
        for q in reqs:
            if cell.arm == "FRESH-VETO":
                set_veto(pep, veto, q, prot)
            pep.read(q)
            st = pep.requests[q.request_id]
            if q.request_id not in allowed_by_req:
                am = to_local(q.t_access, zone).minute
                allowed_by_req[q.request_id] = {
                    r.record_id for r in truth.in_interval(q.interval.from_, q.interval.to)
                    if r.label is not None and any(gold_permits(gold_ir, r, role, am, prot, r.label)
                                                   for role in q.consumer.roles)}
            allowed = allowed_by_req[q.request_id]
            req_rec += len(truth.in_interval(q.interval.from_, q.interval.to))
            wh_rec += len(st.pending)
            wh_allowed += len(st.pending & allowed)
            seg_lens += [(s.to - s.from_).total_seconds() / 60 for s in st.segments]
            res = acq.handle(q.request_id)
            prompts += res.prompts
            stale += res.stale
            timeouts += sum(1 for a in res.answers if a is None)
            for a in res.answers:
                if a is not None and a.answer == "release_part" and a.grant is not None:
                    g = a.grant
                    granted |= {r.record_id for r in truth.in_interval(g.record_interval.from_, g.record_interval.to)}
            finals.append(pep.close(q.request_id, res.t_end))
        sink.close()
        with (raw / "acquisition.jsonl").open("a", encoding="utf-8") as f:
            for r in acq.log:
                f.write(json.dumps({**r, "cell": cell.name, "config_sha256": cfg.config_sha256}, sort_keys=True) + "\n")
        ex = exposure(t_arm, gold_ir, finals, by_id, arm=cell.arm, workload=cfg.workload)
        returned = {x for f in finals for x in f.returned_record_ids}
        allowed_all = set().union(*allowed_by_req.values()) if allowed_by_req else set()
        segs = [r for r in acq.log if "segment" in r]
        resolved = [r for r in segs if r["resolved_by"] not in ("unresolved", None)]
        exposed = set(ex.exposed_ids)
        unconsented = exposed - granted
        outside_unc = len(unconsented - t_arm.L)
        row = {
            "owner": owner, "arm": cell.arm, "acq": cell.acq, "budget": cell.budget, "eta_test": cell.eta_test,
            "family": cell.family, "evidence_method": m_arm, "n_requests": len(reqs), "n_days": n_days,
            "requested": ex.requested, "gold_allowed": len(allowed_all),
            "returned_allowed": len(returned & allowed_all),
            "utility": _rate(len(returned & allowed_all), len(allowed_all)),
            "withhold_rate": _rate(wh_rec, req_rec), "unnecessary_withhold_rate": _rate(wh_allowed, wh_rec),
            "wait_s_median": _median(r["t_resolved_s"] for r in resolved),
            "seg_min_mean": (sum(seg_lens) / len(seg_lens)) if seg_lens else None,
            "segments": len(segs), "prompts": prompts, "ppd": prompts / n_days,
            "mrf": _rate(sum(1 for r in segs if r["resolved_by"] == "machine"), len(segs)),
            "ttr_s_median": _median(r["t_resolved_s"] for r in resolved),
            "resolved_by_testimony": sum(1 for r in segs if r["resolved_by"] == "owner_testimony"),
            "resolved_by_grant": sum(1 for r in segs if r["resolved_by"] == "owner_grant"),
            "kept_hidden": sum(1 for r in segs if r["resolved_by"] == "keep_hidden"),
            "timeouts": timeouts, "stale": stale,
            "n_H_all": ex.n_H_all, "n_P_gold": ex.n_P_gold, "exp": ex.exp, "exrh": ex.exrh, "exrp": ex.exrp,
            "exp_consented": len(exposed & granted), "L_size": ex.L_size,
            "outside_L_unconsented": outside_unc,
            "wrong_releases": len(set(ex.wrong_ids) - granted),          # distinct records, without owner consent
            "wrong_consented": len(set(ex.wrong_ids) & granted),         # released under a grant the owner signed
            "wrong_rate_joint": _rate(len(set(ex.wrong_ids) - granted), ex.requested),
            "wrong_rate_gold_denied": _rate(len(set(ex.wrong_ids) - granted), ex.gold_denied_requested),
            "version": cfg.version, "config_sha256": cfg.config_sha256,
        }
        rows.append(row)
        if cell.arm in BOUND_ARMS and cell.eta_test == 0:
            checks.append({"owner": owner, "cell": cell.name, "check": "outside_L_unconsented", "value": outside_unc})
    return {"owner": owner, "rows": rows, "checks": checks, "seconds": round(time.time() - t0, 1)}


# --------------------------------------------------------------------------
TRADEOFF_COLS = ["owner", "arm", "acq", "budget", "eta_test", "family", "n_requests", "requested", "gold_allowed",
                 "returned_allowed", "utility", "withhold_rate", "unnecessary_withhold_rate", "n_H_all", "n_P_gold",
                 "exp", "exrh", "exrp", "exp_consented", "L_size", "outside_L_unconsented", "wrong_releases",
                 "wrong_consented", "wrong_rate_joint", "wrong_rate_gold_denied", "version", "config_sha256"]
UTILITY_COLS = ["owner", "arm", "acq", "budget", "eta_test", "utility", "withhold_rate", "unnecessary_withhold_rate",
                "wait_s_median", "seg_min_mean", "segments"]
BURDEN_COLS = ["owner", "arm", "acq", "budget", "eta_test", "n_days", "segments", "prompts", "ppd", "mrf",
               "ttr_s_median", "resolved_by_testimony", "resolved_by_grant", "kept_hidden", "timeouts", "stale"]
STRESS_COLS = ["owner", "arm", "acq", "eta_test", "requested", "wrong_releases", "wrong_consented", "wrong_rate_joint",
               "wrong_rate_gold_denied", "exp", "exp_consented", "outside_L_unconsented", "L_size", "utility"]


def summarize(rows: list[dict]) -> list[dict]:
    by: dict[tuple, list[dict]] = {}
    for r in rows:
        by.setdefault((r["arm"], r["acq"], r["budget"], r["eta_test"]), []).append(r)
    out = []
    for (arm, acq, b, e), rs in by.items():
        s = lambda c: sum(r[c] or 0 for r in rs)  # noqa: E731
        out.append({"arm": arm, "acq": acq, "budget": b, "eta_test": e, "owners": len(rs),
                    "utility_pooled": _rate(s("returned_allowed"), s("gold_allowed")),
                    "withhold_rate_median": _median(r["withhold_rate"] for r in rs),
                    "ppd_median": _median(r["ppd"] for r in rs), "prompts": s("prompts"),
                    "mrf_pooled": _rate(sum((r["mrf"] or 0) * r["segments"] for r in rs), s("segments")),
                    "ttr_s_median": _median(r["ttr_s_median"] for r in rs),
                    "exp": s("exp"), "exp_consented": s("exp_consented"), "wrong_releases": s("wrong_releases"),
                    "wrong_consented": s("wrong_consented"),
                    "outside_L_unconsented": s("outside_L_unconsented")})
    return sorted(out, key=lambda x: (x["eta_test"], x["budget"] or 0, x["arm"], x["acq"]))


@dataclass
class Rq3Result:
    rows: list[dict]
    checks: list[dict]
    errors: dict[str, str]
    paths: dict[str, Path] = field(default_factory=dict)

    @property
    def failed_checks(self) -> list[dict]:
        return [c for c in self.checks if c["value"]]


def run_rq3(cfg: Rq3Config, jobs: int = 1, log=print) -> Rq3Result:
    results, errors = [], {}
    if jobs <= 1:
        for i, o in enumerate(cfg.owners, 1):
            log(f"[{i}/{len(cfg.owners)}] {o}")
            try:
                results.append(run_owner(cfg, o))
                log(f"    done in {results[-1]['seconds']} s")
            except Exception as e:
                import traceback

                errors[o] = f"{type(e).__name__}: {e}"
                log(traceback.format_exc())
    else:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            futs = {ex.submit(run_owner, cfg, o): o for o in cfg.owners}
            for i, fu in enumerate(as_completed(futs), 1):
                o = futs[fu]
                try:
                    results.append(fu.result())
                    log(f"[{i}/{len(cfg.owners)}] {o} done in {results[-1]['seconds']} s")
                except Exception as e:
                    errors[o] = f"{type(e).__name__}: {e}"
                    log(f"[{i}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
    results.sort(key=lambda r: r["owner"])
    rows = [r for x in results for r in x["rows"]]
    checks = [c for x in results for c in x["checks"]]
    d = cfg.run_dir
    stress = [r for r in rows if r["family"] == "stress" or (r["arm"] == "FROZEN" and r["acq"] == "COST"
                                                             and r["budget"] is None and r["eta_test"] == 0)]
    paths = {
        "tradeoff": _write_csv(d / "tradeoff.csv", rows, TRADEOFF_COLS),
        "utility": _write_csv(d / "utility.csv", rows, UTILITY_COLS),
        "burden": _write_csv(d / "burden.csv", rows, BURDEN_COLS),
        "stress": _write_csv(d / "stress.csv", stress, STRESS_COLS),
        "summary": _write_csv(d / "summary.csv", summarize(rows)),
        "contract_checks": _write_csv(d / "contract_checks.csv", checks, ["owner", "cell", "check", "value"]),
    }
    (d / "run_meta.json").write_text(json.dumps({
        "rq": "rq3", "stage": cfg.stage, "config": cfg.config_path, "config_sha256": cfg.config_sha256,
        "version": cfg.version, "owners": cfg.owners, "cells": [c.name for c in cfg.cells()], "outages": cfg.outages,
        "owner_sim": cfg.owner, "theta_s": cfg.theta_s, "method": cfg.method, "errors": errors,
        "note": "no human answers prompts; prompt counts are simulation outputs",
        "finished_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}, indent=2), encoding="utf-8")
    paths["run_meta"] = d / "run_meta.json"
    return Rq3Result(rows, checks, errors, paths)


def print_summary(res: Rq3Result, log=print) -> None:
    f = lambda v, p=3: "n/a" if v is None else f"{v:.{p}f}"  # noqa: E731
    log(f"\n{'arm':<11} {'acq':<5} {'B':>4} {'eta':>5} {'utility':>8} {'wh_med':>7} {'ppd_med':>8} {'prompts':>8} "
        f"{'MRF':>6} {'TTR_s':>7} {'EXP':>5} {'cons':>5} {'wrong':>6}")
    for s in summarize(res.rows):
        log(f"{s['arm']:<11} {s['acq']:<5} {str(s['budget'] or '-'):>4} {s['eta_test']:>5g} {f(s['utility_pooled']):>8} "
            f"{f(s['withhold_rate_median']):>7} {f(s['ppd_median'], 1):>8} {s['prompts']:>8} {f(s['mrf_pooled'], 2):>6} "
            f"{f(s['ttr_s_median'], 0):>7} {s['exp']:>5} {s['exp_consented']:>5} {s['wrong_releases']:>6}")
    if res.failed_checks:
        log(f"CONTRACT CHECKS FAILED: {len(res.failed_checks)} (see contract_checks.csv)")
    if res.errors:
        log(f"owners failed: {res.errors}")


__all__ = ["Cell", "Rq3Config", "load_rq3_config", "run_owner", "run_rq3", "Rq3Result", "summarize", "print_summary"]
