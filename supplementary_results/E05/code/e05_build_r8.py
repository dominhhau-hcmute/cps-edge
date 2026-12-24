"""E05: workload R8 (W3f) + copies of W3b/W3e into data/workloads_explore/r8 (spec E05 §7 step 4).

    uv run python scripts/explore/e05_build_r8.py --owners-file configs/confirm_owners.txt

Exit 4 when a check fails: targets of W3f != targets of W3b/R1, first t_access differs, or a copied file differs.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from datetime import timedelta
from pathlib import Path


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main(argv=None) -> int:
    from cpsedge.attacks import load_owner_truth
    from cpsedge.attacks.r8 import spread_step, w3b_spread
    from cpsedge.attacks.w3 import targets
    from cpsedge.contracts import load_attributes, load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners
    from cpsedge.harness import read_owner_file
    from cpsedge.workloads import load_templates, read_assignment, read_jsonl
    from cpsedge.workloads.build import write_jsonl
    from cpsedge.workloads.templates import permitted_roles

    ap = argparse.ArgumentParser(prog="e05_build_r8")
    ap.add_argument("--owners-file", default="configs/confirm_owners.txt")
    ap.add_argument("--src", default="data/workloads_confirm")
    ap.add_argument("--out", default="data/workloads_explore/r8")
    ap.add_argument("--templates", default="bench/templates")
    ap.add_argument("--method", default="aci")
    ap.add_argument("--R", type=int, default=8)
    a = ap.parse_args(argv)

    common = load_common("configs/common.yaml")
    schema = load_attributes("schema/attributes.yaml")
    zones = load_owners("results/data/owners.csv")
    src, out = Path(a.src), Path(a.out)
    rows = {r.owner: r for r in read_assignment(src / "assignment.csv")}
    owners = [o for o in read_owner_file(Path(a.owners_file)) if o in rows]
    tpl = {t.id: t for t in load_templates(a.templates)}
    sim = EnterpriseSim.from_config(common, {o: zones[o] for o in owners})
    data = Path("data")
    bad = []
    n_zero, n_req, n_tg = 0, 0, 0
    states_per_target = []
    for o in owners:
        truth = load_owner_truth(o, zones[o], data / "truth" / "extrasensory" / f"{o}.parquet",
                                 data / "annotations" / a.method / f"{o}.parquet", sim, common.protected_attribute)
        ir = tpl[rows[o].template_id].compile(schema)
        roles = permitted_roles(ir, schema.full_domain("role"))
        consumers = [c for c in sim.consumers(o) if any(r in roles for r in c.roles)]
        tg = targets(truth, ir, consumers)
        reqs = w3b_spread(truth, tg, R=a.R)
        write_jsonl(reqs, out / "W3f" / f"{o}.jsonl")
        # check against W3b/R1 of the confirmatory workloads
        r1 = read_jsonl(src / "W3b" / "R1" / f"{o}.jsonl")
        key = lambda q: (q.consumer.id, q.interval.from_, q.interval.to)          # noqa: E731
        first = {key(q): q.t_access for q in reqs if q.workload.repeat_index == 0}
        want = {key(q): q.t_access for q in r1}
        if set(first) != set(want):
            bad.append(f"{o}: W3f targets != W3b/R1 targets ({len(first)} vs {len(want)})")
        elif any(first[k] != want[k] for k in want):
            bad.append(f"{o}: first t_access differs from W3b/R1")
        n_tg += len(tg)
        n_req += len(reqs)
        anchor = truth.window[0]
        for t in tg:
            st = spread_step(truth, t, a.R)
            n_zero += st == timedelta(0)
            ks = {int((t.end + timedelta(minutes=5) + k * st - anchor) // timedelta(hours=6)) for k in range(a.R)}
            states_per_target.append(len(ks))
        print(f"{o}: targets {len(tg)}, W3f requests {len(reqs)}")
    for sub in ("W3b", "W3e"):
        s, d = src / sub, out / sub
        if d.exists():
            shutil.rmtree(d)
        shutil.copytree(s, d)
        for p in s.rglob("*"):
            if p.is_file() and sha(p) != sha(d / p.relative_to(s)):
                bad.append(f"copy differs: {p}")
    import statistics
    print(f"W3f: owners {len(owners)}, targets {n_tg}, requests {n_req}, targets with step 0: {n_zero}, "
          f"distinct 6-h states per target (anchor = trace start): min {min(states_per_target, default=0)}, "
          f"median {statistics.median(states_per_target) if states_per_target else 0}, "
          f"max {max(states_per_target, default=0)}")
    if bad:
        for b in bad[:20]:
            print("FAILED:", b, file=sys.stderr)
        return 4
    print("checks ok: W3f targets = W3b/R1 targets, first t_access equal, W3b/W3e copies identical")
    return 0


if __name__ == "__main__":
    sys.exit(main())
