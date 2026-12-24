"""E01 / E09: rebuild the frozen ACI sets under label schedules and a pending-label guard.

    uv run python scripts/explore/e01_build.py --tags all --owners es_00eabed2,es_098a72a5 --no-bundle   # trial
    uv run python scripts/explore/e01_build.py --tags all --owners-file configs/confirm_owners.txt          # full
    uv run python scripts/explore/e01_build.py --tags e09_best_online,e09_best_post --owners-file configs/confirm_owners.txt

Tags (E01 §3): e01_<schedule>_g<off|60>, schedule in delay60, eod, rand10, withheld, none (10 tags = "all");
E09 §2: e09_best_online (delay60, no guard, best guess added, ACI learns on the issued sets) and e09_best_post
(stored aci sets + best guess, no ACI rerun).

For every tag:
  data/annotations/<tag>/<owner>.parquet         same columns as data/annotations/aci (method stays "aci"), with
                                                 set, qhat_json, eps_json replaced
  data/annotations/<tag>/<owner>.calibration.json copy of the aci one + "explore": {...}. Its "online" and
                                                 "test_coverage" keys still describe the ORIGINAL run.
  store/explore/records_<tag>.sqlite             store loaded from the new annotations
  results/explore/e01/evidence.csv               (e09_*: results/explore/e09/evidence.csv) one row per (owner, tag)

Reproduction check: e01_delay60_goff must give exactly the stored aci sets, qhat_json and eps_json for every
owner; otherwise the script stops (exit code 5) before writing evidence.csv.
Only paths whose tag starts with e01_ or e09_ are deleted or overwritten.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

SCHEDS = ("delay60", "eod", "rand10", "withheld", "none")
E01_TAGS = [f"e01_{s}_g{g}" for s in SCHEDS for g in ("off", "60")]          # guard mode B (primary, E01 §7)
E01_TAGS_A = [f"e01_{s}_g60a" for s in SCHEDS]                                 # guard mode A (sensitivity)
E09_TAGS = ["e09_best_online", "e09_best_post"]
REF_TAG = "e01_delay60_goff"
EVIDENCE_COLS = ["owner", "tag", "schedule", "guard_d", "n_test", "n_test_days", "n_H", "n_labels_used",
                 "labels_per_day", "L", "L_rate", "d_L", "bound", "bound_ok", "bound_d60", "within_bound_d60",
                 "guard_records", "guard_forced_false", "guard_forced_true", "guard_share", "first_guard_t_utc",
                 "pending_end", "pending_unlabelled_end", "false_singleton_share", "coverage_true", "n_two_valued",
                 "n_withheld_eligible", "n_withheld_labelled",
                 # added (not in the E01 column list): what the guard did, best-guess unions, missing truth rows
                 "guard_mode", "added_best_guess", "n_withheld_no_truth"]


class ReproductionError(RuntimeError):
    pass


def parse_tag(tag: str) -> dict:
    if tag in E09_TAGS:
        return {"tag": tag, "exp": "e09", "schedule": "delay60", "guard_d": None,
                "variant": tag.split("_")[-1], "best": True}
    parts = tag.split("_")
    if len(parts) != 3 or parts[0] != "e01" or tag not in E01_TAGS + E01_TAGS_A:
        raise SystemExit(f"unknown tag {tag!r}; known: {E01_TAGS + E01_TAGS_A + E09_TAGS}")
    g = parts[2]
    return {"tag": tag, "exp": "e01", "schedule": parts[1], "guard_d": None if g == "goff" else 60,
            "guard_mode": "A" if g.endswith("a") else ("B" if g != "goff" else None),
            "variant": "online", "best": False}


def _safe(tag: str) -> None:
    if not (tag.startswith("e01_") or tag.startswith("e09_")):
        raise SystemExit(f"refusing to touch paths of tag {tag!r}")


def _labels(true_value) -> list:
    from cpsedge.harness.rq3_curves import _labels as lab
    return lab(true_value)


def _p_cal(cal: dict):
    st = np.asarray(cal["cal_scores"]["true"], dtype=float)
    sf = np.asarray(cal["cal_scores"]["false"], dtype=float)
    return np.concatenate([1.0 - st, sf]), np.concatenate([np.ones(len(st), bool), np.zeros(len(sf), bool)])


def eligible_flags(owner, zone, ann, data, common, schema, policy_store) -> tuple[list[bool], int]:
    """E01 schedule 'withheld' (variant A', 19/12/2026): the minute would be withheld (not denied outright) if
    requested: the gold permits some consumer role of the owner once atHome is false."""
    from cpsedge.attacks.truth import load_owner_truth, permitted_if_not_protected
    from cpsedge.enterprise_sim import EnterpriseSim

    sim = EnterpriseSim.from_config(common, {owner: zone})
    truth = load_owner_truth(owner, zone, data / "truth" / "extrasensory" / f"{owner}.parquet",
                             data / "annotations" / "aci" / f"{owner}.parquet", sim, "atHome")
    gold = policy_store.latest(owner)
    if gold is None:
        raise RuntimeError(f"{owner}: no gold policy in store/policy.sqlite")
    roles = sorted({r for c in sim.consumers(owner) for r in c.roles})
    out, missing = [], 0
    for rid in ann["record_id"]:
        rec = truth.get(rid)
        if rec is None:
            out.append(False)
            missing += 1
        else:
            out.append(bool(permitted_if_not_protected(gold.ir, rec, roles, "atHome")))
    return out, missing


def build_owner(spec, owner, zone, ann, cal, eps, seed, eligible, guard_mode):
    from cpsedge.predsvc.online_sched import FULL, best_guess, online_sets_sched, make_schedule, SchedResult
    from cpsedge.predsvc.service import _qjson

    y = _labels(ann["true_value"])
    t = ann["t_utc"].to_numpy(dtype=np.int64)
    p = ann["p_hat"].to_numpy(dtype=float)
    on = cal.get("online") or {}
    if int(on.get("label_delay_min", 60)) != 60:
        raise RuntimeError(f"{owner}: stored aci run used label delay {on.get('label_delay_min')} min, not 60")
    gamma = float(on.get("gamma", 0.005))
    if spec["variant"] == "post":                       # E09: union on the stored sets, ACI not rerun
        stored = [list(s) for s in ann["set"]]
        sets = [[c for c in FULL if c in set(s) | {best_guess(pi)}] for s, pi in zip(stored, p)]
        added = sum(1 for a, b in zip(stored, sets) if sorted(a) != sorted(b))
        res = SchedResult(sets, [], [], [int(ti) + 3600 if yi is not None else None for ti, yi in zip(t, y)],
                          [False] * len(t), [sorted(s, reverse=True) for s in stored], int(on.get("updates", 0)),
                          added_best_guess=added)
        return res, None, None, y, t, gamma
    p_cal, y_cal = _p_cal(cal)
    sched = make_schedule(spec["schedule"], t, owner, zone, seed, eligible=eligible)
    res = online_sets_sched(p, t, y, p_cal, y_cal, dict(eps), gamma=gamma, schedule=sched,
                            guard_d=spec["guard_d"], add_best_guess=spec["best"], guard_mode=guard_mode)
    qj = [_qjson(q) for q in res.q_rows]
    ej = [json.dumps(e, sort_keys=True) for e in res.eps_rows]
    return res, qj, ej, y, t, gamma


def evidence_row(spec, owner, zone, res, y, t, eps_true, gamma, eligible, missing, guard_mode):
    from cpsedge.predsvc.online_sched import L_and_dL, bound, local_days

    n = len(t)
    n_H = sum(1 for v in y if v is True)
    L, dL = L_and_dL(res, t, y)
    b, b60 = bound(n_H, dL, eps_true, gamma), bound(n_H, 60, eps_true, gamma)
    days = local_days(t, zone)
    g = res.guard
    ff = sum(1 for i in range(n) if g[i] and res.natural[i] == ["false"] and res.sets[i] != res.natural[i])
    ft = sum(1 for i in range(n) if g[i] and res.natural[i] == ["true"] and res.sets[i] != res.natural[i])
    two = [i for i in range(n) if len(res.sets[i]) == 2]
    withheld = spec["schedule"] == "withheld" and spec["exp"] == "e01"
    cov = [("true" in res.sets[i]) for i in range(n) if y[i] is True]
    return {
        "owner": owner, "tag": spec["tag"], "schedule": spec["schedule"],
        "guard_d": spec["guard_d"] if spec["guard_d"] is not None else "off",
        "n_test": n, "n_test_days": days, "n_H": n_H, "n_labels_used": res.updates,
        "labels_per_day": res.updates / days if days else None,
        "L": L, "L_rate": (L / n_H) if n_H else None, "d_L": dL, "bound": b, "bound_ok": L <= b + 1e-9,
        "bound_d60": b60, "within_bound_d60": L <= b60 + 1e-9,
        "guard_records": sum(g), "guard_forced_false": ff, "guard_forced_true": ft,
        "guard_share": sum(g) / n if n else None,
        "first_guard_t_utc": int(t[res.first_guard_index]) if res.first_guard_index is not None else None,
        "pending_end": res.pending_end, "pending_unlabelled_end": res.pending_unlabelled_end,
        "false_singleton_share": sum(1 for s in res.sets if s == ["false"]) / n if n else None,
        "coverage_true": (sum(cov) / len(cov)) if cov else None,
        "n_two_valued": len(two) if withheld else None,
        "n_withheld_eligible": sum(1 for i in two if eligible[i]) if withheld else None,
        "n_withheld_labelled": sum(1 for i in two if eligible[i] and y[i] is not None) if withheld else None,
        "guard_mode": guard_mode if spec["guard_d"] is not None else None,
        "added_best_guess": res.added_best_guess if spec["best"] else None,
        "n_withheld_no_truth": missing if withheld else None,
    }


def _qmax_diff(a: str, b: str) -> float:
    x, y = json.loads(a), json.loads(b)
    if set(x) != set(y):
        return math.inf
    out = 0.0
    for k in x:
        u, v = x[k], y[k]
        if isinstance(u, str) or isinstance(v, str):          # "inf" / "-inf"
            if u != v:
                return math.inf
            continue
        out = max(out, abs(float(u) - float(v)))
    return out


def reproduction_check(owner, ann, res, qj, ej, qhat_tol: float = 0.0, notes: list | None = None) -> list[str]:
    """Sets and eps_json must be identical. qhat_json is compared as text when qhat_tol = 0 (E01 §7 step 5);
    with qhat_tol > 0 the thresholds may differ by at most qhat_tol (calibration.json stores the calibration
    scores rounded to 8 digits, the original run used the unrounded scores)."""
    bad = []
    stored = [sorted(s) for s in ann["set"]]
    d = sum(sorted(a) != b for a, b in zip(res.sets, stored))
    if d:
        bad.append(f"{owner}: {d} sets differ from data/annotations/aci")
    if list(ann["eps_json"]) != ej:
        bad.append(f"{owner}: eps_json differs ({sum(a != b for a, b in zip(ann['eps_json'], ej))} rows)")
    old_q = list(ann["qhat_json"])
    n_txt = sum(a != b for a, b in zip(old_q, qj))
    if n_txt:
        mx = max(_qmax_diff(a, b) for a, b in zip(old_q, qj))
        msg = f"{owner}: qhat_json differs as text in {n_txt} rows, max |difference| {mx:.3g}"
        if qhat_tol > 0 and mx <= qhat_tol:
            if notes is not None:
                notes.append(msg + f" (<= tolerance {qhat_tol:g})")
        else:
            bad.append(msg)
    return bad


def store_counts(path: Path) -> dict:
    con = sqlite3.connect(str(path))
    try:
        return dict(con.execute("SELECT owner, COUNT(*) FROM records GROUP BY owner").fetchall())
    finally:
        con.close()


def run(a) -> int:
    from cpsedge.contracts import load_attributes, load_common, load_sources
    from cpsedge.enterprise_sim import load_owners
    from cpsedge.harness.pilot import read_owner_file
    from cpsedge.policy_store import PolicyStore, load_mandatory
    from cpsedge.predsvc.runner import _write_annotations
    from cpsedge.record_store import RecordStore
    from cpsedge.record_store.load import load_owner

    t0 = time.time()
    tags = (E01_TAGS if a.tags == "all" else E01_TAGS + E01_TAGS_A if a.tags == "all+A"
            else [s.strip() for s in a.tags.split(",") if s.strip()])
    specs = [parse_tag(tg) for tg in tags]
    if a.owners:
        owners = [o.strip() for o in a.owners.split(",") if o.strip()]
    else:
        owners = read_owner_file(Path(a.owners_file))
        if a.owners_file.endswith("confirm_owners.txt") and len(owners) != 34:
            raise SystemExit(f"{a.owners_file}: expected 34 owners, got {len(owners)}")
    common = load_common("configs/common.yaml")
    eps = dict(common.conformal["eps"]["atHome"])
    eps = {"true": float(eps["true"]), "false": float(eps["false"])}
    zones = load_owners("results/data/owners.csv")
    data = Path(a.data)
    schema, sources = load_attributes("schema/attributes.yaml"), load_sources("schema/sources.yaml")
    need_el = any(s["schedule"] == "withheld" and s["exp"] == "e01" for s in specs)
    pstore = PolicyStore("store/policy.sqlite", schema, mandatory=load_mandatory("configs/mandatory.yaml", schema),
                         verify_cedar=False) if need_el else None

    # read every owner once
    src = data / "annotations" / "aci"
    anns, cals, els, miss = {}, {}, {}, {}
    for o in owners:
        if o not in zones:
            raise SystemExit(f"{o}: not in results/data/owners.csv (included)")
        anns[o] = pd.read_parquet(src / f"{o}.parquet")
        cals[o] = json.loads((src / f"{o}.calibration.json").read_text(encoding="utf-8"))
        if need_el:
            els[o], miss[o] = eligible_flags(o, zones[o], anns[o], data, common, schema, pstore)
        print(f"read {o}: {len(anns[o])} test minutes", flush=True)

    rows = {"e01": [], "e09": []}
    problems, notes = [], []
    for spec in specs:
        tag = spec["tag"]
        _safe(tag)
        out = data / "annotations" / tag
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        sp = Path("store/explore") / f"records_{tag}.sqlite"
        sp.parent.mkdir(parents=True, exist_ok=True)
        for suffix in ("", "-wal", "-shm"):
            q = Path(str(sp) + suffix)
            if q.exists():
                q.unlink()
        store = RecordStore(sp, schema, sources, role="device")
        for o in owners:
            ann = anns[o]
            gm = spec.get("guard_mode") or a.guard_mode
            res, qj, ej, y, t, gamma = build_owner(spec, o, zones[o], ann, cals[o], eps, common.seed,
                                                   els.get(o), gm)
            if tag == REF_TAG:
                bad = reproduction_check(o, ann, res, qj, ej, a.qhat_tol, notes)
                if bad:
                    for m in bad:
                        print("REPRODUCTION FAILED:", m, file=sys.stderr)
                    raise ReproductionError("; ".join(bad))
            new = ann.copy()
            new["set"] = pd.Series([list(s) for s in res.sets], dtype=object)
            if qj is not None:
                new["qhat_json"] = qj
                new["eps_json"] = ej
            _write_annotations(new, out / f"{o}.parquet")
            cj = dict(cals[o])
            cj["explore"] = {"tag": tag, "schedule": spec["schedule"], "guard_d": spec["guard_d"],
                             "guard_mode": gm if spec["guard_d"] is not None else None,
                             "variant": spec["variant"], "add_best_guess": spec["best"],
                             "note": "keys 'online' and 'test_coverage' describe the original aci run, not this tag"}
            (out / f"{o}.calibration.json").write_text(json.dumps(cj, indent=2, sort_keys=True, default=str) + "\n",
                                                        encoding="utf-8", newline="\n")
            load_owner(store, out / f"{o}.parquet", o, eps)
            rows[spec["exp"]].append(evidence_row(spec, o, zones[o], res, y, t, eps["true"], gamma, els.get(o),
                                                  miss.get(o, 0), gm))
        store.close()
        counts = store_counts(sp)
        for o in owners:
            if counts.get(o) != len(anns[o]):
                problems.append(f"{sp}: {o} has {counts.get(o)} records, annotation has {len(anns[o])}")
        print(f"{tag}: {len(owners)} owners, {time.time() - t0:.0f} s", flush=True)

    paths = []
    for exp, rr in rows.items():
        if not rr:
            continue
        p = Path("results/explore") / exp / "evidence.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=EVIDENCE_COLS, lineterminator="\n")
            w.writeheader()
            w.writerows(rr)
        paths.append(p)
        print("wrote", p)
        bad_bound = [r for r in rr if not r["bound_ok"]]
        if bad_bound:
            problems.append(f"{exp}: bound_ok is False in {len(bad_bound)} (owner, tag): code or definition error")
    for m in notes:
        print("NOTE:", m)
    if notes:
        p = Path("results/explore/e01/reproduction_notes.txt")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(notes) + "\n", encoding="utf-8", newline="\n")
        paths.append(p)
    for m in problems:
        print("PROBLEM:", m, file=sys.stderr)
    a._paths = paths
    return 4 if problems else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="e01_build")
    ap.add_argument("--tags", default="all",
                    help="'all' (10 E01 tags, guard B), 'all+A' (+ 5 tags e01_<schedule>_g60a, guard A) or a list")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--owners", help="comma-separated owners (trial)")
    g.add_argument("--owners-file", help="e.g. configs/confirm_owners.txt")
    ap.add_argument("--guard-mode", choices=["B", "A"], default="B",
                    help="guard mode of the tags *_g60 (B: every minute while the guard is on gets the full set, "
                         "E01 pseudo-code). Tags *_g60a always use A (only ['false'] is widened).")
    ap.add_argument("--qhat-tol", type=float, default=0.0,
                    help="reproduction check of qhat_json: 0 = identical text (E01 spec); e.g. 1e-8 = thresholds may "
                         "differ by the rounding of the stored calibration scores (ask Lam)")
    ap.add_argument("--data", default="data")
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--purpose", default="E01/E09 label schedules and guard: build")
    a = ap.parse_args(argv)
    try:
        if a.no_bundle:
            return run(a)
        from cpsedge.contracts import load_common
        from cpsedge.harness import RunBundle

        kind = "explore-e09-build" if a.tags != "all" and all(t.strip().startswith("e09_") for t in a.tags.split(",")) \
            else "explore-e01-build"
        with RunBundle(kind, load_common("configs/common.yaml").version,
                       argv=["python", "scripts/explore/e01_build.py", *sys.argv[1:]], purpose=a.purpose) as b:
            for c in ("configs/common.yaml", "configs/FROZEN.sha256"):
                b.add_config(c)
            rc = run(a)
            for p in getattr(a, "_paths", []):
                b.add_result(p, "tables")
            b.meta.update({"tags": a.tags, "guard_mode": a.guard_mode, "qhat_tol": a.qhat_tol, "owners": a.owners or a.owners_file,
                           "exit_code": rc})
        print(f"\nbundle -> {b.dir}")
        return rc
    except ReproductionError as e:
        print(f"STOP: {REF_TAG} does not reproduce the stored aci sets: {e}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
