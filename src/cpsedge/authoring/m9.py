"""M9 authoring: k candidate Cedar policies for one natural-language statement (spec 05 §M9).

This service NEVER makes an access decision; it only proposes policies that M10 compiles and M11 disambiguates.

    uv run python -m cpsedge.authoring.m9 --split dev --model qwen2.5:32b --k 5 --seed 0 --pipeline OURS
    uv run python -m cpsedge.authoring.m9 --split dev --model qwen2.5:32b --pipeline ONESHOT      # k=1, T=0
    uv run python -m cpsedge.authoring.m9 --cards --split train ...    # template cards as statements (smoke test)

Output: results/rq5/runs/<pipeline>/<model>/<seed>/candidates.jsonl, one line per candidate:
  {statement_id, template_id, candidate, cedar, valid, errors, tokens_in, tokens_out, latency_ms, model,
   temperature, seed, call_seed, cached, agree_draft}
`valid` = parses, passes cedarpy.validate_policies against the Cedar schema below, and compiles in M10's supported
subset with schema/attributes.yaml. `agree_draft` (share of the template's 200 probes on which the candidate
decides like the gold) is a diagnostic only; RQ5 metrics are computed by the RQ5 harness on the adjudicated gold.

Prompt: schema table, the binding-time rule, the supported subset, few-shot examples taken ONLY from templates of
the train split (the card and its gold). (Python string templates rather than jinja2: same text, one less
dependency.) Every call is cached by (model, temperature, seed, sha256(prompt)) in cache/llm/rq5_cache.sqlite.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

SYSTEM = ("You translate an employee's statement about who may see their location records into a Cedar policy "
          "set. You output Cedar code only, with no explanation.")

CEDAR_SCHEMA = {"": {
    "entityTypes": {"Role": {}, "User": {"memberOfTypes": ["Role"]}, "Stream": {}},
    "actions": {"read": {"appliesTo": {
        "principalTypes": ["User"], "resourceTypes": ["Stream"],
        "context": {"type": "Record", "attributes": {
            "dayType": {"type": "String"}, "minute": {"type": "Long"}, "onCall": {"type": "Boolean"},
            "atHome": {"type": "Boolean"}, "accessMinute": {"type": "Long"}}}}}}}}

SCHEMA_TABLE = """\
| Cedar element | type | meaning |
|---|---|---|
| principal in Role::"supervisor" / Role::"customer" / Role::"hr" | role | who is viewing (the viewer's role) |
| action == Action::"read" | action | the only action |
| resource | location stream | the employee's location records |
| context.dayType | String: "work" or "off" | type of the day on which the RECORD was produced |
| context.minute | Long 0..1439 | local minute of the day when the RECORD was produced (08:00 = 480, 17:00 = 1020) |
| context.onCall | Boolean | the employee was on call when the RECORD was produced |
| context.atHome | Boolean | the employee was at home when the RECORD was produced (estimated by the phone) |
| context.accessMinute | Long 0..1439 | local minute of the day when the viewer LOOKS at the data (viewing time) |"""

RULES = """\
Rules:
- `context.*` attributes describe the time when the location record was produced; `principal.*` and
  `context.accessMinute` describe the time of viewing.
- Everything is denied unless a `permit` matches; a matching `forbid` always wins over every `permit`.
- Write each policy as: permit|forbid ( principal [in Role::"..."], action == Action::"read", resource ) [when { ... }];
- The scope names AT MOST ONE role: `principal in Role::"supervisor"`. Never combine roles with || or a list in
  the scope; for several roles write one policy per role.
- Inside `when { }` use only the context attributes above, with ==, <, <=, >, >=, &&, ||, ! and parentheses.
  Do not use `has`, `unless`, `if`, `like`, sets, other attributes or other entity types.
- Times are minutes after local midnight. A window that crosses midnight is written with ||
  (for example 23:30-01:15: context.minute >= 1410 || context.minute < 75).
- Output only the Cedar policies."""


@dataclass
class Candidate:
    statement_id: str
    template_id: str
    candidate: int
    cedar: str
    valid: bool
    prompt_sha: str = ""
    errors: list = field(default_factory=list)
    tokens_in: Optional[int] = None
    tokens_out: Optional[int] = None
    latency_ms: Optional[int] = None
    model: str = ""
    temperature: float = 0.0
    seed: int = 0
    call_seed: int = 0
    cached: bool = False
    agree_draft: Optional[float] = None
    agree_readings: Optional[dict] = None      # F8 only: {reading id: share of probes}


# ------------------------------------------------------------------------------------------ prompt
def few_shot(max_examples: int = 8) -> list[tuple[str, str]]:
    """(statement, gold Cedar) from TRAIN templates only; one per family first, in a fixed order."""
    from cpsedge.bench.rq5_templates import all_templates

    train = [t for t in all_templates() if t.split == "train" and t.family != "F8"]
    first = {}
    for t in train:
        first.setdefault(t.family, t)
    multi = [t for t in train if t not in first.values() and any(r.roles and len(r.roles) > 1 for r in t.rules)]
    order = list(first.values()) + multi[:1] + [t for t in train if t not in first.values() and t not in multi[:1]]
    return [(t.card_en, t.cedar().strip()) for t in order[:max_examples]]


def build_prompt(nl: str, examples: Optional[list] = None, labelled: Optional[list] = None) -> str:
    """`labelled` (REGENERATE of M11): [{"situation": {...}, "answer": "yes"|"no"}] the policy must reproduce.
    (A counterexample-guided variant that also showed the rejected Cedar was tried on dev on 2026-11-28 and did
    not help qwen2.5:32b; kept out, see the RQ5 addendum.)"""
    ex = examples if examples is not None else few_shot()
    parts = ["Schema:", SCHEMA_TABLE, "", RULES, "", "Examples:"]
    for i, (s, c) in enumerate(ex, 1):
        parts += [f"Statement {i}: {s}", "Cedar:", c, ""]
    parts += ["Now translate this statement.", f"Statement: {nl}"]
    if labelled:
        parts += ["The employee has already answered these situations; your policy MUST give exactly these "
                  "decisions (role, day type, record minute, on call, at home, viewing minute):"]
        for q in labelled:
            w = q["situation"]
            parts.append(f"- role {w['role']}, dayType \"{w['dayType']}\", minute {w['minute']}, onCall "
                         f"{str(w['onCall']).lower()}, atHome {str(w['atHome']).lower()}, accessMinute "
                         f"{w['accessMinute']}: {'ALLOW' if q['answer'] == 'yes' else 'DENY'}")
    parts.append("Cedar:")
    return "\n".join(parts)


def extract_cedar(text: str) -> str:
    """The Cedar part of a model answer: a fenced block if any, else from the first permit/forbid on."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.findall(r"```(?:cedar|Cedar)?\s*\n(.*?)```", text, flags=re.S)
    if m:
        return "\n\n".join(x.strip() for x in m).strip()
    i = min([p for p in (text.find("permit"), text.find("forbid")) if p >= 0], default=-1)
    return text[i:].strip() if i >= 0 else text.strip()


# ------------------------------------------------------------------------------------------ validation
def validate(cedar: str, schema=None) -> tuple[bool, list[str]]:
    """Parse + cedarpy schema validation + M10 supported subset. Returns (valid, error codes/messages)."""
    from cpsedge.compiler import compile_cedar
    from cpsedge.compiler.ir import CompileError

    if not cedar.strip():
        return False, ["EMPTY"]
    errs = []
    try:
        import cedarpy

        res = cedarpy.validate_policies(cedar, json.dumps(CEDAR_SCHEMA))
        ok = getattr(res, "validation_passed", None)
        if ok is False:
            errs += ["SCHEMA: " + str(e) for e in (getattr(res, "errors", None) or ["validation failed"])]
    except ImportError:
        pass
    except Exception as e:  # noqa: BLE001 - cedarpy raises plain exceptions on parse errors
        errs.append(f"PARSE_ERROR: {e}")
    try:
        compile_cedar(cedar, schema)
    except CompileError as e:
        errs.append(str(e))
    except Exception as e:  # noqa: BLE001
        errs.append(f"PARSE_ERROR: {e}")
    return (not errs), errs


def agree_with_draft(cedar: str, template_id: str, schema) -> Optional[float]:
    from cpsedge.bench.rq5_templates import all_templates, decide, probes
    from cpsedge.compiler import compile_cedar
    from cpsedge.compiler.kleene import classical

    t = next((x for x in all_templates() if x.id == template_id), None)
    if t is None:
        return None
    try:
        ir = compile_cedar(cedar, schema)
    except Exception:  # noqa: BLE001
        return None
    ps = [{k: v for k, v in w.items() if k != "probe"} for w in probes(t, 200)]
    return sum(classical(ir, w) == decide(t.rules, w) for w in ps) / len(ps)


def agree_with_readings(cedar: str, template_id: str, schema) -> Optional[dict]:
    """F8: agreement with every reading on the template's probes (which put reading-disagreements first,
    so agree_draft alone is low for a candidate that follows reading B)."""
    from cpsedge.bench.rq5_templates import all_templates, decide, probes
    from cpsedge.compiler import compile_cedar
    from cpsedge.compiler.kleene import classical

    t = next((x for x in all_templates() if x.id == template_id), None)
    if t is None or not t.interpretations:
        return None
    try:
        ir = compile_cedar(cedar, schema)
    except Exception:  # noqa: BLE001
        return None
    ps = [{k: v for k, v in w.items() if k != "probe"} for w in probes(t, 200)]
    got = [classical(ir, w) for w in ps]
    return {r["id"]: sum(g == decide(r["rules"], w) for g, w in zip(got, ps)) / len(ps)
            for r in t.interpretations}


def _agree_text(c) -> str:
    if c.agree_readings:
        best = max(c.agree_readings, key=c.agree_readings.get)
        return f"{best.rsplit('-', 1)[-1]}={c.agree_readings[best]:.2f}"
    return "None" if c.agree_draft is None else f"{c.agree_draft:.2f}"


# ------------------------------------------------------------------------------------------ propose
def propose(nl: str, k: int, model: str, temperature: float, seed: int, *, statement_id: str = "",
            template_id: str = "", schema=None, examples=None, labelled: Optional[list] = None,
            round_: int = 0) -> list[Candidate]:
    """k candidates (k calls; call seed = 1000*seed + 100*round + i, so the cache keeps them apart).
    round_ > 0 with `labelled` is a REGENERATE of M11."""
    from cpsedge.bench.llm import chat

    prompt = build_prompt(nl, examples, labelled)
    out = []
    for i in range(k):
        cs = 1000 * seed + 100 * round_ + i
        r = chat(model, prompt, system=SYSTEM, temperature=temperature, seed=cs)
        cedar = extract_cedar(r["text"])
        ok, errs = validate(cedar, schema)
        out.append(Candidate(statement_id, template_id, i, cedar, ok, _sha(prompt), errs, r.get("tokens_in"),
                             r.get("tokens_out"), r.get("latency_ms"), model, temperature, seed, cs,
                             bool(r.get("cached"))))
    return out


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def safe(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", model)


def load_statements(path: Path, split: str, cards: bool) -> list[dict]:
    from cpsedge.bench.rq5_templates import all_templates

    if cards:
        return [{"id": f"C-{t.id}", "template_id": t.id, "nl": t.card_en, "split": t.split}
                for t in all_templates() if split in ("all", t.split)]
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if split == "all" or r["split"] == split]


def main(argv=None) -> int:
    from cpsedge.contracts import load_attributes

    ap = argparse.ArgumentParser(prog="cpsedge.authoring.m9")
    ap.add_argument("--statements", default="bench/rq5/statements.jsonl")
    ap.add_argument("--cards", action="store_true", help="use the template cards as statements (no writers yet)")
    ap.add_argument("--split", default="dev", help="train | dev | template_heldout | writer_heldout | all")
    ap.add_argument("--pipeline", default="OURS", choices=["OURS", "SC", "ONESHOT"])
    ap.add_argument("--model", default="qwen2.5:32b")
    ap.add_argument("--k", type=int, default=5)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--limit", type=int, default=0, help="first N statements only")
    ap.add_argument("--out", default="results/rq5/runs")
    a = ap.parse_args(argv)
    k, temp = (1, 0.0) if a.pipeline == "ONESHOT" else (a.k, a.temperature)
    schema = load_attributes("schema/attributes.yaml")
    st = load_statements(Path(a.statements), a.split, a.cards)
    if a.limit:
        st = st[: a.limit]
    d = Path(a.out) / a.pipeline / safe(a.model) / str(a.seed)
    d.mkdir(parents=True, exist_ok=True)
    path = d / "candidates.jsonl"
    # resume: a statement is done only if it was run with the CURRENT prompt (a changed prompt reruns it)
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                done.add((r["statement_id"], r.get("prompt_sha", "")))
    t0, n_valid, n_all = time.time(), 0, 0
    examples = few_shot()
    with path.open("a", encoding="utf-8") as fh:
        for i, s in enumerate(st, 1):
            if (s["id"], _sha(build_prompt(s["nl"], examples))) in done:
                continue
            cands = propose(s["nl"], k, a.model, temp, a.seed, statement_id=s["id"], template_id=s["template_id"],
                            schema=schema, examples=examples)
            for c in cands:
                c.agree_draft = agree_with_draft(c.cedar, c.template_id, schema) if c.valid else None
                c.agree_readings = agree_with_readings(c.cedar, c.template_id, schema) if c.valid else None
                fh.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
                n_valid += c.valid
                n_all += 1
            fh.flush()
            print(f"[{i}/{len(st)}] {s['id']} {s['template_id']}: {sum(c.valid for c in cands)}/{k} valid, "
                  f"agree [{', '.join(_agree_text(c) for c in cands)}]")
    if not n_all:
        print(f"nothing to do: all {len(st)} statements already in {path} for this prompt (delete the file to rerun)")
    if n_all:
        print(f"valid {n_valid}/{n_all} = {n_valid / n_all:.1%} in {time.time() - t0:.0f} s -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
