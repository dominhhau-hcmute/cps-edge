"""E08 (exploratory): RQ4 with targets fixed BEFORE gap shaping (spec E08).

    uv run python -m cpsedge.harness.rq4_blocks --config configs/explore/e08/rq4_blocks.yaml --jobs 10

Target unit: the part of a request's interval inside one UTC-aligned 15-minute cell (a W2 request of 5 minutes gives one
5-minute block), kept only in permitted hours (some labelled record the gold permits for the request's role and access
minute once the protected value is false, as `span_samples`). The set of blocks depends on the requests and the truth
only, not on (g, rho), so every configuration scores the same blocks and AUCs can be compared paired by owner.
Label: some minute of the block is truly at home (r.label is True); a negative block may hold unlabelled minutes.
Features come from the shaped final response; see BLOCK_FINAL / BLOCK_TRANSCRIPT.

Outputs in out_dir/<version>/: blocks.parquet (row level: keep on the lab PC, never in a bundle), E08_auc.csv,
E08_paired.csv, summary.json. Reading: the minute of day and the weekday already say something about "at home", so the
AUC at (0, 0) is NOT "information from the gaps"; read the paired difference to (0, 0) beside retloss.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

BLOCK_FINAL = ["masked_frac", "longest_span_min", "dist_span_min", "n_spans", "rel_pos", "start_min", "weekday"]
BLOCK_TRANSCRIPT = BLOCK_FINAL + ["first_pending", "first_masked_frac", "added_after_first"]
BLOCK_ATTACKERS = {"final_gap": BLOCK_FINAL, "transcript": BLOCK_TRANSCRIPT}
KEY = ["owner", "workload", "request_id", "block_start"]
CELL = timedelta(minutes=15)
UTC = timezone.utc


def _p(s):
    from cpsedge.timecore import parse_utc
    return parse_utc(s) if isinstance(s, str) else s


def _overlap_min(a: datetime, b: datetime, spans) -> float:
    return sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in spans) / 60.0


def blocks_of(a0: datetime, b0: datetime) -> list[tuple[datetime, datetime]]:
    """[a0, b0) cut by the UTC-aligned 15-minute grid."""
    ts = int(a0.timestamp())
    s = datetime.fromtimestamp(ts - ts % int(CELL.total_seconds()), UTC)
    out = []
    while s < b0:
        e = s + CELL
        out.append((max(s, a0), min(e, b0)))
        s = e
    return out


def block_samples(owner: str, workload: str, g: int, rho: float, req, final, transcript_rows: list[dict],
                  truth, ir, prot: str, zone: str) -> list[dict]:
    """Blocks of one request in permitted hours, with features from the shaped final response."""
    from cpsedge.attacks.truth import gold_permits
    from cpsedge.timecore import to_local

    a0, b0 = _p(req.interval.from_), _p(req.interval.to)
    ivl = max((b0 - a0).total_seconds() / 60.0, 1.0)
    am = to_local(req.t_access, zone).minute
    roles = list(req.consumer.roles)
    spans = sorted((max(_p(a), a0), min(_p(b), b0)) for a, b in final.unavailable)
    spans = [(a, b) for a, b in spans if b > a]
    first = transcript_rows[0] if transcript_rows else {}
    first_spans = [(max(_p(a), a0), min(_p(b), b0)) for a, b in first.get("unavailable", [])]
    added_after = sum(int(r.get("added", 0)) for r in transcript_rows[1:])
    edges = [x for a, b in spans for x in (a, b)]
    out = []
    for s, e in blocks_of(a0, b0):
        recs = truth.in_interval(s, e)
        if not any(r.label is not None and any(gold_permits(ir, r, role, am, prot, False) for role in roles)
                   for r in recs):
            continue
        blen = (e - s).total_seconds() / 60.0
        inter = [(a, b) for a, b in spans if min(b, e) > max(a, s)]
        loc = to_local(s, zone)
        out.append({
            "owner": owner, "workload": workload, "g": g, "rho": rho, "request_id": req.request_id,
            "block_start": s.isoformat(), "block_min": blen,
            "label": int(any(r.label is True for r in recs)),
            "n_unlabelled": int(sum(r.label is None for r in recs)),
            "masked_frac": _overlap_min(s, e, spans) / blen if blen > 0 else 0.0,
            "longest_span_min": max(((b - a).total_seconds() / 60.0 for a, b in inter), default=0.0),
            "dist_span_min": min((abs((s - x).total_seconds()) / 60.0 for x in edges), default=-1.0),
            "n_spans": len(spans), "rel_pos": (s - a0).total_seconds() / 60.0 / ivl,
            "start_min": loc.minute, "weekday": loc.weekday,
            "first_pending": int(bool(first.get("pending", False))),
            "first_masked_frac": _overlap_min(s, e, first_spans) / blen if blen > 0 else 0.0,
            "added_after_first": added_after})
    return out


# ------------------------------------------------------------------------------------------ paired bootstrap
def paired_boot_auc(df_a: pd.DataFrame, df_b: pd.DataFrame, resamples: int, seed: int
                    ) -> tuple[Optional[float], Optional[float], Optional[float], int]:
    """delta = AUC(a) - AUC(b) on the SAME blocks, owner bootstrap shared by both. `score` and `label` are columns of
    each table; the tables are joined on KEY (one to one). Returns (delta, lo, hi, n_valid_draws)."""
    from cpsedge.harness.rq4 import auc

    for nm, d in (("a", df_a), ("b", df_b)):
        if d.duplicated(KEY).any():
            raise ValueError(f"table {nm}: duplicated keys")
    m = df_a[KEY + ["label", "score"]].merge(df_b[KEY + ["label", "score"]], on=KEY, how="outer",
                                             suffixes=("_a", "_b"), indicator=True, validate="one_to_one")
    if len(df_a) != len(df_b) or (m["_merge"] != "both").any():
        raise ValueError(f"block sets differ: {len(df_a)} vs {len(df_b)} rows, "
                         f"{int((m['_merge'] != 'both').sum())} unmatched keys")
    if (m["label_a"] != m["label_b"]).any():
        raise ValueError("labels differ between the two configurations")
    m = m[np.isfinite(m["score_a"]) & np.isfinite(m["score_b"])].reset_index(drop=True)
    y = m["label_a"].to_numpy(int)
    sa, sb = m["score_a"].to_numpy(float), m["score_b"].to_numpy(float)
    A, B = auc(y, sa), auc(y, sb)
    delta = (A - B) if A is not None and B is not None else None
    owners = m["owner"].to_numpy()
    uniq = np.unique(owners)
    if len(uniq) < 2 or delta is None:
        return delta, None, None, 0
    idx = {o: np.flatnonzero(owners == o) for o in uniq}
    rng = np.random.default_rng(seed)
    vals = []
    for _ in range(resamples):
        pick = np.concatenate([idx[o] for o in rng.choice(uniq, size=len(uniq), replace=True)])
        a_, b_ = auc(y[pick], sa[pick]), auc(y[pick], sb[pick])
        if a_ is None or b_ is None:
            continue
        vals.append(a_ - b_)
    if not vals:
        return delta, None, None, 0
    return delta, float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975)), len(vals)


# ------------------------------------------------------------------------------------------ run
def _collect(cfg, jobs: int, log=print) -> tuple[list[dict], dict]:
    from cpsedge.harness.rq4 import _one_thread, owner_task

    out, errors = [], {}
    if jobs <= 1:
        for i, o in enumerate(cfg.owners, 1):
            try:
                out.append(owner_task(cfg, o, samples="blocks"))
                log(f"[{i}/{len(cfg.owners)}] {o} {out[-1]['seconds']} s, {len(out[-1]['samples'])} blocks")
            except Exception as e:  # noqa: BLE001
                errors[o] = f"{type(e).__name__}: {e}"
                log(f"[{i}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
    else:
        with ProcessPoolExecutor(max_workers=jobs, initializer=_one_thread) as ex:
            futs = {ex.submit(owner_task, cfg, o, "blocks"): o for o in cfg.owners}
            for i, fu in enumerate(as_completed(futs), 1):
                o = futs[fu]
                try:
                    out.append(fu.result())
                    log(f"[{i}/{len(cfg.owners)}] {o} {out[-1]['seconds']} s, {len(out[-1]['samples'])} blocks")
                except Exception as e:  # noqa: BLE001
                    errors[o] = f"{type(e).__name__}: {e}"
                    log(f"[{i}/{len(cfg.owners)}] {o} FAILED: {errors[o]}")
    return out, errors


def checks_for(cfg, blocks: pd.DataFrame, errors: dict) -> list[dict]:
    ck = []
    ck.append({"check": "errors empty", "ok": not errors, "detail": errors or "ok"})
    miss = [f"{o}/{w}" for o in cfg.owners for w in cfg.workloads
            if not (Path(cfg.workloads_dir) / w / f"{o}.jsonl").exists()]
    ck.append({"check": "every (owner, workload) has a workload file", "ok": not miss, "detail": miss or "ok"})
    confs = cfg.configs()
    cnt = blocks.groupby(KEY).size()
    ck.append({"check": f"every key exactly once in each of the {len(confs)} configurations",
               "ok": bool(len(cnt) and (cnt == len(confs)).all() and not blocks.duplicated(KEY + ["g", "rho"]).any()),
               "detail": f"{len(cnt)} keys, counts {sorted(set(cnt.tolist()))}"})
    lab = blocks.groupby(KEY)["label"].nunique()
    ck.append({"check": "labels identical across configurations", "ok": bool((lab == 1).all()),
               "detail": int((lab > 1).sum())})
    base = blocks[(blocks["g"] == 0) & (blocks["rho"] == 0)]
    for w in cfg.workloads:
        b = base[base["workload"] == w]
        ck.append({"check": f"{w}: blocks > 0 and positives > 0", "ok": len(b) > 0 and int(b["label"].sum()) > 0,
                   "detail": f"{len(b)} blocks, {int(b['label'].sum())} positive, "
                             f"{int((b['n_unlabelled'] > 0).sum())} with unlabelled minutes"})
    aa = int((blocks["added_after_first"] != 0).sum())
    fm = int((np.abs(blocks["first_masked_frac"] - blocks["masked_frac"]) > 1e-9).sum())
    ck.append({"check": "replay: added_after_first = 0 and first_masked_frac = masked_frac", "ok": aa == 0 and fm == 0,
               "detail": f"{aa} rows with records added, {fm} rows with a different first mask"})
    return ck


def analyse(cfg, blocks: pd.DataFrame, returned: pd.DataFrame, log=print
            ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    from cpsedge.harness.rq4 import at_fpr, auc, boot_auc, oof_scores

    wls = list(cfg.workloads) + (["all"] if len(cfg.workloads) > 1 else [])
    auc_rows, pair_rows, scored = [], [], []
    for w in wls:
        sw = blocks if w == "all" else blocks[blocks["workload"] == w]
        rw = returned if w == "all" else returned[returned["workload"] == w]
        base_ret = rw[(rw["g"] == 0) & (rw["rho"] == 0)]["returned"].sum()
        tabs: dict[tuple, pd.DataFrame] = {}
        for g, rho in cfg.configs():
            sc = sw[(sw["g"] == g) & (sw["rho"] == rho)].sort_values(KEY).reset_index(drop=True)
            got = rw[(rw["g"] == g) & (rw["rho"] == rho)]["returned"].sum()
            for att in cfg.attackers:
                t = sc.copy()
                t["score"] = oof_scores(t, BLOCK_ATTACKERS[att], cfg.folds, cfg.seed) if len(t) else np.array([])
                tabs[(g, rho, att)] = t
                ok = np.isfinite(t["score"].to_numpy(float))
                y = t["label"].to_numpy(int)
                a = auc(y[ok], t["score"].to_numpy(float)[ok]) if ok.any() else None
                lo, hi = boot_auc(t[ok].reset_index(drop=True), t["score"].to_numpy(float)[ok], cfg.resamples,
                                  cfg.seed) if a is not None else (None, None)
                prec, rec = at_fpr(y[ok], t["score"].to_numpy(float)[ok], cfg.fpr) if ok.any() else (None, None)
                auc_rows.append({"workload": w, "attacker": att, "g": g, "rho": rho, "n_blocks": len(t),
                                 "n_pos": int(y.sum()), "auc": a, "auc_lo": lo, "auc_hi": hi,
                                 "prec_at_fpr05": prec, "recall_at_fpr05": rec,
                                 "retloss": (1 - got / base_ret) if base_ret else None})
                scored.append(t.assign(scope=w, attacker=att)[KEY + ["g", "rho", "scope", "attacker", "score"]])
                log(f"{w:<4} {att:<10} g={g:<3} rho={rho:<5} n={len(t):<6} auc={a if a is None else round(a, 3)}")
        for att in cfg.attackers:
            b = tabs[(0, 0.0, att)]
            for g, rho in cfg.configs():
                if g == 0 and rho == 0:
                    continue
                d, lo, hi, nv = paired_boot_auc(tabs[(g, rho, att)], b, cfg.resamples, cfg.seed)
                pair_rows.append({"workload": w, "attacker": att, "g": g, "rho": rho, "delta_auc": d,
                                  "delta_lo": lo, "delta_hi": hi, "n_valid_draws": nv})
    return pd.DataFrame(auc_rows), pd.DataFrame(pair_rows), pd.concat(scored, ignore_index=True)


def run_blocks(cfg, jobs: int = 1, log=print) -> dict:
    out, errors = _collect(cfg, jobs, log)
    blocks = pd.DataFrame([s for x in out for s in x["samples"]])
    returned = pd.DataFrame([r for x in out for r in x["returned"]])
    d = cfg.run_dir
    d.mkdir(parents=True, exist_ok=True)
    paths = {}
    ck = checks_for(cfg, blocks, errors) if len(blocks) else [{"check": "blocks", "ok": False, "detail": "none"}]
    if len(blocks):
        blocks = blocks.sort_values(["workload", "g", "rho"] + KEY).reset_index(drop=True)
        at, pr, scored = analyse(cfg, blocks, returned, log)
        paths["auc"] = d / "E08_auc.csv"
        at.to_csv(paths["auc"], index=False, lineterminator="\n")
        paths["paired"] = d / "E08_paired.csv"
        pr.to_csv(paths["paired"], index=False, lineterminator="\n")
        # row level: one score column per (own-workload fit | pooled fit) x attacker; keep on the lab PC
        idx = KEY + ["g", "rho"]
        rowlevel = blocks
        for scope, tag in (("own", "own"), ("all", "pooled")):
            part = scored[scored["scope"] == "all"] if scope == "all" else scored[scored["scope"] != "all"]
            wide = part.pivot_table(index=idx, columns="attacker", values="score", aggfunc="first")
            wide.columns = [f"score_{tag}_{a}" for a in wide.columns]
            rowlevel = rowlevel.merge(wide.reset_index(), on=idx, how="left", validate="one_to_one")
        try:
            rowlevel.to_parquet(d / "blocks.parquet", index=False)
        except ImportError:
            rowlevel.to_csv(d / "blocks.csv", index=False, lineterminator="\n")
    paths["checks"] = d / "E08_checks.csv"
    pd.DataFrame(ck).to_csv(paths["checks"], index=False, lineterminator="\n")
    summ = {"errors": errors, "owners": cfg.owners, "configs": cfg.configs(), "config_sha256": cfg.config_sha256,
            "version": cfg.version, "checks_failed": [c["check"] for c in ck if not c["ok"]]}
    (d / "summary.json").write_text(json.dumps(summ, indent=1, default=str) + "\n", encoding="utf-8", newline="\n")
    return {"paths": paths, "errors": errors, "checks": ck}


def main(argv=None) -> int:
    from cpsedge.harness.rq4 import load_rq4_config

    ap = argparse.ArgumentParser(prog="cpsedge.harness.rq4_blocks")
    ap.add_argument("--config", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--owners", default=None, help="comma-separated subset (smoke test; AUCs not to be read)")
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--purpose", default="")
    a = ap.parse_args(argv)
    cfg = load_rq4_config(a.config, owners_override=a.owners.split(",") if a.owners else None)
    if a.owners:
        cfg.out_dir = cfg.out_dir + "_subset"

    def report(res):
        pd.set_option("display.width", 200)
        p = res["paths"]
        if "paired" in p:
            print(pd.read_csv(p["paired"]).to_string(index=False, float_format=lambda x: f"{x:.3f}"))
        bad = [c for c in res["checks"] if not c["ok"]]
        print(f"\nchecks: {len(res['checks']) - len(bad)} ok, {len(bad)} failed")
        for c in bad:
            print("FAILED:", c["check"], "->", c["detail"])
        return 4 if (res["errors"] or bad) else 0

    if a.no_bundle:
        return report(run_blocks(cfg, a.jobs))
    from cpsedge.harness import RunBundle
    kind = f"rq4blocks-{cfg.stage}" + ("-subset" if a.owners else "")
    with RunBundle(kind, cfg.version, argv=["python", "-m", "cpsedge.harness.rq4_blocks", *sys.argv[1:]],
                   purpose=a.purpose) as b:
        for c in (a.config, cfg.common_path):
            if Path(c).exists():
                b.add_config(c)
        res = run_blocks(cfg, a.jobs)
        for k in ("auc", "paired", "checks"):          # never blocks.parquet
            if k in res["paths"]:
                b.add_result(res["paths"][k], "tables")
        for k, e in res["errors"].items():
            b.skip(k, e)
        b.meta.update({"stage": f"rq4blocks.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners})
    rc = report(res)
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return rc


if __name__ == "__main__":
    sys.exit(main())
