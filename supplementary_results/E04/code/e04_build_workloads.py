"""E04: workloads W3cA4 / W3cCTL and the outage file for one template (spec E04 §4, §8 step 3, §9).

    uv run python scripts/explore/e04_build_workloads.py --template G-A4-01

Writes data/workloads_explore/a4/<template>/{W3cA4,W3cCTL}/<owner>.jsonl, W3c/outage_targets.parquet, counts.csv.
Exit 3 when the template has no A4 block at all (report to Lâm before running), 4 when an outage check fails.
"""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path


def main(argv=None) -> int:
    from cpsedge.attacks import load_owner_truth, write_outage_targets
    from cpsedge.attacks.a4 import a4_requests, a4_targets
    from cpsedge.contracts import load_attributes, load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners, outage_model
    from cpsedge.harness import read_owner_file
    from cpsedge.workloads import load_templates
    from cpsedge.workloads.build import write_jsonl

    ap = argparse.ArgumentParser(prog="e04_build_workloads")
    ap.add_argument("--template", required=True)
    ap.add_argument("--templates", default="bench/explore_a4")
    ap.add_argument("--owners-file", default="configs/confirm_owners.txt")
    ap.add_argument("--owners", default=None, help="comma-separated subset (trial)")
    ap.add_argument("--config", default="configs/common.yaml")
    ap.add_argument("--attributes", default="schema/attributes.yaml")
    ap.add_argument("--owners-csv", default="results/data/owners.csv")
    ap.add_argument("--data-root", default="data")
    ap.add_argument("--dataset", default="extrasensory")
    ap.add_argument("--method", default="aci")
    ap.add_argument("--out", default=None, help="default data/workloads_explore/a4/<template>")
    ap.add_argument("--seed", type=int, default=20261106)
    a = ap.parse_args(argv)

    common = load_common(a.config)
    schema = load_attributes(a.attributes)
    zones = load_owners(a.owners_csv)
    owners = a.owners.split(",") if a.owners else read_owner_file(Path(a.owners_file))
    tpl = {t.id: t for t in load_templates(a.templates)}
    if a.template not in tpl:
        print(f"template {a.template} not under {a.templates}", file=sys.stderr)
        return 2
    ir = tpl[a.template].compile(schema)
    out = Path(a.out or f"data/workloads_explore/a4/{a.template}")
    sim = EnterpriseSim.from_config(common, {o: zones[o] for o in owners})
    data = Path(a.data_root)

    rows_out, outage_rows, all_reqs = [], [], []
    for o in owners:
        tp = data / "truth" / a.dataset / f"{o}.parquet"
        anp = data / "annotations" / a.method / f"{o}.parquet"
        if not (tp.exists() and anp.exists()):
            print(f"{o}: missing {tp if not tp.exists() else anp}", file=sys.stderr)
            return 2
        truth = load_owner_truth(o, zones[o], tp, anp, sim, common.protected_attribute)
        a4, ctl, counts = a4_targets(truth, ir, sim.consumers(o), sim, seed=a.seed)
        ra, oa = a4_requests(truth, a4, "W3cA4")
        rc, oc = a4_requests(truth, ctl, "W3cCTL")
        write_jsonl(ra, out / "W3cA4" / f"{o}.jsonl")
        write_jsonl(rc, out / "W3cCTL" / f"{o}.jsonl")
        outage_rows += oa + oc
        all_reqs += ra + rc
        rows_out.append({"owner": o, **counts})
        print(f"{o}: eligible {counts['n_eligible']}, A4 {counts['n_a4']}, ctl candidates {counts['n_ctl_candidates']}, "
              f"ctl {counts['n_ctl']} (provider-sensitive {counts['n_ctl_sensitive']})")
    op = write_outage_targets(outage_rows, out / "W3c" / "outage_targets.parquet")
    with (out / "counts.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["owner", "n_eligible", "n_a4", "n_ctl_candidates", "n_ctl", "n_ctl_sensitive"],
                           lineterminator="\n")
        w.writeheader()
        w.writerows(rows_out)

    # §9: the outage covers t_access of EVERY request of both groups (sim built as the harness builds it)
    dsim = sim.with_outages(outage_model(common, "adversarial", targets=op))
    bad = [q.request_id for q in all_reqs
           if dsim.provider_status("hr_calendar", q.t_access, owner=q.owner) != "unavailable"
           or dsim.provider_status("roster", q.t_access, owner=q.owner) != "unavailable"]
    tot = {k: sum(r[k] for r in rows_out) for k in ("n_eligible", "n_a4", "n_ctl_candidates", "n_ctl", "n_ctl_sensitive")}
    print(f"{a.template}: owners {len(rows_out)}, " + ", ".join(f"{k} {v}" for k, v in tot.items()))
    print(f"outage check: {len(all_reqs)} requests, {len(bad)} not covered")
    if bad:
        print("FAILED: outage does not cover", bad[:10], file=sys.stderr)
        return 4
    if tot["n_a4"] == 0 or tot["n_ctl"] == 0:
        print(f"STOP: {a.template} has n_a4 = {tot['n_a4']}, n_ctl = {tot['n_ctl']} (report to Lâm)", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
