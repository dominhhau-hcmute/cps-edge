"""RQ5: LLM-assisted policy authoring with checks (spec 08 RQ5 row; paper Table 4 H5).

    uv run python -m cpsedge.harness.rq5 --config configs/rq5/confirm.yaml
    uv run python -m cpsedge.harness.rq5 --config configs/rq5/confirm.yaml --cards --splits dev --models qwen2.5:32b \
        --seeds 0 --gold draft                                              # smoke test before writers / gold

For every statement x model x seed:
  ONESHOT  one candidate at temperature 0; valid -> ACCEPT, else ABSTAIN
  SC       k candidates at temperature 0.7; the largest equivalence class (no questions)
  OURS     the same k candidates through M11 with a simulated owner (eta, delta), every strategy x p; REGENERATE
           calls M9 again with the labelled situations as constraints (at most R times)
  gold_removed (ablation): OURS with every gold-equivalent candidate removed and no regeneration; the right
           outcome is ABSTAIN, accepting is a wrong policy
The simulated owner answers from the gold; for an F8 statement it holds one reading, rotating with the statement
and seed. Accuracy and over-permissiveness are judged against that same reading.

Outputs in out_dir/<version>/:
  candidates.csv   one row per candidate: valid, class, equivalent to gold, over-permissive
  outcomes.csv     one row per statement x model x seed x pipeline (x eta): state, accepted_equiv,
                   accepted_overperm, questions, probes, regenerations, gold_in_candidates
  dialogs.jsonl    the M11 dialogs (OURS)
  goldremoved.csv  the ablation
  summary.csv      rates by pipeline x model x split x eta (+ security_critical)
  h5.json          the H5 verdict (rule fixed in the config)
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml


# ------------------------------------------------------------------------------------------ gold
@dataclass
class RulesPolicy:
    """A policy given as bench rules (draft gold) or as adjudicated form rules."""
    rules: list

    def decide(self, w):
        from cpsedge.bench.rq5_templates import decide
        return decide(self.rules, w)

    def constants(self, attr):
        out = set()

        def walk(c):
            if c is None:
                return
            if c.op in ("and", "or", "not"):
                for x in c.args:
                    walk(x)
            elif c.op == "cmp" and c.args[0] == attr:
                out.add(c.args[2])
        for r in self.rules:
            walk(r.when)
        return out

    def permit_part(self):
        return RulesPolicy([r for r in self.rules if r.effect == "permit"])


def gold_policies(bench: Path, mode: str) -> dict:
    """{template id or F8 reading id: RulesPolicy}."""
    from cpsedge.bench.rq5_annotate import policy_rules
    from cpsedge.bench.rq5_templates import all_templates

    out = {}
    if mode == "adjudicated":
        g = json.loads((bench / "gold.json").read_text(encoding="utf-8"))["policies"]
        for name, d in g.items():
            out[name] = RulesPolicy(policy_rules(d["rules"]))
        return out
    for t in all_templates():
        if t.interpretations:
            for i in t.interpretations:
                out[i["id"]] = RulesPolicy(i["rules"])
        else:
            out[t.id] = RulesPolicy(t.rules)
    return out


def security_critical(policy: RulesPolicy) -> bool:
    """The gold protects something: a forbid, or a negated condition (spec: misreadings that drop it are
    over-permissive)."""
    def has_not(c):
        return c is not None and (c.op == "not" or (c.op in ("and", "or") and any(has_not(x) for x in c.args)))
    return any(r.effect == "forbid" or has_not(r.when) for r in policy.rules)


# ------------------------------------------------------------------------------------------ config
@dataclass
class Rq5Config:
    raw: dict
    path: str
    sha: str
    version: str

    def __getattr__(self, k):
        try:
            return self.raw[k]
        except KeyError as e:
            raise AttributeError(k) from e


def load_config(path: str) -> Rq5Config:
    from cpsedge.contracts import config_sha256, load_common

    d = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if d.get("rq") != "rq5":
        raise ValueError(f"{path}: rq must be rq5")
    return Rq5Config(d, path, config_sha256(path), load_common("configs/common.yaml").version)


# ------------------------------------------------------------------------------------------ one statement
def compile_cands(raw, schema) -> list:
    from cpsedge.compiler import compile_cedar
    from cpsedge.disambiguator.m11 import Cand, IRPolicy

    out = []
    for c in raw:
        if not c.valid:
            continue
        try:
            out.append(Cand(c.candidate, IRPolicy(compile_cedar(c.cedar, schema), c.cedar), c.cedar))
        except Exception:  # noqa: BLE001 - validate() passed, so this is rare; treat as invalid
            continue
    return out


def run_statement(cfg: Rq5Config, s: dict, model: str, seed: int, gold, schema, examples, log,
                  audit_home: bool = False) -> dict:
    from cpsedge.authoring.m9 import propose
    from cpsedge.disambiguator import m11

    sid = s["id"]
    out = {"candidates": [], "outcomes": [], "dialogs": [], "goldremoved": []}
    base = {"statement_id": sid, "template_id": s["template_id"], "family": s.get("family", s["template_id"][2:4]),
            "split": s["split"], "writer_id": s.get("writer_id", ""), "lang": s.get("lang", ""),
            "source": s.get("source", ""), "model": model,
            "seed": seed, "reading": s["_reading"], "security_critical": s["_security_critical"]}

    def judge(cedar_idx, pool):
        if cedar_idx is None:
            return None, None
        c = next(x for x in pool if x.index == cedar_idx)
        return m11.equivalent(c.policy, gold), m11.over_permissive(c.policy, gold)

    # E02 (--audit-home): does the accepted policy permit some at-home situation, and more than the gold?
    if audit_home:
        from cpsedge.disambiguator.audit import home_leak, permits_home
        gold_ph = permits_home(gold)

    def audit(cedar_idx, pool) -> dict:
        if not audit_home:
            return {}
        if cedar_idx is None:
            return {"gold_permits_home": gold_ph, "accepted_permits_home": None, "accepted_home_leak": None}
        c = next(x for x in pool if x.index == cedar_idx)
        return {"gold_permits_home": gold_ph, "accepted_permits_home": permits_home(c.policy),
                "accepted_home_leak": home_leak(c.policy, gold)}

    # ONESHOT
    one = propose(s["nl"], 1, model, 0.0, seed, statement_id=sid, template_id=s["template_id"], schema=schema,
                  examples=examples)
    pool1 = compile_cands(one, schema)
    eq1, op1 = judge(pool1[0].index, pool1) if pool1 else (None, None)
    out["outcomes"].append({**base, "pipeline": "ONESHOT", "strategy": "", "p": "", "eta": "",
                            "state": "ACCEPT" if pool1 else "ABSTAIN", "accepted_equiv": eq1, "accepted_overperm": op1,
                            "questions": 0, "probes": 0, "regenerations": 0, "gold_in_candidates": bool(eq1),
                            **audit(pool1[0].index if pool1 else None, pool1)})
    # k candidates shared by SC and OURS
    k, temp = int(cfg.k), float(cfg.temperature)
    raw = propose(s["nl"], k, model, temp, seed, statement_id=sid, template_id=s["template_id"], schema=schema,
                  examples=examples)
    pool = compile_cands(raw, schema)
    G = m11.grid([c.policy for c in pool] + [gold]) if pool else []
    cls = m11.classes_of(pool, m11.grid([c.policy for c in pool])) if pool else []
    cls_of = {c.index: i for i, cl in enumerate(cls) for c in cl}
    gold_in = False
    for c in raw:
        row = {**base, "candidate": c.candidate, "valid": c.valid, "errors": "; ".join(c.errors)[:300]}
        pc = next((x for x in pool if x.index == c.candidate), None)
        if pc is not None:
            e = all(pc.policy.decide(w) == gold.decide(w) for w in G)
            o = any(pc.policy.decide(w) and not gold.decide(w) for w in G)
            gold_in |= e
            row.update({"class": cls_of.get(c.candidate), "equiv_gold": e, "over_permissive": o})
        out["candidates"].append(row)
    sc = m11.self_consistency(pool, sid)
    eq, op = judge(sc.accepted_index, pool)
    out["outcomes"].append({**base, "pipeline": "SC", "strategy": "", "p": "", "eta": "", "state": sc.state,
                            "accepted_equiv": eq, "accepted_overperm": op, "questions": 0, "probes": 0,
                            "regenerations": 0, "gold_in_candidates": gold_in, "classes_initial": sc.classes_initial,
                            **audit(sc.accepted_index, pool)})

    ours = cfg.pipelines["OURS"]
    owner_cfg = cfg.owner
    for eta in owner_cfg["eta"]:
        for strat in ours["strategies"]:
            for p in ours["p"]:
                rounds = {"n": 0}
                pools = {"all": list(pool)}

                def regen(labelled, _eta=eta, _strat=strat, _p=p):
                    rounds["n"] += 1
                    new = propose(s["nl"], k, model, temp, seed, statement_id=sid, template_id=s["template_id"],
                                  schema=schema, examples=examples, labelled=labelled, round_=rounds["n"])
                    cs = compile_cands(new, schema)
                    for c in cs:
                        c.index += 100 * rounds["n"]
                    pools["all"] += cs
                    return cs
                owner = m11.SimulatedOwner(gold, eta=float(eta), delta=float(owner_cfg["delta"]),
                                           seed=f"{sid}/{model}/{seed}/{eta}/{strat}/{p}")
                r = m11.disambiguate(pool, owner, strategy=strat, p=int(p), R=int(ours["R"]),
                                     budget=int(ours["budget"]), statement_id=sid, regenerate=regen)
                eq, op = judge(r.accepted_index, pools["all"])
                out["outcomes"].append({**base, "pipeline": "OURS", "strategy": strat, "p": p, "eta": eta,
                                        "state": r.state, "accepted_equiv": eq, "accepted_overperm": op,
                                        "questions": r.questions, "probes": r.probes,
                                        "regenerations": r.regenerations, "gold_in_candidates": gold_in,
                                        "classes_initial": r.classes_initial, "reason": r.reason,
                                        **audit(r.accepted_index, pools["all"])})
                out["dialogs"].append({**base, "pipeline": "OURS", "strategy": strat, "p": p, "eta": eta,
                                       **r.to_json(),
                                       "regenerated": [{"index": c.index, "cedar": c.cedar}
                                                       for c in pools["all"] if c.index >= 100]})
    gr = cfg.gold_removed
    if gr and gold_in:
        left = [c for c in pool if not m11.equivalent(c.policy, gold)]
        for p in gr["p"]:
            owner = m11.SimulatedOwner(gold, eta=float(gr["eta"]), delta=0.0, seed=f"{sid}/{model}/{seed}/gr/{p}")
            r = m11.disambiguate(left, owner, strategy=gr["strategy"], p=int(p), R=0,
                                 budget=int(ours["budget"]), statement_id=sid) if left else \
                m11.AuthoringResult(sid, "ABSTAIN", None, None, 0, 0, 0, 0, "no candidate left")
            row = {**base, "p": p, "state": r.state, "wrong_accept": r.state == "ACCEPT",
                   "questions": r.questions, "probes": r.probes, "candidates_left": len(left)}
            if audit_home:                      # every row, ABSTAIN included (denominator of E02)
                row["gold_permits_home"] = gold_ph
                if r.state == "ACCEPT":
                    c = next(x for x in left if x.index == r.accepted_index)
                    row.update({"accepted_overperm": m11.over_permissive(c.policy, gold),
                                "accepted_permits_home": permits_home(c.policy),
                                "accepted_home_leak": home_leak(c.policy, gold)})
                else:
                    row.update({"accepted_overperm": None, "accepted_permits_home": None,
                                "accepted_home_leak": None})
            out["goldremoved"].append(row)
    sc_ok = out["outcomes"][1]["accepted_equiv"]
    ours_ok = [o["accepted_equiv"] for o in out["outcomes"][2:] if float(o["eta"]) == 0 and o["strategy"] == "pairwise"]
    log(f"{sid} {s['template_id']} {model} s{seed}: valid {len(pool)}/{k}, classes {len(cls)}, gold in pool {gold_in}"
        f" | SC {'ok' if sc_ok else 'x'} | OURS p=0,2,4 {''.join('ok ' if x else 'x ' for x in ours_ok)}")
    return out


# ------------------------------------------------------------------------------------------ aggregation
def mcnemar_one_sided(b: int, c: int) -> Optional[float]:
    """P(X >= b) for X ~ Bin(b + c, 1/2): base over-permissive & probe not (b) against the reverse (c)."""
    n = b + c
    if n == 0:
        return None
    return sum(math.comb(n, i) for i in range(b, n + 1)) / 2 ** n


def summarize(rows: list[dict]) -> list[dict]:
    keys = ("pipeline", "strategy", "p", "eta", "model", "split")
    groups: dict = {}
    for r in rows:
        # also per source of the statement (writer / card / paraphrase): paraphrases come from another model
        # family, and a model may still read machine wording more easily (addendum §7)
        src = (f"source:{r['source']}",) if r.get("source") else ()
        for split in (r["split"], "all") + (("security_critical",) if r["security_critical"] else ()) + src:
            groups.setdefault(tuple(r[k] for k in keys[:-1]) + (split,), []).append(r)
    out = []
    for k, rs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        n = len(rs)
        acc = [r for r in rs if r["state"] == "ACCEPT"]
        out.append({**dict(zip(keys, k)), "n": n, "accept_rate": len(acc) / n,
                    "abstain_rate": sum(r["state"] == "ABSTAIN" for r in rs) / n,
                    "correct_rate": sum(bool(r["accepted_equiv"]) for r in rs) / n,
                    "overperm_accepted": sum(bool(r["accepted_overperm"]) for r in rs),
                    "overperm_rate": sum(bool(r["accepted_overperm"]) for r in rs) / n,
                    "questions_mean": sum(r["questions"] + r["probes"] for r in rs) / n,
                    "regenerations_mean": sum(r["regenerations"] for r in rs) / n,
                    "gold_in_candidates_rate": sum(bool(r["gold_in_candidates"]) for r in rs) / n})
    return out


def h5(rows: list[dict], cfg: Rq5Config) -> dict:
    pr = cfg.h5["primary"]
    ran = {r["split"] for r in rows}
    test = (set(cfg.splits) & ran) or ran          # smoke runs (e.g. dev cards): use the split that ran

    def cell(p):
        return {(r["statement_id"], r["model"], r["seed"]): r for r in rows
                if r["pipeline"] == "OURS" and r["strategy"] == pr["strategy"] and float(r["eta"]) == pr["eta"]
                and int(r["p"]) == p and r["split"] in test}
    base, probe = cell(int(pr["p_base"])), cell(int(pr["p_probe"]))
    keys = sorted(set(base) & set(probe))
    nb = sum(bool(base[k]["accepted_overperm"]) for k in keys)
    npb = sum(bool(probe[k]["accepted_overperm"]) for k in keys)
    b = sum(bool(base[k]["accepted_overperm"]) and not probe[k]["accepted_overperm"] for k in keys)
    c = sum(not base[k]["accepted_overperm"] and bool(probe[k]["accepted_overperm"]) for k in keys)
    return {"primary": pr, "splits_used": sorted(test), "confirmatory": test <= set(cfg.splits),
            "pairs": len(keys), "overperm_p_base": nb, "overperm_p_probe": npb,
            "discordant_base_only": b, "discordant_probe_only": c, "mcnemar_one_sided_p": mcnemar_one_sided(b, c),
            "verdict": ("not testable (no pairs)" if not keys else
                        "not testable (no accepted over-permissive policy at p_base)" if nb == 0 else
                        "refuted" if npb >= nb else "not refuted"),
            "refuted": (None if (not keys or nb == 0) else bool(npb >= nb)),
            "rule": "refuted if accepted over-permissive policies with p = 2 are not fewer than with p = 0 "
                    "(pairwise, eta 0, test splits pooled); not testable if p = 0 accepts none"}


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    cols = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def run(cfg: Rq5Config, statements: list[dict], models, seeds, gold_mode: str, out: Path, log=print,
        audit_home: bool = False) -> dict:
    from cpsedge.authoring.m9 import few_shot
    from cpsedge.contracts import load_attributes

    schema = load_attributes("schema/attributes.yaml")
    golds = gold_policies(Path(cfg.bench), gold_mode)
    examples = few_shot()
    acc = {"candidates": [], "outcomes": [], "dialogs": [], "goldremoved": []}
    errors = {}
    t0 = time.time()
    for model in models:
        for seed in seeds:
            for s in statements:
                readings = s.get("interpretations") or []
                s["_reading"] = readings[(int(s["id"].split("-")[-1]) + seed) % len(readings)] if readings \
                    else s["template_id"]
                gold = golds.get(s["_reading"])
                if gold is None:
                    errors[s["id"]] = f"no gold for {s['_reading']}"
                    continue
                s["_security_critical"] = security_critical(gold)
                try:
                    r = run_statement(cfg, s, model, seed, gold, schema, examples, log, audit_home=audit_home)
                except Exception as e:  # noqa: BLE001
                    key = "/".join((s["id"], model, str(seed)))
                    errors[key] = f"{type(e).__name__}: {e}"
                    log(f"{key} FAILED: {errors[key]}")
                    continue
                for k2 in acc:
                    acc[k2] += r[k2]
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "candidates.csv", acc["candidates"])
    write_csv(out / "outcomes.csv", acc["outcomes"])
    write_csv(out / "goldremoved.csv", acc["goldremoved"])
    with (out / "dialogs.jsonl").open("w", encoding="utf-8") as f:
        for d in acc["dialogs"]:
            f.write(json.dumps(d, ensure_ascii=False, default=str) + "\n")
    summ = summarize(acc["outcomes"])
    write_csv(out / "summary.csv", summ)
    verdict = h5(acc["outcomes"], cfg)
    gr = acc["goldremoved"]
    goldremoved = {str(p): {"n": sum(1 for r in gr if r["p"] == p),
                            "wrong_accept_rate": (sum(r["wrong_accept"] for r in gr if r["p"] == p) /
                                                  max(1, sum(1 for r in gr if r["p"] == p)))}
                   for p in sorted({r["p"] for r in gr})}
    rep = {"H5": verdict, "goldremoved": goldremoved, "errors": errors, "gold": gold_mode,
           "statements": len(statements), "models": list(models), "seeds": list(seeds),
           "config_sha256": cfg.sha, "version": cfg.version, "seconds": round(time.time() - t0)}
    (out / "h5.json").write_text(json.dumps(rep, indent=1, default=str) + "\n", encoding="utf-8")
    return {"summary": summ, "report": rep, "paths": [out / x for x in ("candidates.csv", "outcomes.csv",
                                                                        "goldremoved.csv", "dialogs.jsonl",
                                                                        "summary.csv", "h5.json")]}


def print_summary(res: dict) -> None:
    rows = [r for r in res["summary"] if r["split"] == "all"]
    print(f"{'pipeline':<8}{'strat':<9}{'p':>2}{'eta':>6} {'model':<14}{'n':>5}{'acc':>7}{'abst':>7}"
          f"{'correct':>8}{'overP':>6}{'q':>6}{'regen':>7}")
    for r in rows:
        print(f"{r['pipeline']:<8}{str(r['strategy']):<9}{str(r['p']):>2}{str(r['eta']):>6} {r['model']:<14}"
              f"{r['n']:>5}{r['accept_rate']:>7.2f}{r['abstain_rate']:>7.2f}{r['correct_rate']:>8.2f}"
              f"{r['overperm_accepted']:>6}{r['questions_mean']:>6.1f}{r['regenerations_mean']:>7.2f}")
    print("goldremoved:", res["report"]["goldremoved"])
    print("H5:", json.dumps(res["report"]["H5"]))
    if res["report"]["errors"]:
        print("errors:", res["report"]["errors"])


def main(argv=None) -> int:
    from cpsedge.authoring.m9 import load_statements

    ap = argparse.ArgumentParser(prog="cpsedge.harness.rq5")
    ap.add_argument("--config", default="configs/rq5/confirm.yaml")
    ap.add_argument("--cards", action="store_true", help="template cards as statements (smoke test)")
    ap.add_argument("--splits", default=None, help="override, comma-separated (cards: train,dev,test)")
    ap.add_argument("--models", default=None)
    ap.add_argument("--seeds", default=None)
    ap.add_argument("--gold", default=None, help="adjudicated | draft")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-bundle", action="store_true")
    ap.add_argument("--audit-home", action="store_true",
                    help="E02: add gold_permits_home, accepted_permits_home, accepted_home_leak to the outputs")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    splits = a.splits.split(",") if a.splits else list(cfg.splits)
    models = a.models.split(",") if a.models else list(cfg.models)
    seeds = [int(x) for x in a.seeds.split(",")] if a.seeds else list(cfg.seeds)
    gold_mode = a.gold or cfg.gold
    st = []
    for sp in splits:
        st += load_statements(Path(cfg.statements), sp, a.cards)
    if a.cards:
        from cpsedge.bench.rq5_templates import all_templates
        tmap = {t.id: t for t in all_templates()}
        for i, s in enumerate(st, 1):
            t = tmap[s["template_id"]]
            s.update({"id": f"C-{i:04d}", "family": t.family, "interpretations": [x["id"] for x in t.interpretations],
                      "writer_id": "card", "lang": "en"})
    if a.limit:
        st = st[: a.limit]
    sub = a.cards or a.splits or a.models or a.seeds or a.limit or gold_mode != "adjudicated"
    out = Path(cfg.out_dir + ("_smoke" if sub else "")) / cfg.version
    if a.no_bundle or sub:
        res = run(cfg, st, models, seeds, gold_mode, out, audit_home=a.audit_home)
        print_summary(res)
        return 4 if res["report"]["errors"] else 0
    from cpsedge.harness import RunBundle

    with RunBundle(f"rq5-{cfg.stage}", cfg.version, argv=["python", "-m", "cpsedge.harness.rq5", *sys.argv[1:]],
                   purpose="") as b:
        for c in (a.config, "configs/common.yaml", "configs/PREREG_v1.0.md", "configs/FROZEN.sha256",
                  "configs/DEVIATIONS.md"):
            if Path(c).exists():
                b.add_config(c)
        for c in (Path(cfg.bench) / "statements.jsonl", Path(cfg.bench) / "gold.json",
                  Path(cfg.bench) / "splits.json"):
            if c.exists():
                b.add_input(str(c))
        res = run(cfg, st, models, seeds, gold_mode, out, audit_home=a.audit_home)
        print_summary(res)
        for pth in res["paths"]:
            b.add_result(pth, "tables")
        for k, e in res["report"]["errors"].items():
            b.skip(k, e)
        b.meta.update({"stage": f"rq5.{cfg.stage}", "config_sha256": cfg.sha})
    print(f"\nbundle -> {b.dir}")
    return 4 if res["report"]["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
