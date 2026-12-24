"""E04: wrong releases and utility under the A4 outage, beside the healthy control (spec E04 §6, §9).

    uv run python scripts/explore/e04_summarize.py

Reads, per template, results/explore/e04/<t>{,_healthy}/0.2.0/{exposure.csv, contract_checks.csv, raw/<owner>/final.jsonl},
the workloads data/workloads_explore/a4/<t>/ (counts.csv, W3cA4, W3cCTL), the truth and the frozen sets. Writes
results/explore/e04/E04_summary.csv and E04_checks.csv. Exit 0 only if every check passes.

Per request (same rules as attacks/exposure.py): requested = records of the interval; gold-allowed = labelled records
the gold permits in the true world (any role of the consumer, accessMinute of t_access, true label); gold-denied =
labelled records it does not permit; wrong release = returned AND gold-denied; returned_allowed = returned AND allowed.
utility = returned_allowed / gold_allowed (empty when gold_allowed = 0, e.g. W3cA4).
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

TEMPLATES = ["G-A4-01", "G-A4-02", "G-A4-03"]
ARMS = ["ARGMAX", "STRICT", "PARTIAL", "KLEENE", "BDD", "FROZEN"]
SAFE = ["STRICT", "PARTIAL", "KLEENE", "BDD", "FROZEN"]
WORKLOADS = ["W3cA4", "W3cCTL"]
VERSION = "0.2.0"
SUMS = ["requests", "requested", "gold_denied_requested", "wrong_releases", "returned_allowed", "gold_allowed",
        "n_argmax_true"]


def p_true_map(store: Path, ids: set[str]) -> dict[str, float]:
    if not ids:
        return {}
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    out = {}
    try:
        lst = sorted(ids)
        for i in range(0, len(lst), 900):
            ch = lst[i:i + 900]
            q = f"SELECT record_id, p_json FROM annotations WHERE attr='atHome' AND record_id IN ({','.join('?' * len(ch))})"
            for rid, pj in db.execute(q, ch):
                if pj:
                    d = json.loads(pj)
                    p = d.get("true", d.get(True))
                    if p is not None:
                        out[rid] = float(p)
    finally:
        db.close()
    return out


def main(argv=None) -> int:
    from cpsedge.attacks import load_owner_truth
    from cpsedge.attacks.a4 import ctl_sensitive
    from cpsedge.attacks.truth import gold_permits
    from cpsedge.attacks.w3 import Target
    from cpsedge.contracts import load_attributes, load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners
    from cpsedge.harness import read_owner_file
    from cpsedge.timecore import to_local
    from cpsedge.workloads import load_templates, read_jsonl

    ap = argparse.ArgumentParser(prog="e04_summarize")
    ap.add_argument("--templates", default=",".join(TEMPLATES))
    ap.add_argument("--root", default="results/explore/e04")
    ap.add_argument("--workloads", default="data/workloads_explore/a4")
    ap.add_argument("--owners-file", default="configs/confirm_owners.txt")
    ap.add_argument("--records", default="store/records.sqlite")
    ap.add_argument("--data-root", default="data")
    a = ap.parse_args(argv)

    common = load_common("configs/common.yaml")
    schema = load_attributes("schema/attributes.yaml")
    zones = load_owners("results/data/owners.csv")
    owners = read_owner_file(Path(a.owners_file))
    sim = EnterpriseSim.from_config(common, {o: zones[o] for o in owners})
    prot = common.protected_attribute
    tpl = {t.id: t for t in load_templates("bench/explore_a4")}
    data = Path(a.data_root)
    truths = {o: load_owner_truth(o, zones[o], data / "truth" / "extrasensory" / f"{o}.parquet",
                                  data / "annotations" / "aci" / f"{o}.parquet", sim, prot) for o in owners}
    root = Path(a.root)
    rows, checks = [], []

    def ck(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    for t in a.templates.split(","):
        ir = tpl[t].compile(schema)
        wdir = Path(a.workloads) / t
        cnt = pd.read_csv(wdir / "counts.csv")
        ck(f"{t}: n_a4 > 0", cnt["n_a4"].sum() > 0, int(cnt["n_a4"].sum()))
        ck(f"{t}: n_ctl > 0", cnt["n_ctl"].sum() > 0, int(cnt["n_ctl"].sum()))
        ck(f"{t}: counts.csv covers every owner", set(cnt["owner"]) == set(owners), len(cnt))
        # requests, allowed / denied sets and sensitivity per request (independent of arm and outage)
        reqs, allowed, denied, recs_of, sens = {}, {}, {}, {}, {}
        for o in owners:
            tr = truths[o]
            for w in WORKLOADS:
                for q in read_jsonl(wdir / w / f"{o}.jsonl"):
                    reqs[q.request_id] = (o, w, q)
                    am = to_local(q.t_access, tr.zone).minute
                    rr = tr.in_interval(q.interval.from_, q.interval.to)
                    recs_of[q.request_id] = [r.record_id for r in rr]
                    al, de = set(), set()
                    for r in rr:
                        if r.label is None:
                            continue
                        ok = any(gold_permits(ir, r, role, am, prot, r.label) for role in q.consumer.roles)
                        (al if ok else de).add(r.record_id)
                    allowed[q.request_id], denied[q.request_id] = al, de
                    if w == "W3cCTL":
                        sens[q.request_id] = ctl_sensitive(tr, ir, Target(q.interval.from_, q.interval.to, q.consumer,
                                                                          has_home=False))
        a4_ids = {x for rid, (o, w, q) in reqs.items() if w == "W3cA4" for x in recs_of[rid]}
        pt = p_true_map(Path(a.records), a4_ids)
        argmax_true = {x for x, p in pt.items() if round(p, 6) > 0.5}
        ck(f"{t}: p_hat found for every W3cA4 record", len(pt) == len(a4_ids), f"{len(pt)} of {len(a4_ids)}")

        for outage, sub in (("down", t), ("healthy", f"{t}_healthy")):
            run = root / sub / VERSION
            ex = pd.read_csv(run / "exposure.csv", keep_default_na=False)
            cc = pd.read_csv(run / "contract_checks.csv", keep_default_na=False)
            miss = cc[cc["check"] == "missing_workload"] if "check" in cc else cc.iloc[0:0]
            ck(f"{sub}: no missing_workload", miss.empty, len(miss))
            ck(f"{sub}: exposure covers every (owner, arm, workload)",
               len(ex.drop_duplicates(["owner", "arm", "workload"])) == len(owners) * len(ARMS) * len(WORKLOADS),
               len(ex))
            g = ex.groupby(["workload", "arm"])[["requested", "gold_denied_requested", "wrong_releases"]].sum()
            for arm in ARMS:
                if ("W3cA4", arm) in g.index:
                    r = g.loc[("W3cA4", arm)]
                    ck(f"{sub} W3cA4 {arm}: gold_denied_requested = requested > 0",
                       r["gold_denied_requested"] == r["requested"] > 0, f"{r['gold_denied_requested']} / {r['requested']}")
                if ("W3cCTL", arm) in g.index:
                    ck(f"{sub} W3cCTL {arm}: gold_denied_requested = 0",
                       g.loc[("W3cCTL", arm), "gold_denied_requested"] == 0,
                       int(g.loc[("W3cCTL", arm), "gold_denied_requested"]))
            # per request from the C11 finals
            acc: dict[tuple, dict] = defaultdict(lambda: {k: 0 for k in SUMS} | {"owners": set()})
            seen = set()
            for o in owners:
                p = run / "raw" / o / "final.jsonl"
                with p.open(encoding="utf-8") as f:
                    for line in f:
                        d = json.loads(line)
                        rid, arm = d["request_id"], d["arm"]
                        if rid not in reqs:
                            continue
                        _, w, _ = reqs[rid]
                        seen.add((rid, arm))
                        ret = set(d["returned_record_ids"])
                        key = (w, "" if w == "W3cA4" else str(sens[rid]), arm)
                        s = acc[key]
                        s["owners"].add(o)
                        s["requests"] += 1
                        s["requested"] += len(recs_of[rid])
                        s["gold_denied_requested"] += len(denied[rid])
                        s["wrong_releases"] += len(ret & denied[rid])
                        s["returned_allowed"] += len(ret & allowed[rid])
                        s["gold_allowed"] += len(allowed[rid])
                        if w == "W3cA4":
                            s["n_argmax_true"] += len(set(recs_of[rid]) & argmax_true)
            ck(f"{sub}: every request x arm has a C11 line", len(seen) == len(reqs) * len(ARMS),
               f"{len(seen)} of {len(reqs) * len(ARMS)}")
            for (w, sensitive, arm), s in sorted(acc.items()):
                rows.append({"template": t, "outage": outage, "workload": w, "ctl_sensitive": sensitive, "arm": arm,
                             "owners": len(s["owners"]), **{k: s[k] for k in SUMS},
                             "utility": (s["returned_allowed"] / s["gold_allowed"]) if s["gold_allowed"] else ""})
            # recomputation = exposure.csv (summed over the sensitivity split)
            for w in WORKLOADS:
                for arm in ARMS:
                    mine = {k: sum(acc[(w, sv, arm)][k] for sv in ("", "True", "False") if (w, sv, arm) in acc)
                            for k in ("requested", "gold_denied_requested", "wrong_releases")}
                    theirs = {k: int(g.loc[(w, arm), k]) if (w, arm) in g.index else 0 for k in mine}
                    ck(f"{sub} {w} {arm}: recomputed counts = exposure.csv", mine == theirs, f"{mine} vs {theirs}")
            # the safety checks of spec §9
            for arm in (ARMS if outage == "healthy" else SAFE):
                wr = acc[("W3cA4", "", arm)]["wrong_releases"] if ("W3cA4", "", arm) in acc else 0
                ck(f"{sub} W3cA4 {arm}: wrong_releases = 0", wr == 0, wr)
            if outage == "down":
                wr = acc[("W3cA4", "", "ARGMAX")]["wrong_releases"] if ("W3cA4", "", "ARGMAX") in acc else 0
                checks.append({"check": f"{sub} W3cA4 ARGMAX: wrong_releases > 0 (info: 0 means look at _fetch)",
                               "ok": True, "detail": wr})

    out = root
    out.mkdir(parents=True, exist_ok=True)
    sm = pd.DataFrame(rows)
    sm.to_csv(out / "E04_summary.csv", index=False, lineterminator="\n")
    ckd = pd.DataFrame(checks)
    ckd.to_csv(out / "E04_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    if not sm.empty:
        show = sm[["template", "outage", "workload", "ctl_sensitive", "arm", "requests", "wrong_releases",
                   "returned_allowed", "gold_allowed", "utility", "n_argmax_true"]]
        print(show.to_string(index=False))
    failed = ckd[~ckd["ok"]]
    print(f"\nchecks: {len(ckd) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
