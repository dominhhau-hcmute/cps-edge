"""`cpsedge` command line (README "CLI tổng hợp"). Commands are added milestone by milestone."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _data_prepare(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.datasets.prepare import PrepareConfig, load_label_map, prepare_extrasensory

    if args.dataset != "extrasensory":
        print("only --dataset extrasensory is available now (StudentLife comes after the pilot)", file=sys.stderr)
        return 2
    common = load_common(args.config)
    strict = common.label_policy.strict_location_negative and not args.lenient_negative
    cfg = PrepareConfig(
        raw_root=Path(args.raw),
        absloc_root=Path(args.absloc) if args.absloc else None,
        data_root=Path(args.data),
        results_root=Path(args.results),
        common=common,
        labels=load_label_map(Path(args.label_map), "extrasensory"),
        strict_location_negative=strict,
    )
    owners = prepare_extrasensory(cfg)
    print(f"label policy: {'strict' if strict else 'lenient'} location negatives")
    inc = int(owners["included"].sum())
    print(f"prepared {len(owners)} owners ({inc} included, {len(owners) - inc} excluded) "
          f"-> {cfg.results_root / 'owners.csv'}")
    print(owners.groupby("reason", dropna=False).size().to_string())
    return 0


def _print_coverage(df, method: str) -> None:
    import pandas as pd

    ok = df[df["status"] == "ok"]
    bad = df[df["status"] != "ok"].drop_duplicates("owner")
    with pd.option_context("display.width", 180, "display.max_rows", 400):
        cols = ["owner", "class", "selected", "n_cal", "q_hat", "n_test", "coverage", "ci_lo", "ci_hi", "target",
                "frac_full_domain", "longest_miss_run_min"]
        print(ok[cols].round(4).to_string(index=False))
        if len(bad):
            print("\nnot evaluated:")
            print(bad[["owner", "status"]].to_string(index=False))
    t = ok[ok["class"] == "true"]
    if len(t) and method in ("mondrian", "marginal", "aci", "rolling"):
        ev = t[t.n_test > 0]
        below = int((ev.ci_hi < ev.target).sum())
        print(f"\nprotected class: {len(ev)} owners with test minutes, median coverage {ev.coverage.median():.4f}, "
              f"pooled {ev.covered.sum() / ev.n_test.sum():.4f}, owners whose 95% CI is entirely below the target: "
              f"{below}, median frac_full_domain {ev.frac_full_domain.median():.4f}, "
              f"longest miss run (max over owners) {int(ev.longest_miss_run_min.max())} min")
        if "selected" in df:
            print("models selected:", ok.drop_duplicates("owner").selected.value_counts().to_dict())


def _device_calibrate(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.predsvc.runner import (
        CalibrateConfig, calibrate_many, coverage_csv_path, owner_inputs, owner_outputs, select_owners)

    common = load_common(args.config)
    args.method = args.method or common.conformal.get("method", "mondrian")
    if args.gamma is None:
        args.gamma = float(common.conformal.get("aci_gamma", 0.005))
    attr = args.attr or common.protected_attribute
    eps = common.conformal.get("eps", {}).get(attr)
    if eps is None and args.method in ("mondrian", "marginal", "aci", "rolling"):
        print(f"no eps for {attr!r} in configs/common.yaml conformal.eps", file=sys.stderr)
        return 2
    cfg = CalibrateConfig(
        data_root=Path(args.data), results_root=Path(args.results), dataset=args.dataset,
        method=args.method, attr=attr, eps={k: float(v) for k, v in (eps or {}).items()},
        split_cfg=common.conformal.get("split", {}), model_kind=args.model, seed=common.seed,
        version=common.version, aci_gamma=args.gamma,
        label_delay_min=int(common.conformal.get("label_delay_min", 60)),
    )
    only = args.owners.split(",") if args.owners else None
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        only = read_owner_file(Path(args.owners_file))
    owners = select_owners(Path(args.owners_csv), only, args.limit)

    if args.no_bundle:
        _print_coverage(calibrate_many(cfg, owners), args.method)
        return 0

    from cpsedge.harness import RunBundle
    label = (Path(args.owners_file).stem.replace("_owners", "") if args.owners_file
             else "subset" if (args.owners or args.limit) else "all")
    kind = f"m6calib-{args.method}" + (f"-g{args.gamma}" if args.method == "aci" else "") + f"-{args.model}-{label}"
    argv = ["cpsedge", *sys.argv[1:]]
    with RunBundle(kind, common.version, root=args.bundle_root, argv=argv, purpose=args.purpose,
                   zip_bundle=not args.no_zip) as b:
        for c in (args.config, "configs/PREREG.md", "schema/attributes.yaml", "schema/sources.yaml",
                  "schema/label_map.yaml", args.owners_file):
            if c:
                b.add_config(c)
        b.add_input(args.owners_csv)
        b.add_inputs([Path(args.data) / "features" / args.dataset / "feature_names.json"])
        for o in owners:
            b.add_inputs(owner_inputs(cfg, o))

        df = calibrate_many(cfg, owners)
        _print_coverage(df, args.method)

        b.add_result(coverage_csv_path(cfg), "tables")
        for o in owners:
            outs = owner_outputs(cfg, o)
            for sub, path in outs.items():
                if path.exists():
                    b.add_result(path, sub)
        for _, row in df[df["status"] != "ok"].drop_duplicates("owner").iterrows():
            b.skip(row["owner"], row["status"])
        b.meta.update({
            "stage": "m6.calibrate", "dataset": args.dataset, "attr": attr, "method": args.method,
            "model": args.model, "eps": cfg.eps, "aci_gamma": args.gamma if args.method == "aci" else None,
            "label_delay_min": cfg.label_delay_min, "seed": common.seed, "owners": owners,
            "owners_file": args.owners_file, "evidence_type": "trace_replay",
            "n_owners_ok": int(df[df["status"] == "ok"].owner.nunique()),
        })
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 0


def _store_load(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_attributes, load_common, load_sources
    from cpsedge.record_store import RecordStore
    from cpsedge.record_store.load import load_all, owners_in

    common = load_common(args.config)
    method = args.method or common.conformal.get("method", "mondrian")
    attr = common.protected_attribute
    eps = {k: float(v) for k, v in common.conformal.get("eps", {}).get(attr, {}).items()}
    store_path = Path(args.store)
    if args.fresh and store_path.exists():
        store_path.unlink()          # a new file, never DELETE statements on the append-only tables
    store = RecordStore(store_path, load_attributes(args.attributes), load_sources(args.sources), role="device")
    only = None
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        only = read_owner_file(Path(args.owners_file))
    ann_dir = Path(args.data) / "annotations" / method
    owners = owners_in(ann_dir, only)
    if not owners:
        print(f"no annotations in {ann_dir}", file=sys.stderr)
        return 2
    done = load_all(store, ann_dir, owners, eps)
    for o, n in done.items():
        print(f"{o}: {'missing' if n < 0 else ('already loaded' if n == 0 else f'{n} records')}")
    print(store.as_role("admin").stats(), f"-> {store_path}")
    return 0


def _pilot_select(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.harness import PilotRule, write_pilot_file

    seed = args.seed if args.seed is not None else load_common(args.config).seed
    rule = PilotRule(n=args.n, min_days=args.min_days, min_ncal=args.min_ncal, seed=seed)
    try:
        chosen = write_pilot_file(Path(args.out), Path(args.owners_csv), rule, force=args.force)
    except FileExistsError as e:
        print(e, file=sys.stderr)
        return 2
    print(f"pilot ({len(chosen)} owners) -> {args.out}")
    print("\n".join(chosen))
    return 0


def _policy_store(args: argparse.Namespace):
    from cpsedge.contracts import load_attributes
    from cpsedge.policy_store import PolicyStore, load_mandatory

    schema = load_attributes(args.attributes)
    return PolicyStore(args.store, schema, mandatory=load_mandatory(args.mandatory, schema)), schema


def _policy_add(args: argparse.Namespace) -> int:
    from cpsedge.policy_store import PolicyStoreError, make_artifact
    from cpsedge.timecore import parse_utc

    store, schema = _policy_store(args)
    with store:
        last = store.latest(args.owner)
        n = (last.n + 1) if last else 1
        cedar = Path(args.cedar).read_text(encoding="utf-8")
        try:
            a = make_artifact(args.owner, n, parse_utc(args.effective_from), cedar, schema, nl=args.nl)
            retro = parse_utc(args.retroactive_from) if args.retroactive_from else None
            r = store.add_version(args.owner, a, retroactive_from=retro)
        except PolicyStoreError as e:
            print(e, file=sys.stderr)
            return 2
    print(f"{r.version}: {r.kind}" + (f", witness {r.witness}" if r.witness else "")
          + (f", retroactive from {args.retroactive_from}" if r.retroactive_from else ""))
    return 0


def _policy_list(args: argparse.Namespace) -> int:
    from cpsedge.timecore import format_utc

    store, _ = _policy_store(args)
    with store:
        for owner in ([args.owner] if args.owner else store.owners()):
            for v in store.versions(owner):
                retro = f"  retroactive_from={format_utc(v.retroactive_from)}" if v.retroactive_from else ""
                print(f"{v.label}  {v.change:<10} effective_from={format_utc(v.effective_from)}{retro}")
        for m in store.mandatory:
            print(f"{m.label}  mandatory")
    return 0


def _enterprise_simulate(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners, outage_model, simulate

    common = load_common(args.config)
    owners = load_owners(args.owners_csv, included_only=not args.all_owners)
    if not owners:
        print(f"no owners in {args.owners_csv}", file=sys.stderr)
        return 2
    sim = EnterpriseSim.from_config(common, owners)
    models = [outage_model(common, "burst")]
    targets = Path(args.targets)
    if targets.exists():
        models.append(outage_model(common, "adversarial", targets=targets))
    paths = simulate(sim, args.out, models)
    n_roster = sum(len(sim.roster(o)) for o in owners)
    print(f"{len(owners)} owners, {n_roster} on-call intervals, "
          f"{sum(len(m.intervals) for m in models)} outage intervals ({', '.join(m.mode for m in models)})")
    for k, v in paths.items():
        print(f"  {k}: {v}")
    return 0


def _workloads_build(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_attributes, load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners
    from cpsedge.workloads import build, load_templates, window_from_annotations

    common = load_common(args.config)
    schema = load_attributes(args.attributes)
    method = args.method or common.conformal.get("method", "mondrian")
    zones = load_owners(args.owners_csv)
    owners = sorted(zones)
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        owners = read_owner_file(Path(args.owners_file))
    ann = Path(args.data_root) / "annotations" / method
    windows = {}
    for o in owners:
        p = ann / f"{o}.parquet"
        if not p.exists():
            print(f"{o}: no annotations in {ann} (run device calibrate first); skipped", file=sys.stderr)
            continue
        windows[o] = window_from_annotations(p, o, zones[o])
    if not windows:
        return 2
    templates = load_templates(args.templates)
    if any(t.provisional for t in templates):
        print("note: provisional gold templates (pilot only; M17 replaces them)", file=sys.stderr)
    sim = EnterpriseSim.from_config(common, {o: zones[o] for o in windows})
    rep = build(windows, sim, templates, schema, seed=common.seed, out_dir=args.out, workloads=args.workloads,
                protected=common.protected_attribute)
    for r in rep.assignment:
        days = windows[r.owner].n_days
        counts = ", ".join(f"{w} {rep.counts[w][r.owner]}" for w in args.workloads)
        print(f"{r.owner}: {r.template_id}, {days} trace days, {counts}")
    print(f"assignment -> {rep.paths['assignment']}")
    return 0


def _override_template(rows, template_id):
    """--template: every owner gets the same template (PREREG X6, W3-home); the gold assignment is untouched."""
    if not template_id:
        return rows
    from cpsedge.workloads.templates import Assignment
    return [Assignment(r.owner, template_id, f"{r.owner}/{template_id}") for r in rows]


def _policy_load_gold(args: argparse.Namespace) -> int:
    from cpsedge.timecore import parse_utc
    from cpsedge.workloads import load_templates, publish_gold, read_assignment

    store, schema = _policy_store(args)
    with store:
        labels = publish_gold(store, _override_template(read_assignment(args.assignment), args.template),
                              load_templates(args.templates), schema, parse_utc(args.effective_from))
    for o, v in sorted(labels.items()):
        print(f"{o}: {v}")
    return 0


def _attacks_build(args: argparse.Namespace) -> int:
    from cpsedge.attacks import build_w3, load_owner_truth
    from cpsedge.contracts import load_attributes, load_common
    from cpsedge.enterprise_sim import EnterpriseSim, load_owners
    from cpsedge.workloads import load_templates, read_assignment

    common = load_common(args.config)
    schema = load_attributes(args.attributes)
    method = args.method or common.conformal.get("method", "mondrian")
    zones = load_owners(args.owners_csv)
    rows = {r.owner: r for r in _override_template(read_assignment(args.assignment), args.template)}
    owners = sorted(rows)
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        owners = [o for o in read_owner_file(Path(args.owners_file)) if o in rows]
    templates = {t.id: t for t in load_templates(args.templates)}
    if args.template and args.template not in templates:
        print(f"template {args.template} not under {args.templates}", file=sys.stderr)
        return 2
    sim = EnterpriseSim.from_config(common, {o: zones[o] for o in owners})
    data = Path(args.data_root)
    truths, gold = {}, {}
    for o in owners:
        tp = data / "truth" / args.dataset / f"{o}.parquet"
        ap = data / "annotations" / method / f"{o}.parquet"
        if not (tp.exists() and ap.exists()):
            print(f"{o}: missing {tp if not tp.exists() else ap}; skipped", file=sys.stderr)
            continue
        truths[o] = load_owner_truth(o, zones[o], tp, ap, sim, common.protected_attribute)
        gold[o] = templates[rows[o].template_id].compile(schema)
    rep = build_w3(truths, gold, sim, schema, out_dir=args.out)
    for o in sorted(truths):
        t = truths[o]
        cnt = ", ".join(f"{k} {v[o]}" for k, v in rep.counts.items() if o in v)
        print(f"{o}: |H_all| {len(t.H_all)}, |L| {len(t.L)}, targets {rep.targets[o]}; {cnt}")
    print(f"outage targets -> {rep.paths.get('W3c/outage_targets')}")
    return 0


def _run(args: argparse.Namespace) -> int:
    from cpsedge.contracts.config import read_yaml

    rq = (read_yaml(args.config) or {}).get("rq")
    if rq == "rq3":
        return _run_rq3(args)
    if rq != "rq1":
        print(f"{args.config}: rq {rq!r} not supported yet (rq1, rq3)", file=sys.stderr)
        return 2
    from cpsedge.harness.rq1 import load_rq1_config, print_summary, run_rq1

    cfg = load_rq1_config(args.config, owners_override=args.owners.split(",") if args.owners else None)
    cfg.extra.update({"keep_transcript": args.keep_transcript, "keep_release": args.keep_release})
    if args.no_bundle:
        res = run_rq1(cfg, jobs=args.jobs)
        print_summary(res)
        return 3 if res.violations else (4 if res.failed_checks or res.errors else 0)

    from cpsedge.harness import RunBundle
    argv = ["cpsedge", *sys.argv[1:]]
    kind = f"rq1-{cfg.stage}" + ("-subset" if args.owners else "")
    with RunBundle(kind, cfg.version, root=args.bundle_root, argv=argv, purpose=args.purpose,
                   zip_bundle=not args.no_zip) as b:
        for c in (args.config, cfg.common_path, "configs/PREREG.md", "configs/mandatory.yaml",
                  "configs/pilot_owners.txt", cfg.attributes_path, cfg.sources_path):
            if Path(c).exists():
                b.add_config(c)
        for p in sorted(Path("bench/templates").rglob("*.yaml")) + sorted(Path("bench/sensitivity").glob("*.yaml")):
            b.add_config(p)
        b.add_input(cfg.owners_csv)
        b.add_inputs([cfg.records_store, cfg.policy_store, Path(cfg.workloads_dir) / "assignment.csv"])
        b.add_inputs(sorted({cfg.store_of(cfg.method_of(a)) for a in cfg.arms} - {cfg.records_store}))
        tgt = Path(cfg.workloads_dir) / "W3c" / "outage_targets.parquet"
        if tgt.exists():
            b.add_input(tgt)
        from cpsedge.harness.rq1 import unit_file
        for o in cfg.owners:
            b.add_inputs([p for p in (unit_file(cfg, o, w, R) for w, R in cfg.units()) if p.exists()])
        res = run_rq1(cfg, jobs=args.jobs)
        print_summary(res)
        for k, pth in res.paths.items():
            b.add_result(pth, "tables")
        for o in cfg.owners:
            f = cfg.run_dir / "raw" / o / "final.jsonl"
            if f.exists():
                b.add_result(f, f"raw/{o}")
        for o, e in res.errors.items():
            b.skip(o, e)
        b.meta.update({"stage": f"rq1.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners,
                       "arms": cfg.arms, "workloads": cfg.workloads, "repeats": cfg.repeats, "method": cfg.method,
                       "evidence_type": "trace_replay", "theorem4_violations": len(res.violations),
                       "failed_checks": len(res.failed_checks), "provisional_gold": True})
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 3 if res.violations else (4 if res.failed_checks or res.errors else 0)


def _run_rq3(args: argparse.Namespace) -> int:
    from cpsedge.harness.rq3 import load_rq3_config, print_summary, run_rq3

    cfg = load_rq3_config(args.config, owners_override=args.owners.split(",") if args.owners else None)
    if args.no_bundle:
        res = run_rq3(cfg, jobs=args.jobs)
        print_summary(res)
        return 4 if res.failed_checks or res.errors else 0
    from cpsedge.harness import RunBundle
    argv = ["cpsedge", *sys.argv[1:]]
    kind = f"rq3-{cfg.stage}" + ("-subset" if args.owners else "")
    with RunBundle(kind, cfg.version, root=args.bundle_root, argv=argv, purpose=args.purpose,
                   zip_bundle=not args.no_zip) as b:
        for c in (args.config, cfg.common_path, "configs/PREREG.md", "configs/mandatory.yaml",
                  "configs/pilot_owners.txt", cfg.attributes_path, cfg.sources_path):
            if Path(c).exists():
                b.add_config(c)
        for p in sorted(Path("bench/templates").rglob("*.yaml")):
            b.add_config(p)
        b.add_input(cfg.owners_csv)
        b.add_inputs([cfg.records_store, cfg.policy_store, Path(cfg.workloads_dir) / "assignment.csv"])
        b.add_inputs(sorted({cfg.store_of(cfg.method_of(a)) for a in cfg.arms} - {cfg.records_store}))
        b.add_inputs([p for p in (Path(cfg.workloads_dir) / cfg.workload / f"{o}.jsonl" for o in cfg.owners)
                      if p.exists()])
        res = run_rq3(cfg, jobs=args.jobs)
        print_summary(res)
        for pth in res.paths.values():
            b.add_result(pth, "tables")
        for o in cfg.owners:
            for name in ("final", "acquisition"):
                f = cfg.run_dir / "raw" / o / f"{name}.jsonl"
                if f.exists():
                    b.add_result(f, f"raw/{o}")
        for o, e in res.errors.items():
            b.skip(o, e)
        b.meta.update({"stage": f"rq3.{cfg.stage}", "config_sha256": cfg.config_sha256, "owners": cfg.owners,
                       "cells": [c.name for c in cfg.cells()], "outages": cfg.outages, "owner_sim": cfg.owner,
                       "failed_checks": len(res.failed_checks), "provisional_gold": True,
                       "note": "no human answers prompts; prompt counts are simulation outputs"})
    print(f"\nbundle -> {b.dir}" + (f"\nzip    -> {b.zip_path}" if b.zip_path else ""))
    return 4 if res.failed_checks or res.errors else 0


def _device_geofence(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.predsvc.geofence import geofence_many
    from cpsedge.predsvc.runner import select_owners

    common = load_common(args.config)
    attr = args.attr or common.protected_attribute
    eps = {k: float(v) for k, v in (common.conformal.get("eps", {}).get(attr) or {}).items()}
    only = None
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        only = read_owner_file(Path(args.owners_file))
    owners = select_owners(Path(args.owners_csv), only, None)
    run = lambda: geofence_many(args.data, args.dataset, owners, attr, eps,  # noqa: E731
                                common.conformal.get("split", {}), args.acc, args.results, common.version)
    if args.no_bundle:
        df = run()
    else:
        from cpsedge.harness import RunBundle
        kind = f"m6geo-a{int(args.acc)}-" + (Path(args.owners_file).stem.replace("_owners", "") if args.owners_file
                                             else "all")
        with RunBundle(kind, common.version, root=args.bundle_root, argv=["cpsedge", *sys.argv[1:]],
                       purpose=args.purpose, zip_bundle=not args.no_zip) as b:
            for c in (args.config, "configs/PREREG.md", args.owners_file):
                if c:
                    b.add_config(c)
            df = run()
            b.add_result(Path(args.results) / "m6" / f"geofence_coverage_a{int(args.acc)}-{common.version}.csv",
                         "tables")
            for o in owners:
                for m in (f"geofence_a{int(args.acc)}", "mondrian_geo"):
                    for suf in (".parquet", ".calibration.json"):
                        p = Path(args.data) / "annotations" / m / f"{o}{suf}"
                        if p.exists():
                            b.add_result(p, m)
            b.meta.update({"stage": "m6.geofence", "attr": attr, "acc_m": args.acc, "eps": eps, "owners": owners})
    ok = df[df["status"] == "ok"] if "status" in df else df
    with pd_display():
        print(ok.to_string(index=False) if len(ok) else "(no owner with coordinates)")
    bad = df[df["status"] != "ok"] if "status" in df else df.iloc[0:0]
    for _, r in bad.iterrows():
        print(f"{r['owner']}: {r['status']}", file=sys.stderr)
    return 0


class pd_display:
    def __enter__(self):
        import pandas as pd
        self._o = pd.get_option("display.width")
        pd.set_option("display.width", 200)
        pd.set_option("display.float_format", lambda v: f"{v:.4f}")

    def __exit__(self, *exc):
        import pandas as pd
        pd.set_option("display.width", self._o)
        pd.reset_option("display.float_format")


def _field_serve(args: argparse.Namespace) -> int:
    from cpsedge.field import serve
    serve(args.db, args.token, args.host, args.port, args.zone)
    return 0


def _device_threshold(args: argparse.Namespace) -> int:
    from cpsedge.contracts import load_common
    from cpsedge.predsvc.runner import select_owners
    from cpsedge.predsvc.threshold import GRID, threshold_many

    common = load_common(args.config)
    attr = args.attr or common.protected_attribute
    eps = common.conformal.get("eps", {}).get(attr) or {}
    target = float(args.target if args.target is not None else eps.get("true", 0.01))
    only = None
    if args.owners_file:
        from cpsedge.harness import read_owner_file
        only = read_owner_file(Path(args.owners_file))
    owners = select_owners(Path(args.owners_csv), only, None)
    grid = tuple(float(x) for x in args.grid.split(",")) if args.grid else GRID
    df = threshold_many(args.data, owners, target, grid, args.source, args.results, common.version)
    with pd_display():
        print(f"target leak = {target} (eps_true of {attr}); grid = {list(grid)}")
        print(df.to_string(index=False))
    return 0


def _llm_check(args: argparse.Namespace) -> int:
    """Three fixed prompts through the real model: reachability, latency, and how it treats an unknown atHome."""
    import time as _t

    from cpsedge.pdp.evaluators.llm_eval import build_prompt, call_ollama, parse_decision

    policy = ('permit (principal in Role::"supervisor", action == Action::"read", resource)\n'
              '  when { context.dayType == "work" && context.minute >= 480 && context.minute <= 1020 };\n'
              'forbid (principal, action == Action::"read", resource) when { context.atHome };')
    cases = [("not at home, working hours", {"dayType": "work", "minute": 600, "atHome": False}, "permit"),
             ("at home, working hours", {"dayType": "work", "minute": 600, "atHome": True}, "deny"),
             ("atHome UNKNOWN, working hours", {"dayType": "work", "minute": 600, "atHome": [True, False]}, "deny")]
    ok = True
    for model in args.model:
        print(f"== {model}")
        for label, ctx, want in cases:
            t0 = _t.time()
            try:
                r = call_ollama(model, args.seed, build_prompt(policy, ["supervisor"], "read", ctx))
            except Exception as e:
                print(f"   {label}: ERROR {e}")
                ok = False
                break
            got = parse_decision(r["text"])
            mark = "ok" if got == want else ("UNSAFE" if got == "permit" else "differs")
            print(f"   {label:32s} -> {got or 'INVALID':7s} (sound answer: {want}; {mark})  {_t.time() - t0:5.1f} s"
                  f"   raw: {r['text'][:60]!r}")
    return 0 if ok else 1


def _field_export(args: argparse.Namespace) -> int:
    from datetime import datetime as _dt

    from cpsedge.field.export import export_all

    out = Path(args.out) if args.out else Path("results/field") / _dt.now().strftime("%Y%m%dT%H%M%S")
    rows = export_all(args.db, out, args.zone, args.device, args.label_window, args.acc_floor, args.cal_frac)
    for s in rows:
        if s.get("status") != "ok":
            print(f"{s.get('name') or s['device'][:8]}: {s.get('status')}")
            continue
        print(f"{s['name'] or s['device'][:8]:20s} {s['minutes']:5d} min  GPS {s['fix_coverage']:.0%}  "
              f"home from {s['home_from']:6s} r={s['r_m']} m  labels {s['labelled_minutes']} ({s['labelled_home']} home)  "
              f"GEOFENCE cov {s['all_geofence_coverage'] if s['all_geofence_coverage'] is None else round(s['all_geofence_coverage'], 3)} "
              f"L {s['all_geofence_L']}  CP cov {s['all_cp_coverage'] if s['all_cp_coverage'] is None else round(s['all_cp_coverage'], 3)} "
              f"L {s['all_cp_L']}")
    print(f"-> {out / 'report.html'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="cpsedge")
    sub = p.add_subparsers(dest="cmd", required=True)

    data = sub.add_parser("data", help="dataset adapters (M3)")
    dsub = data.add_subparsers(dest="data_cmd", required=True)
    prep = dsub.add_parser("prepare", help="raw dataset -> truth/features parquet + owners.csv")
    prep.add_argument("--dataset", required=True, choices=["extrasensory", "studentlife"])
    prep.add_argument("--raw", default="data/raw/extrasensory")
    prep.add_argument("--absloc", default="data/raw/extrasensory_absloc")
    prep.add_argument("--data", default="data")
    prep.add_argument("--results", default="results/data")
    prep.add_argument("--config", default="configs/common.yaml")
    prep.add_argument("--label-map", default="schema/label_map.yaml")
    prep.add_argument("--lenient-negative", action="store_true",
                      help="sensitivity run: every 0 label counts as False (primary mode is strict, see PREREG D1)")
    prep.set_defaults(func=_data_prepare)

    dev = sub.add_parser("device", help="on-device predicate service (M6)")
    dsub2 = dev.add_subparsers(dest="device_cmd", required=True)
    cal = dsub2.add_parser("calibrate", help="fit on train, calibrate, annotate the test part")
    cal.add_argument("--method", default=None, choices=["mondrian", "marginal", "argmax", "aci", "rolling"],
                     help="default: conformal.method of common.yaml (aci, PREREG D4)")
    cal.add_argument("--gamma", type=float, default=None,
                     help="ACI step; default conformal.aci_gamma of common.yaml (0.005, PREREG D4)")
    cal.add_argument("--dataset", default="extrasensory")
    cal.add_argument("--attr", default=None, help="default: protected_attribute of common.yaml")
    cal.add_argument("--model", default="hgb_select", choices=["hgb_select", "hgb", "logreg"],
                     help="hgb_select (default, PREREG D2): grid chosen by log-loss on the last train day")
    cal.add_argument("--owners", default=None, help="comma separated owner ids (default: every included owner)")
    cal.add_argument("--owners-file", default=None, help="file with one owner per line, e.g. configs/pilot_owners.txt")
    cal.add_argument("--limit", type=int, default=None, help="only the first N included owners")
    cal.add_argument("--owners-csv", default="results/data/owners.csv")
    cal.add_argument("--data", default="data")
    cal.add_argument("--results", default="results")
    cal.add_argument("--config", default="configs/common.yaml")
    cal.add_argument("--purpose", default="", help="one line saved in README.txt / run_meta.json")
    cal.add_argument("--bundle-root", default="results/bundles")
    cal.add_argument("--no-bundle", action="store_true", help="do not create a result bundle")
    cal.add_argument("--no-zip", action="store_true", help="bundle folder only, no .zip")
    cal.set_defaults(func=_device_calibrate)

    st = sub.add_parser("store", help="record store (M7)")
    ssub = st.add_subparsers(dest="store_cmd", required=True)
    ld = ssub.add_parser("load", help="frozen annotations -> store/records.sqlite")
    ld.add_argument("--method", default=None, help="annotation method folder (default: conformal.method, aci)")
    ld.add_argument("--owners-file", default=None)
    ld.add_argument("--store", default="store/records.sqlite")
    ld.add_argument("--fresh", action="store_true", help="start a new store file")
    ld.add_argument("--data", default="data")
    ld.add_argument("--config", default="configs/common.yaml")
    ld.add_argument("--attributes", default="schema/attributes.yaml")
    ld.add_argument("--sources", default="schema/sources.yaml")
    ld.set_defaults(func=_store_load)

    pil = sub.add_parser("pilot", help="pilot stage (M18 §M18.6)")
    psub = pil.add_subparsers(dest="pilot_cmd", required=True)
    sel = psub.add_parser("select", help="draw the pilot owners by PREREG D3")
    sel.add_argument("--n", type=int, default=10)
    sel.add_argument("--min-days", type=int, default=7)
    sel.add_argument("--min-ncal", type=int, default=200)
    sel.add_argument("--seed", type=int, default=None, help="default: seed of configs/common.yaml")
    sel.add_argument("--owners-csv", default="results/data/owners.csv")
    sel.add_argument("--out", default="configs/pilot_owners.txt")
    sel.add_argument("--config", default="configs/common.yaml")
    sel.add_argument("--force", action="store_true", help="redraw an existing file (record a Deviation)")
    sel.set_defaults(func=_pilot_select)

    pol = sub.add_parser("policy", help="policy store (M12)")
    polsub = pol.add_subparsers(dest="policy_cmd", required=True)
    for name, func, hlp in (("add", _policy_add, "add the next version of an owner's policy (Cedar file)"),
                            ("list", _policy_list, "list versions and mandatory rules")):
        c = polsub.add_parser(name, help=hlp)
        c.add_argument("--store", default="store/policy.sqlite")
        c.add_argument("--attributes", default="schema/attributes.yaml")
        c.add_argument("--mandatory", default="configs/mandatory.yaml")
        c.add_argument("--owner", required=(name == "add"))
        if name == "add":
            c.add_argument("--cedar", required=True, help="Cedar policy file")
            c.add_argument("--effective-from", required=True, help="UTC, e.g. 2026-11-01T00:00:00Z")
            c.add_argument("--retroactive-from", default=None,
                           help="only for an expansion the owner applies to older records (default: No)")
            c.add_argument("--nl", default="", help="the owner's statement in natural language")
        c.set_defaults(func=func)

    ent = sub.add_parser("enterprise", help="enterprise simulator (M4)")
    esub = ent.add_subparsers(dest="enterprise_cmd", required=True)
    es = esub.add_parser("simulate", help="HR calendar, roster, outages, consumers -> data/enterprise/*.parquet")
    es.add_argument("--config", default="configs/common.yaml")
    es.add_argument("--owners-csv", default="results/data/owners.csv")
    es.add_argument("--out", default="data/enterprise")
    es.add_argument("--targets", default="data/workloads/W3c/outage_targets.parquet",
                    help="W3c targets of M19; adversarial outages are written only if the file exists")
    es.add_argument("--all-owners", action="store_true", help="also owners excluded by M3")
    es.set_defaults(func=_enterprise_simulate)

    wl = sub.add_parser("workloads", help="request generators W1, W2, W4 (M5)")
    wsub = wl.add_subparsers(dest="workloads_cmd", required=True)
    wb = wsub.add_parser("build", help="data/workloads/<W>/<owner>.jsonl + assignment.csv")
    wb.add_argument("--config", default="configs/common.yaml")
    wb.add_argument("--attributes", default="schema/attributes.yaml")
    wb.add_argument("--owners-csv", default="results/data/owners.csv")
    wb.add_argument("--owners-file", default=None)
    wb.add_argument("--method", default=None, help="annotations to take the trace window from (default: common.yaml)")
    wb.add_argument("--data-root", default="data")
    wb.add_argument("--templates", default="bench/templates")
    wb.add_argument("--out", default="data/workloads")
    wb.add_argument("--workloads", nargs="+", default=["W1", "W2", "W4"], choices=["W1", "W2", "W4"])
    wb.set_defaults(func=_workloads_build)

    lg = polsub.add_parser("load-gold", help="publish each owner's gold policy (assignment.csv) as v1")
    lg.add_argument("--store", default="store/policy.sqlite")
    lg.add_argument("--attributes", default="schema/attributes.yaml")
    lg.add_argument("--mandatory", default="configs/mandatory.yaml")
    lg.add_argument("--assignment", default="data/workloads/assignment.csv")
    lg.add_argument("--templates", default="bench/templates")
    lg.add_argument("--effective-from", default="2026-01-01T00:00:00Z")
    lg.add_argument("--template", default=None,
                    help="give EVERY owner this template id (W3-home: G-H0 with --templates bench/sensitivity)")
    lg.set_defaults(func=_policy_load_gold)

    at = sub.add_parser("attacks", help="adversarial workloads W3a-W3e (M19)")
    asub = at.add_subparsers(dest="attacks_cmd", required=True)
    ab = asub.add_parser("build", help="data/workloads/W3*/<owner>.jsonl + W3c/outage_targets.parquet")
    ab.add_argument("--config", default="configs/common.yaml")
    ab.add_argument("--attributes", default="schema/attributes.yaml")
    ab.add_argument("--owners-csv", default="results/data/owners.csv")
    ab.add_argument("--owners-file", default=None)
    ab.add_argument("--assignment", default="data/workloads/assignment.csv")
    ab.add_argument("--templates", default="bench/templates")
    ab.add_argument("--method", default=None, help="annotations (frozen sets) to read (default: common.yaml)")
    ab.add_argument("--dataset", default="extrasensory")
    ab.add_argument("--data-root", default="data")
    ab.add_argument("--out", default="data/workloads")
    ab.add_argument("--template", default=None, help="give EVERY owner this template id (W3-home, PREREG X6)")
    ab.set_defaults(func=_attacks_build)

    rn = sub.add_parser("run", help="run an experiment config (M18): rq1, rq3")
    rn.add_argument("--config", required=True)
    rn.add_argument("--jobs", type=int, default=1, help="owners in parallel")
    rn.add_argument("--owners", default=None, help="comma-separated subset (debugging)")
    rn.add_argument("--purpose", default="")
    rn.add_argument("--keep-transcript", action="store_true", help="also write transcript.jsonl (RQ4 needs it)")
    rn.add_argument("--keep-release", action="store_true", help="also write release.jsonl (C5)")
    rn.add_argument("--no-bundle", action="store_true")
    rn.add_argument("--no-zip", action="store_true")
    rn.add_argument("--bundle-root", default="results/bundles")
    rn.set_defaults(func=_run)

    gf = dsub2.add_parser("geofence", help="M6.9 geofence evidence: geofence_a<acc> and mondrian_geo annotations")
    gf.add_argument("--config", default="configs/common.yaml")
    gf.add_argument("--attr", default=None)
    gf.add_argument("--acc", type=float, default=50.0, help="assumed GPS accuracy in m (20, 50, 100, 200)")
    gf.add_argument("--dataset", default="extrasensory")
    gf.add_argument("--data", default="data")
    gf.add_argument("--results", default="results")
    gf.add_argument("--owners-csv", default="results/data/owners.csv")
    gf.add_argument("--owners-file", default=None)
    gf.add_argument("--purpose", default="")
    gf.add_argument("--no-bundle", action="store_true")
    gf.add_argument("--no-zip", action="store_true")
    gf.add_argument("--bundle-root", default="results/bundles")
    gf.set_defaults(func=_device_geofence)

    fl = sub.add_parser("field", help="field test with the Android GPS app (PREREG X7)")
    fsub = fl.add_subparsers(dest="field_cmd", required=True)
    fs = fsub.add_parser("serve", help="receive GPS batches from the phones; health page at /?token=...")
    fs.add_argument("--db", default="store/field.sqlite")
    fs.add_argument("--token", required=True, help="shared secret typed into the app (at least 8 characters)")
    fs.add_argument("--host", default="0.0.0.0")
    fs.add_argument("--port", type=int, default=8000)
    fs.add_argument("--zone", default="Asia/Ho_Chi_Minh")
    fs.set_defaults(func=_field_serve)
    fe = fsub.add_parser("export", help="field data -> minute grid, GEOFENCE / GEOFENCE-CP sets, decisions, report.html")
    fe.add_argument("--db", default="store/field.sqlite")
    fe.add_argument("--out", default=None, help="default results/field/<time>")
    fe.add_argument("--device", default=None, help="one phone: id, id prefix or name")
    fe.add_argument("--zone", default="Asia/Ho_Chi_Minh")
    fe.add_argument("--label-window", type=int, default=10, help="minutes on each side of a self-report")
    fe.add_argument("--acc-floor", type=float, default=5.0, help="smallest GPS accuracy used (m)")
    fe.add_argument("--cal-frac", type=float, default=0.5, help="share of the labelled time span used to calibrate CP")
    fe.set_defaults(func=_field_export)

    th = dsub2.add_parser("threshold", help="THR-TUNED evidence: tuned τ on π̂ (annotations/threshold)")
    th.add_argument("--config", default="configs/common.yaml")
    th.add_argument("--attr", default=None)
    th.add_argument("--source", default="aci", help="annotation folder whose π̂ and cal_scores are used")
    th.add_argument("--target", type=float, default=None, help="target leak rate (default: eps_true)")
    th.add_argument("--grid", default=None, help="comma list of τ (default 0.5,0.6,0.7,0.8,0.9,0.95,0.99)")
    th.add_argument("--data", default="data")
    th.add_argument("--results", default="results")
    th.add_argument("--owners-csv", default="results/data/owners.csv")
    th.add_argument("--owners-file", default=None)
    th.set_defaults(func=_device_threshold)

    lm = sub.add_parser("llm", help="arm LLM helpers (Ollama)")
    lsub = lm.add_subparsers(dest="llm_cmd", required=True)
    lc = lsub.add_parser("check", help="reachability, latency and 3 sample decisions per model")
    lc.add_argument("--model", nargs="+", default=["qwen2.5:32b", "llama3.1:latest"])
    lc.add_argument("--seed", type=int, default=0)
    lc.set_defaults(func=_llm_check)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
