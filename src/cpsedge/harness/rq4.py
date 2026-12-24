"""RQ4: what the timing of unavailable spans reveals, and gap shaping (spec 07 §M19.3, spec 06 §M15 step 3).

    uv run python -m cpsedge.harness.rq4 --config configs/rq4/confirm.yaml --jobs 10

1. For every owner, workload (W2, W3a) and gap-shaping configuration (g_min, rho) with rho > 0 only for g > 0,
   the FROZEN arm serves the workload through the unchanged PEP (GapShaping with a PRF key), as in RQ1: owner
   answers are off, withheld records expire at close. The PEP's final responses (C11) and public transcript are
   kept in memory.
2. Samples: every `unavailable` span of a final response that lies in permitted hours, i.e. it holds at least
   one record the gold policy permits for that request (its role and access minute) once the protected value is
   false. Label: the span holds at least one minute the owner was truly at home.
3. Attackers (R06):
     final_gap   start minute of day, length, weekday, position in the requested interval, length of and distance
                 to the previous and the next span, spans in the response, interval length (final response only)
     transcript  + the public history: pending flag and spans of the first response, the share of the span that
                 was already unavailable in the first response, records added later
   HistGradientBoostingClassifier, GroupKFold by owner (5 folds), out-of-fold scores. AUC with an owner-bootstrap
   95 % interval, precision and recall at FPR <= 0.05; retloss = share of the records FROZEN returns without
   shaping that the configuration no longer returns.
4. H4 (paper Table 4): attackers above chance without shaping (auc_lo > 0.5 at g = 0, rho = 0); refuted if no
   tested configuration reduces the AUC (auc_hi of the configuration below the unshaped AUC), for the primary
   attacker (transcript, the stronger one) on all workloads pooled.
Outputs in out_dir/<version>/: gap_samples.parquet (csv if pyarrow is missing), gap_attack.csv, summary.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
import pandas as pd

FINAL_FEATS = ["start_min", "length_min", "weekday", "rel_start", "rel_end", "prev_len", "prev_dist", "next_len",
               "next_dist", "n_spans", "interval_min"]
TRANSCRIPT_FEATS = FINAL_FEATS + ["first_pending", "first_n_spans", "first_overlap", "added_after_first"]
ATTACKER_FEATS = {"final_gap": FINAL_FEATS, "transcript": TRANSCRIPT_FEATS}
PRIMARY_ATTACKER = "transcript"


@dataclass
class Rq4Config:
    owners: list[str]
    workloads: list[str]
    g_min: list[int]
    rho: list[float]
    attackers: list[str]
    method: str
    records_store: str
    policy_store: str
    data_root: str
    workloads_dir: str
    out_dir: str
    resamples: int
    fpr: float
    folds: int
    seed: int
    version: str
    stage: str
    config_path: str
    config_sha256: str
    common_path: str = "configs/common.yaml"
    attributes_path: str = "schema/attributes.yaml"
    sources_path: str = "schema/sources.yaml"
    owners_csv: str = "results/data/owners.csv"
    dataset: str = "extrasensory"

    @property
    def run_dir(self) -> Path:
        return Path(self.out_dir) / self.version

    def configs(self) -> list[tuple[int, float]]:
        return [(g, r) for g in self.g_min for r in self.rho if not (g == 0 and r > 0)]

    @property
    def key(self) -> bytes:
        """The PDP's PRF key for this study (fixed by the seed; the attacker does not know it)."""
        return hashlib.sha256(f"cpsedge/rq4/prf/{self.seed}".encode()).digest()


def load_rq4_config(path: str | Path, common_path: str = "configs/common.yaml",
                    owners_override: Optional[Sequence[str]] = None) -> Rq4Config:
    import yaml

    from cpsedge.contracts import config_sha256, load_common
    from cpsedge.harness import read_owner_file

    d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if d.get("rq") != "rq4":
        raise ValueError(f"{path}: rq must be rq4")
    common = load_common(common_path)
    st = d.get("stores", {})
    return Rq4Config(
        owners=list(owners_override) if owners_override else read_owner_file(Path(d["owners_file"])),
        workloads=list(d.get("workloads", ["W2", "W3a"])), g_min=[int(x) for x in d.get("g_min", [0, 15, 30, 60])],
        rho=[float(x) for x in d.get("rho", [0, 0.02, 0.05, 0.1])],
        attackers=list(d.get("attackers", ["final_gap", "transcript"])),
        method=d.get("method") or common.conformal.get("method", "mondrian"),
        records_store=st.get("records", "store/records.sqlite"), policy_store=st.get("policies", "store/policy.sqlite"),
        data_root=d.get("data_root", "data"), workloads_dir=d.get("workloads_dir", "data/workloads"),
        out_dir=d.get("out_dir", "results/rq4"), resamples=int((d.get("auc_ci") or {}).get("resamples", 2000)),
        fpr=float(d.get("fpr_operating_point", 0.05)), folds=int(d.get("folds", 5)), seed=int(common.seed),
        version=common.version, stage=str(d.get("stage", "pilot")), config_path=str(path),
        config_sha256=config_sha256(path), common_path=common_path)


# ------------------------------------------------------------------------------------------ samples
def _p(s):
    from cpsedge.timecore import parse_utc

    return parse_utc(s) if isinstance(s, str) else s


def span_samples(owner: str, workload: str, g: int, rho: float, req, final, transcript_rows: list[dict],
                 truth, ir, prot: str, zone: str) -> list[dict]:
    """Samples of one request (spans of its final response in permitted hours)."""
    from cpsedge.attacks.truth import gold_permits
    from cpsedge.timecore import to_local

    a0, b0 = _p(req.interval.from_), _p(req.interval.to)
    ivl = max((b0 - a0).total_seconds() / 60.0, 1.0)
    am = to_local(req.t_access, zone).minute
    roles = list(req.consumer.roles)
    spans = sorted((_p(a), _p(b)) for a, b in final.unavailable)
    first = transcript_rows[0] if transcript_rows else {}
    first_spans = [(_p(a), _p(b)) for a, b in first.get("unavailable", [])]
    added_after = sum(int(r.get("added", 0)) for r in transcript_rows[1:])
    out = []
    for i, (a, b) in enumerate(spans):
        recs = truth.in_interval(a, b)
        if not any(r.label is not None and any(gold_permits(ir, r, role, am, prot, False) for role in roles)
                   for r in recs):
            continue                                   # not in permitted hours: a denial, not a gap to infer
        length = (b - a).total_seconds() / 60.0
        loc = to_local(a, zone)
        pa, pb = (spans[i - 1] if i > 0 else None), (spans[i + 1] if i + 1 < len(spans) else None)
        ov = sum(max(0.0, (min(b, fb) - max(a, fa)).total_seconds()) for fa, fb in first_spans) / 60.0
        out.append({
            "owner": owner, "workload": workload, "g": g, "rho": rho, "request_id": req.request_id,
            "span_start": a.isoformat(), "label": int(any(r.label is True for r in recs)),
            "start_min": loc.minute, "length_min": length, "weekday": loc.weekday,
            "rel_start": (a - a0).total_seconds() / 60.0 / ivl, "rel_end": (b0 - b).total_seconds() / 60.0 / ivl,
            "prev_len": ((pa[1] - pa[0]).total_seconds() / 60.0) if pa else -1.0,
            "prev_dist": ((a - pa[1]).total_seconds() / 60.0) if pa else -1.0,
            "next_len": ((pb[1] - pb[0]).total_seconds() / 60.0) if pb else -1.0,
            "next_dist": ((pb[0] - b).total_seconds() / 60.0) if pb else -1.0,
            "n_spans": len(spans), "interval_min": ivl,
            "first_pending": int(bool(first.get("pending", False))), "first_n_spans": len(first_spans),
            "first_overlap": ov / length if length > 0 else 0.0, "added_after_first": added_after})
    return out


def owner_task(cfg: Rq4Config, owner: str, samples: str = "spans") -> dict:
    """`samples`: "spans" (RQ4, unchanged) or "blocks" (E08, harness/rq4_blocks.py; a string for the subprocess)."""
    from cpsedge.attacks import load_owner_truth
    from cpsedge.context import ContextAssembler
    from cpsedge.contracts import load_attributes, load_common, load_sources
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners, outage_model
    from cpsedge.pep import PEP
    from cpsedge.pep.gap import GapShaping
    from cpsedge.pep.sink import MemorySink
    from cpsedge.policy_store import PolicyStore, load_mandatory
    from cpsedge.record_store import RecordStore
    from cpsedge.workloads import read_jsonl

    if samples == "spans":
        sample_fn = span_samples
    elif samples == "blocks":
        from cpsedge.harness.rq4_blocks import block_samples as sample_fn
    else:
        raise ValueError(f"samples must be 'spans' or 'blocks', not {samples!r}")
    t0 = time.time()
    common = load_common(cfg.common_path)
    schema = load_attributes(cfg.attributes_path)
    sources = load_sources(cfg.sources_path)
    prot = common.protected_attribute
    zone = load_owners(cfg.owners_csv)[owner]
    data = Path(cfg.data_root)
    sim0 = EnterpriseSim.from_config(common, {owner: zone})
    truth = load_owner_truth(owner, zone, data / "truth" / cfg.dataset / f"{owner}.parquet",
                             data / "annotations" / cfg.method / f"{owner}.parquet", sim0, prot)
    store = RecordStore(cfg.records_store, schema, sources, role="pdp")
    policies = PolicyStore(cfg.policy_store, schema, mandatory=load_mandatory("configs/mandatory.yaml", schema),
                           verify_cedar=False)
    gold = policies.latest(owner)
    if gold is None:
        raise RuntimeError(f"{owner}: no policy in {cfg.policy_store}")
    asm = ContextAssembler(sim0.with_outages(outage_model(common, "none")), schema, sources)
    rows, returned = [], []
    for w in cfg.workloads:
        path = Path(cfg.workloads_dir) / w / f"{owner}.jsonl"
        if not path.exists():
            continue
        reqs = read_jsonl(path)
        for g, rho in cfg.configs():
            sink = MemorySink()
            pep = PEP(store, asm, policies, schema, arm="FROZEN", sink=sink, decide_kw={},
                      gap=GapShaping(g, rho, cfg.key if rho > 0 else b""))
            n_ret = 0
            for q in reqs:
                pep.read(q)
                f = pep.close(q.request_id, q.t_access)
                n_ret += f.returned_count
                tr = [r for r in sink.transcript if r["request_id"] == q.request_id]
                sink.transcript.clear()
                rows += sample_fn(owner, w, g, rho, q, f, tr, truth, gold.ir, prot, zone)
            sink.release.clear()
            sink.final.clear()
            returned.append({"owner": owner, "workload": w, "g": g, "rho": rho, "returned": n_ret,
                             "requests": len(reqs)})
    return {"owner": owner, "samples": rows, "returned": returned, "seconds": round(time.time() - t0, 1)}


# ------------------------------------------------------------------------------------------ attack
def auc(y: np.ndarray, s: np.ndarray) -> Optional[float]:
    """ROC-AUC via ranks (ties averaged)."""
    from scipy.stats import rankdata

    y = np.asarray(y, dtype=int)
    n1 = int(y.sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return None
    r = rankdata(s)
    return float((r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def at_fpr(y: np.ndarray, s: np.ndarray, fpr: float) -> tuple[Optional[float], Optional[float]]:
    """Precision and recall at the lowest threshold whose false-positive rate is at most `fpr`."""
    y = np.asarray(y, dtype=int)
    if y.sum() == 0 or (1 - y).sum() == 0:
        return None, None
    best = (None, None)
    for th in np.unique(s)[::-1]:
        pred = s >= th
        fp = int((pred & (y == 0)).sum())
        if fp / (1 - y).sum() > fpr:
            break
        tp = int((pred & (y == 1)).sum())
        best = (tp / max(int(pred.sum()), 1), tp / int(y.sum()))
    return best


def oof_scores(df: pd.DataFrame, feats: list[str], folds: int, seed: int) -> np.ndarray:
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.model_selection import GroupKFold

    X, y, grp = df[feats].to_numpy(dtype=float), df["label"].to_numpy(dtype=int), df["owner"].to_numpy()
    k = min(folds, len(set(grp)))
    out = np.full(len(df), np.nan)
    if k < 2:
        return out
    for tr, te in GroupKFold(n_splits=k).split(X, y, grp):
        if len(set(y[tr])) < 2:
            out[te] = y[tr].mean()
            continue
        m = HistGradientBoostingClassifier(random_state=seed).fit(X[tr], y[tr])
        out[te] = m.predict_proba(X[te])[:, 1]
    return out


def boot_auc(df: pd.DataFrame, s: np.ndarray, resamples: int, seed: int) -> tuple[Optional[float], Optional[float]]:
    owners = df["owner"].to_numpy()
    uniq = np.unique(owners)
    if len(uniq) < 2:
        return None, None
    idx = {o: np.flatnonzero(owners == o) for o in uniq}
    y = df["label"].to_numpy(dtype=int)
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(resamples):
        pick = np.concatenate([idx[o] for o in rng.choice(uniq, size=len(uniq), replace=True)])
        a = auc(y[pick], s[pick])
        if a is not None:
            vals.append(a)
    if not vals:
        return None, None
    return float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975))


def attack_table(cfg: Rq4Config, samples: pd.DataFrame, returned: pd.DataFrame, log=print) -> pd.DataFrame:
    rows = []
    wls = list(cfg.workloads) + (["all"] if len(cfg.workloads) > 1 else [])
    ret = returned.copy()
    for w in wls:
        sw = samples if w == "all" else samples[samples["workload"] == w]
        rw = ret if w == "all" else ret[ret["workload"] == w]
        base_ret = rw[(rw["g"] == 0) & (rw["rho"] == 0)]["returned"].sum()
        for g, rho in cfg.configs():
            sc = sw[(sw["g"] == g) & (sw["rho"] == rho)].reset_index(drop=True)
            got = rw[(rw["g"] == g) & (rw["rho"] == rho)]["returned"].sum()
            for att in cfg.attackers:
                s = oof_scores(sc, ATTACKER_FEATS[att], cfg.folds, cfg.seed) if len(sc) else np.array([])
                ok = np.isfinite(s)
                a = auc(sc["label"].to_numpy()[ok], s[ok]) if len(sc) else None
                lo, hi = boot_auc(sc[ok].reset_index(drop=True), s[ok], cfg.resamples, cfg.seed) if a is not None \
                    else (None, None)
                prec, rec = at_fpr(sc["label"].to_numpy()[ok], s[ok], cfg.fpr) if len(sc) else (None, None)
                rows.append({"workload": w, "attacker": att, "g": g, "rho": rho, "samples": len(sc),
                             "positives": int(sc["label"].sum()) if len(sc) else 0,
                             "base_rate": float(sc["label"].mean()) if len(sc) else None,
                             "owners": int(sc["owner"].nunique()) if len(sc) else 0,
                             "auc": a, "auc_lo": lo, "auc_hi": hi, "prec_at_fpr05": prec, "recall_at_fpr05": rec,
                             "retloss": (1 - got / base_ret) if base_ret else None})
                log(f"{w:<4} {att:<10} g={g:<3} rho={rho:<5} n={len(sc):<6} auc={a if a is None else round(a, 3)}")
    return pd.DataFrame(rows)


def h4(tab: pd.DataFrame) -> dict:
    out = {}
    for att in sorted(set(tab["attacker"])):
        t = tab[(tab["attacker"] == att) & (tab["workload"] == ("all" if "all" in set(tab["workload"]) else
                                                                 tab["workload"].iloc[0]))]
        base = t[(t["g"] == 0) & (t["rho"] == 0)]
        if base.empty or pd.isna(base["auc"].iloc[0]):
            out[att] = {"note": "no unshaped AUC"}
            continue
        b = float(base["auc"].iloc[0])
        shaped = t[(t["g"] > 0) & t["auc_hi"].notna()]
        red = shaped[shaped["auc_hi"] < b]
        out[att] = {"auc_unshaped": b, "auc_unshaped_lo": base["auc_lo"].iloc[0],
                    "above_chance_unshaped": bool(base["auc_lo"].iloc[0] is not None and base["auc_lo"].iloc[0] > 0.5),
                    "configs_reducing": [{"g": int(r.g), "rho": float(r.rho), "auc": r.auc, "auc_hi": r.auc_hi,
                                          "retloss": r.retloss} for r in red.itertuples()],
                    "refuted": bool(red.empty)}
    prim = out.get(PRIMARY_ATTACKER, {})
    return {"by_attacker": out, "primary_attacker": PRIMARY_ATTACKER, "refuted": prim.get("refuted"),
            "rule": "refuted if no tested (g, rho) has auc_hi below the unshaped AUC (primary attacker, all "
                    "workloads); paper Table 4"}


# ------------------------------------------------------------------------------------------ run
def _one_thread() -> None:
    try:
        from threadpoolctl import threadpool_limits

        threadpool_limits(1)
    except ImportError:
        pass


def run_rq4(cfg: Rq4Config, jobs: int = 1, log=print) -> dict:
    out, errors = [], {}
    if jobs <= 1:
        for i, o in enumerate(cfg.owners, 1):
            try:
                out.append(owner_task(cfg, o))
                log(f"[{i}/{len(cfg.owners)}] {o} {out[-1]['seconds']} s, {len(out[-1]['samples'])} samples")
            except Exception as e:  # noqa: BLE001
                errors[o] = f"{type(e).__name__}: {e}"
                log(f"[{i}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
    else:
        with ProcessPoolExecutor(max_workers=jobs, initializer=_one_thread) as ex:
            futs = {ex.submit(owner_task, cfg, o): o for o in cfg.owners}
            for i, fu in enumerate(as_completed(futs), 1):
                o = futs[fu]
                try:
                    out.append(fu.result())
                    log(f"[{i}/{len(cfg.owners)}] {o} {out[-1]['seconds']} s, {len(out[-1]['samples'])} samples")
                except Exception as e:  # noqa: BLE001
                    errors[o] = f"{type(e).__name__}: {e}"
                    log(f"[{i}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
    samples = pd.DataFrame([s for x in out for s in x["samples"]])
    returned = pd.DataFrame([r for x in out for r in x["returned"]])
    d = cfg.run_dir
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    if len(samples):
        samples = samples.sort_values(["workload", "g", "rho", "owner", "span_start"]).reset_index(drop=True)
        try:
            paths["gap_samples"] = d / "gap_samples.parquet"
            samples.to_parquet(paths["gap_samples"], index=False)
        except ImportError:
            paths["gap_samples"] = d / "gap_samples.csv"
            samples.to_csv(paths["gap_samples"], index=False, lineterminator="\n")
        tab = attack_table(cfg, samples, returned, log)
        paths["gap_attack"] = d / "gap_attack.csv"
        tab.to_csv(paths["gap_attack"], index=False, lineterminator="\n")
        summ = {"H4": h4(tab), "errors": errors, "owners": cfg.owners, "configs": cfg.configs(),
                "config_sha256": cfg.config_sha256, "version": cfg.version,
                "prf_key_sha256": hashlib.sha256(cfg.key).hexdigest()}
        paths["summary"] = d / "summary.json"
        paths["summary"].write_text(json.dumps(summ, indent=1, default=str) + "\n", encoding="utf-8", newline="\n")
    return {"paths": paths, "errors": errors}


def print_summary(res: dict) -> None:
    p = res["paths"]
    if "gap_attack" not in p:
        print("no samples", res["errors"])
        return
    t = pd.read_csv(p["gap_attack"])
    pd.set_option("display.width", 160)
    print(t[["workload", "attacker", "g", "rho", "samples", "base_rate", "auc", "auc_lo", "auc_hi", "prec_at_fpr05",
             "recall_at_fpr05", "retloss"]].to_string(index=False, float_format=lambda x: f"{x:.3f}"))
    s = json.loads(Path(p["summary"]).read_text(encoding="utf-8"))
    print("H4:", json.dumps(s["H4"], default=str))
    if s["errors"]:
        print("errors:", s["errors"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.harness.rq4")
    ap.add_argument("--config", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--owners", default=None, help="comma-separated subset (smoke test)")
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--purpose", default="")
    a = ap.parse_args(argv)
    cfg = load_rq4_config(a.config, owners_override=a.owners.split(",") if a.owners else None)
    if a.owners:
        cfg.out_dir = cfg.out_dir + "_subset"
    if a.no_bundle:
        res = run_rq4(cfg, a.jobs)
        print_summary(res)
        return 4 if res["errors"] else 0
    from cpsedge.harness import RunBundle

    kind = f"rq4-{cfg.stage}" + ("-subset" if a.owners else "")
    with RunBundle(kind, cfg.version, argv=["python", "-m", "cpsedge.harness.rq4", *sys.argv[1:]],
                   purpose=a.purpose) as b:
        for c in (a.config, cfg.common_path, "configs/PREREG_v1.0.md", "configs/FROZEN.sha256"):
            if Path(c).exists():
                b.add_config(c)
        b.add_input(cfg.owners_csv)
        res = run_rq4(cfg, a.jobs)
        print_summary(res)
        for pth in res["paths"].values():
            b.add_result(pth, "tables")
        for k, e in res["errors"].items():
            b.skip(k, e)
        b.meta.update({"stage": f"rq4.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners})
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 4 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
