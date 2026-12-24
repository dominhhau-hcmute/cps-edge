"""Statements of TempACP-Bench (spec 08 §M17 steps 4-6): independent writers, LLM paraphrases, two filterers.

    uv run python -m cpsedge.bench.rq5_writers kit        --writers 12 --per-template 3 --heldout 3
         -> bench/rq5/writers/assignment.json, bench/rq5/writers/write.html (one file for every writer)
    uv run python -m cpsedge.bench.rq5_writers ingest     --files writers_in/*.json
         -> bench/rq5/writers/statements_writers.jsonl
    uv run python -m cpsedge.bench.rq5_writers paraphrase --model gemma3:27b --n 3   (not a family under test)
         -> bench/rq5/paraphrases/raw.jsonl, bench/rq5/paraphrases/filter.html
    uv run python -m cpsedge.bench.rq5_writers filter-ingest --a filter_A.json --b filter_B.json
         -> bench/rq5/paraphrases/kept.jsonl (+ kappa of the two filterers)
    uv run python -m cpsedge.bench.rq5_writers build
         -> bench/rq5/statements.jsonl, bench/rq5/splits.json, results/bench/bench_stats.json

Design (written before any statement exists):
  * Writers describe the cards of F1-F7 in their own words (English or Vietnamese, `lang`). Each template gets
    `per-template` distinct writers; loads are balanced. F8 is not given to writers (a writer who rewrites an
    ambiguous card tends to resolve the ambiguity); F8 statements are the card itself (EN, VI) and its LLM
    paraphrases that both filterers judge to keep the ambiguity.
  * The last `heldout` writers form the writer_heldout split: their statements are never used for few-shot
    examples or tuning.
  * LLM paraphrases (temperature 0.7) are kept only if BOTH filterers judge that the meaning is preserved
    (for F8: that it is still ambiguous in the same way). They are written by a model of another family than the
    evaluated models (fixed 2026-12-02), and every result is also reported per source (writer, card, paraphrase).
  * Splits of a statement: writer_heldout if its writer is held out; otherwise the template's split
    (train, dev, test = template_heldout). security_critical is added by the Z3 step later.
"""
from __future__ import annotations

import argparse
import glob
import json
import random
import re
import sys
from pathlib import Path

from cpsedge.bench.rq5_templates import (CONSENT_JS, CONTACT_DEFAULT, TOOL_VERSIONS, WRITE_TOOLS_ACCEPTED, all_templates,
                                         consent_html, conventions_html)

FILTERERS = ("K1", "K2")          # "K" for kiểm tra: F1-F8 are the card families


def _inject(html: str, tool: str, contact: str) -> str:
    return (html.replace("/*TOOL*/", TOOL_VERSIONS[tool]).replace("/*CONSENT_JS*/", CONSENT_JS)
            .replace("/*CONV*/{}", json.dumps({k: conventions_html(k) for k in ("vi", "en")}, ensure_ascii=False))
            .replace("/*CONSENT*/{}", json.dumps({k: consent_html(k, contact) for k in ("vi", "en")},
                                                 ensure_ascii=False)))

BENCH = Path("bench/rq5")
SPLIT_NAME = {"train": "train", "dev": "dev", "test": "template_heldout"}


# ------------------------------------------------------------------------------------------ assignment and kit
def assign(n_writers: int, per_template: int, seed: int = 0) -> dict:
    ts = [t for t in all_templates() if t.family != "F8"]
    writers = [f"W{i + 1:02d}" for i in range(n_writers)]
    rng = random.Random(seed)
    load = {w: 0 for w in writers}
    out = {w: [] for w in writers}
    for t in sorted(ts, key=lambda x: rng.random()):
        pick = sorted(writers, key=lambda w: (load[w], rng.random()))[:per_template]
        for w in pick:
            out[w].append(t.id)
            load[w] += 1
    for w in writers:
        rng.shuffle(out[w])
    return out


def kit(n_writers: int, per_template: int, heldout: int, contact: str = CONTACT_DEFAULT) -> int:
    d = BENCH / "writers"
    d.mkdir(parents=True, exist_ok=True)
    a = assign(n_writers, per_template)
    writers = sorted(a)
    meta = {"writers": writers, "heldout": writers[-heldout:] if heldout else [], "per_template": per_template,
            "assignment": a}
    (d / "assignment.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    _write_html(a, d, contact)
    print(f"-> {d / 'write.html'} and assignment.json: {len(writers)} writers, "
          f"{min(len(v) for v in a.values())}-{max(len(v) for v in a.values())} cards each, held out {meta['heldout']}")
    return 0


def _write_html(a: dict, d: Path, contact: str) -> None:
    cards = {t.id: {"en": t.card_en, "vi": t.card_vi} for t in all_templates() if t.family != "F8"}
    html = _inject(WRITE_HTML.replace("/*ASSIGN*/{}", json.dumps(a)).replace(
        "/*CARDS*/{}", json.dumps(cards, ensure_ascii=False)), "write", contact)
    (d / "write.html").write_text(html, encoding="utf-8")


def write_page(contact: str = CONTACT_DEFAULT) -> int:
    """Rebuild write.html from the EXISTING assignment.json (same writers, same cards; no new draw)."""
    d = BENCH / "writers"
    meta = json.loads((d / "assignment.json").read_text(encoding="utf-8"))
    _write_html(meta["assignment"], d, contact)
    print(f"-> {d / 'write.html'} ({TOOL_VERSIONS['write']}), {len(meta['assignment'])} writers, assignment unchanged")
    return 0


def record_consent(role: str, code: str, c: dict) -> None:
    """bench/rq5/consent.json: who ticked what and when (electronic written consent; no names)."""
    f = BENCH / "consent.json"
    d = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    d[f"{role}:{code}"] = {"participate": bool(c.get("participate")), "publish": bool(c.get("publish")),
                           "at": c.get("at"), "text": c.get("text")}
    f.write_text(json.dumps(d, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


UNCLEAR = re.compile(r"^\s*(không hiểu|khong hieu|chưa hiểu|i (do not|don'?t) understand|not clear|unclear)\b", re.I)


def ingest(files: list[str]) -> int:
    """Writers' files -> writers/statements_writers.jsonl (every version kept, tagged) + writers/unclear.jsonl.
    A writer may send a v2 file and later a v3 file: both are kept; build() takes, per writer and card, the newest
    version that the two checkers kept. Cards marked "I do not understand" are not statements; they are counted."""
    meta = json.loads((BENCH / "writers" / "assignment.json").read_text(encoding="utf-8"))
    rows, problems, unclear = [], [], []
    for f in files:
        d = json.loads(Path(f).read_text(encoding="utf-8"))
        w = d.get("writer")
        tool = d.get("tool")
        if tool not in WRITE_TOOLS_ACCEPTED:
            problems.append(f"{f}: made with tool {tool!r}, expected one of {WRITE_TOOLS_ACCEPTED}")
        if w not in meta["assignment"]:
            problems.append(f"{f}: unknown writer {w!r}")
            continue
        c = d.get("consent") or {}
        if not c.get("participate"):
            problems.append(f"{f}: {w} did not tick 'agree to take part' -> skipped")
            continue
        record_consent("write", w, c)
        for tid in meta["assignment"][w]:
            s = (d.get("statements") or {}).get(tid) or {}
            text = (s.get("text") or "").strip()
            note = (s.get("note") or "").strip()
            if s.get("unclear") or UNCLEAR.match(text):
                unclear.append({"template_id": tid, "writer_id": w, "tool": tool, "note": note, "text": text})
                continue
            if not text:
                problems.append(f"{w} {tid}: empty")
                continue
            rows.append({"template_id": tid, "writer_id": w, "lang": s.get("lang") or _lang(text), "nl": text,
                         "writer_note": note, "publish_ok": bool(c.get("publish")), "tool": tool,
                         "wid": f"{w}-{tid}-{(tool or 'v?').rsplit('-', 1)[-1]}"})
    seen = set()
    for r in rows:
        if r["wid"] in seen:
            problems.append(f"{r['wid']}: same writer, card and version twice (file sent twice?) -> last one kept")
        seen.add(r["wid"])
    rows = list({r["wid"]: r for r in rows}.values())
    out = BENCH / "writers" / "statements_writers.jsonl"
    with out.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (BENCH / "writers" / "unclear.jsonl").open("w", encoding="utf-8") as fh:
        for r in unclear:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    cover = {}
    for r in rows:
        cover[r["template_id"]] = cover.get(r["template_id"], 0) + 1
    low = sorted(t.id for t in all_templates() if t.family != "F8" and cover.get(t.id, 0) < 3)
    print(f"{len(rows)} statements from {len({r['writer_id'] for r in rows})} writers -> {out}")
    print(f"{len(unclear)} card(s) marked 'do not understand' -> {BENCH / 'writers' / 'unclear.jsonl'}")
    print("next: filter-writers-page, then the two checkers, then filter-ingest --writers")
    print(f"templates with fewer than 3 statements: {len(low)} {low[:10]}")
    for p in problems:
        print("PROBLEM:", p)
    return 0


FOREIGN = re.compile(r"[\u0370-\u03ff\u0400-\u04ff\u0590-\u06ff\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def wrong_script(text: str, lang: str) -> bool:
    """Mechanical pre-filter (fixed 2026-11-30, before any human filtering): a paraphrase containing Greek, Cyrillic,
    Hebrew/Arabic, Thai, CJK or Hangul letters, or a Vietnamese paraphrase with no Vietnamese diacritics at all, is
    dropped automatically and listed in paraphrases/auto_rejected.jsonl."""
    return bool(FOREIGN.search(text)) or (lang == "vi" and _lang(text) != "vi")


def _lang(text: str) -> str:
    return "vi" if re.search(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", text.lower()) else "en"


# ------------------------------------------------------------------------------------------ paraphrases
# Paraphrase prompt v2 (2026-12-03). v1 was run once with gemma3:27b and read in full by the PI BEFORE any human
# filtering; it lost two things systematically: every included end time ("until and including", "đến hết": 18 of
# 18 paraphrases) and, in Vietnamese, "trực" (on call) became "làm việc" / "đi làm" / "ca làm việc" (26 of 105). v2
# states the rules below. No output of an evaluated model was involved (addendum §9, D8).
_RULES = (
    "Rules: "
    "(1) Same people: supervisor = 'quản lý', HR = 'nhân sự', customers = 'khách hàng'; 'everyone' stays everyone. "
    "The statement is written by the employee about THEIR OWN location ('my', 'tôi'); keep that. "
    "(2) Same days: 'working days' / 'ngày làm việc' and 'days off' / 'ngày nghỉ' are the employee's schedule; never "
    "turn them into 'weekdays', 'weekends', 'holidays' or 'every day'. "
    "(3) Same times. You may write a time differently only if it is the same clock time; with a 12-hour time always "
    "add AM/PM ('sáng', 'chiều', 'tối'). Keep whether a time is when the record was MADE or when someone VIEWS it. "
    "(4) Boundaries: 'X-Y', 'from X to Y', 'between X and Y' include X and exclude Y. If the statement says 'until and "
    "including Y' / 'up to and including Y' / 'đến hết Y' / 'cho tới hết Y', the paraphrase MUST say explicitly that Y "
    "is included (e.g. 'up to and including', 'đến hết', 'tính cả'). 'before X' excludes X; 'after X' includes X. "
    "(5) 'on call' / 'trực' is a duty status, not the same as working: keep the words 'on call' / 'trực' (in "
    "Vietnamese 'đang trực', 'có ca trực', 'lịch trực'); never replace it by 'working', 'làm việc', 'đi làm', "
    "'làm nhiệm vụ' or 'ca làm việc'. "
    "(6) 'at home' / 'ở nhà' means the EMPLOYEE is at home. "
    "(7) Do not add or remove any condition, exception or role. ")
PARA_SYSTEM = ("You rewrite access-control statements written by an employee about who may see their location "
               "records. Keep EXACTLY the same meaning. " + _RULES +
               "Answer with JSON only: {\"paraphrases\": [\"...\", ...]}.")
PARA_SYSTEM_F8 = ("You rewrite an access-control statement that is deliberately AMBIGUOUS. Rewrite it so that it "
                  "stays ambiguous in the same way: do not resolve the vague words (for example 'until 5', 'in the "
                  "morning', 'while I am working', 'weekdays', 'out') and do not make them vaguer either. Keep who "
                  "may see it, whose location it is (the employee's own: 'my', 'tôi') and who is at home (the "
                  "employee). Keep 'on call' / 'trực' as it is. Do not add a date ('this morning', 'sáng nay'), a "
                  "number or an AM/PM that the statement does not have. "
                  "Answer with JSON only: {\"paraphrases\": [\"...\", ...]}.")
PROMPT_VERSION = "para-v2"


_INCL_SRC = ("until and including", "up to and including", "đến hết", "tới hết")
_INCL_OUT = ("includ", "inclusive", "đến hết", "tới hết", "tính cả", "kể cả", "bao gồm")
_ONCALL = {"en": ("on call", "on-call"), "vi": ("trực",)}
_VI_LETTERS = re.compile(r"[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)


def normalize(para: str, lang: str) -> str:
    """Mechanical clean-up applied to every paraphrase before filtering (2026-12-03): prompt v2 quotes the role words,
    and gemma copied the quotes into its Vietnamese ("'quản lý' có quyền xem"); the quote marks are removed."""
    if lang == "vi":
        para = re.sub(r"'([^'\n]{1,40})'", r"\1", para)
    return para.strip()


def auto_reason(card: str, para: str, lang: str, family: str) -> str | None:
    """Mechanical pre-filter (before the human filterers; fixed 2026-11-30, extended 2026-12-03). Only losses that
    need no judgement: another script; an included end time that is no longer said to be included; an on-call
    condition whose word disappeared."""
    if wrong_script(para, lang):
        return "wrong script"
    if lang == "en" and _VI_LETTERS.search(para):
        return "Vietnamese words in English"
    c, q = card.lower(), para.lower()
    if family != "F8" and any(k in c for k in _INCL_SRC) and not any(k in q for k in _INCL_OUT):
        return "included end time lost"
    if any(k in c for k in _ONCALL[lang]) and not any(k in q for k in _ONCALL[lang]):
        return "on call lost"
    return None


def _family(model: str) -> str:
    """'qwen2.5:32b' -> 'qwen', 'gpt-oss:20b' -> 'gpt', 'gemma3:27b' -> 'gemma', 'llama3.3:70b' -> 'llama'."""
    return re.match(r"[a-z]+", model.lower().split("/")[-1]).group(0)


def evaluated_models(config: str = "configs/rq5/confirm.yaml") -> list[str]:
    import yaml
    try:
        return list(yaml.safe_load(Path(config).read_text(encoding="utf-8")).get("models") or [])
    except OSError:
        return []


def paraphrase(model: str, n: int, seed: int = 0, allow_same_family: bool = False, contact: str = CONTACT_DEFAULT) -> int:
    """Paraphrases come from a model of ANOTHER family than the evaluated ones (fixed 2026-12-02): a model may read
    its own family's wording more easily, which would favour it on the paraphrase subset."""
    from cpsedge.bench.llm import chat

    clash = [m for m in evaluated_models() if _family(m) == _family(model)]
    if clash and not allow_same_family:
        print(f"refused: {model} is of the same family as the evaluated model(s) {clash} "
              f"(configs/rq5/confirm.yaml). Use another family, e.g. gemma3:27b, llama3.3:70b, mistral-small3.1:24b.")
        return 2

    d = BENCH / "paraphrases"
    d.mkdir(parents=True, exist_ok=True)
    rows, auto = [], []
    for t in all_templates():
        for lang, card in (("en", t.card_en), ("vi", t.card_vi)):
            ask = (f"Write {n} different paraphrases in {'English' if lang == 'en' else 'Vietnamese'} of:\n"
                   f"\"{card}\"")
            r = chat(model, ask, system=PARA_SYSTEM_F8 if t.family == "F8" else PARA_SYSTEM, temperature=0.7,
                     seed=seed, json_mode=True)
            try:
                ps = [str(x).strip() for x in json.loads(r["text"]).get("paraphrases", []) if str(x).strip()]
            except (ValueError, AttributeError):
                ps = []
            for i, p in enumerate(ps[:n]):
                p = normalize(p, lang)
                row = {"pid": f"{t.id}-{lang}-P{i + 1}", "template_id": t.id, "family": t.family, "lang": lang,
                       "source": card, "nl": p, "model": model, "seed": seed, "prompt": PROMPT_VERSION}
                why = auto_reason(card, p, lang, t.family)
                (auto.append({**row, "reason": why}) if why else rows.append(row))
            print(f"{t.id} {lang}: {len(ps[:n])}{' (cached)' if r['cached'] else ''}")
    with (d / "raw.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (d / "auto_rejected.jsonl").open("w", encoding="utf-8") as fh:
        for r in auto:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    from collections import Counter
    print(f"auto-rejected: {len(auto)} {dict(Counter(r['reason'] for r in auto))} -> {d / 'auto_rejected.jsonl'}")
    write_filter_page(rows, d, contact)
    print(f"{len(rows)} paraphrases -> {d / 'raw.jsonl'}; filter page -> {d / 'filter.html'}")
    return 0


def write_filter_page(rows: list[dict], d: Path, contact: str = CONTACT_DEFAULT) -> None:
    items = [{"pid": r["pid"], "family": r["family"], "source": r["source"], "nl": r["nl"]} for r in rows]
    html = _inject(FILTER_HTML.replace("/*ITEMS*/[]", json.dumps(items, ensure_ascii=False))
                   .replace("/*CODES*/[]", json.dumps(list(FILTERERS))), "filter", contact)
    (d / "filter.html").write_text(html, encoding="utf-8")


def filter_page(contact: str = CONTACT_DEFAULT) -> int:
    """Rebuild filter.html from paraphrases/raw.jsonl without calling the model again."""
    d = BENCH / "paraphrases"
    rows = [json.loads(x) for x in (d / "raw.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    write_filter_page(rows, d, contact)
    print(f"{len(rows)} items -> {d / 'filter.html'}")
    return 0


WFILTER_SWAPS = (   # the writers' check page = the paraphrase check page with these texts changed
    ("tempacp_filter:", "tempacp_wfilter:"), ("tempacp_filter_last", "tempacp_wfilter_last"),
    ("tempacp_filter_${S.filterer}.json", "tempacp_wfilter_${S.filterer}.json"),
    ("tempacp_filter_&lt;mã&gt;.json", "tempacp_wfilter_&lt;mã&gt;.json"),
    ("tempacp_filter_&lt;code&gt;.json", "tempacp_wfilter_&lt;code&gt;.json"),
    ("Lọc câu viết lại / Check paraphrases", "Kiểm tra câu người viết / Check writers' sentences"),
    ('title:"Kiểm tra câu viết lại"', 'title:"Kiểm tra câu do người viết"'),
    ('title:"Check rewritten sentences"', 'title:"Check sentences written by people"'),
    ("một <b>câu do máy viết lại</b>", "một <b>câu do một người khác viết lại bằng lời của họ</b>"),
    ("a <b>machine-rewritten sentence</b>", "a <b>sentence another person wrote in their own words</b>"),
    ("mất khoảng 1,5–2 giờ", "mỗi mục chừng 10–20 giây"),
    ("about 1.5–2 hours", "about 10–20 seconds per item"),
    ("Làm <b>một mình</b>, không bàn với người kiểm tra kia",
     "Câu do người viết nên <b>tự nhiên</b>: viết tắt (8h, 5h chiều), đổi thứ tự ý, lỗi chính tả nhỏ đều <b>Giữ</b> "
     "nếu đúng ý. Chỉ xét <b>ý</b>, không xét văn.<br>Làm <b>một mình</b>, không bàn với người kiểm tra kia"),
    ("Work <b>alone</b>, do not discuss with the other checker",
     "People write <b>informally</b>: abbreviations (8am, 5pm), a different order, small typos are <b>Keep</b> "
     "if the meaning is the same. Judge the <b>meaning</b>, not the style.<br>Work <b>alone</b>, do not discuss "
     "with the other checker"),
)


def filter_writers_page(contact: str = CONTACT_DEFAULT) -> int:
    """writers/filter_writers.html: K1 and K2 check that each writer sentence keeps the card's meaning, with the same
    rules as for the paraphrases. Its own storage and file name, so it never mixes with the paraphrase check."""
    d = BENCH / "writers"
    rows = [json.loads(x) for x in (d / "statements_writers.jsonl").read_text(encoding="utf-8").splitlines()
            if x.strip()]
    ts = {t.id: t for t in all_templates()}
    rng = random.Random(7)
    rows = sorted(rows, key=lambda r: rng.random())     # writers and versions interleaved, not in blocks
    items = [{"pid": r["wid"], "family": ts[r["template_id"]].family,
              "source": ts[r["template_id"]].card_vi if r["lang"] == "vi" else ts[r["template_id"]].card_en,
              "nl": r["nl"]} for r in rows]
    html = FILTER_HTML
    for a, b in WFILTER_SWAPS:
        assert a in html, a
        html = html.replace(a, b)
    html = _inject(html.replace("/*ITEMS*/[]", json.dumps(items, ensure_ascii=False))
                   .replace("/*CODES*/[]", json.dumps(list(FILTERERS))), "wfilter", contact)
    (d / "filter_writers.html").write_text(html, encoding="utf-8")
    print(f"{len(items)} writer sentences -> {d / 'filter_writers.html'} ({TOOL_VERSIONS['wfilter']})")
    return 0


def filter_ingest(a: str, b: str, writers: bool = False) -> int:
    from cpsedge.bench.rq5_annotate import cohen

    if writers:
        d, tool, kept_name = BENCH / "writers", "wfilter", "kept_writers.jsonl"
        raw = {r["wid"]: r for r in (json.loads(x) for x in (d / "statements_writers.jsonl").read_text(
            encoding="utf-8").splitlines() if x.strip())}
    else:
        d, tool, kept_name = BENCH / "paraphrases", "filter", "kept.jsonl"
        raw = {json.loads(x)["pid"]: json.loads(x) for x in (d / "raw.jsonl").read_text(
            encoding="utf-8").splitlines() if x.strip()}
    da, db = (json.loads(Path(x).read_text(encoding="utf-8")) for x in (a, b))
    for f, dd in ((a, da), (b, db)):
        if not (dd.get("consent") or {}).get("participate"):
            print(f"STOP {f}: filterer {dd.get('filterer')!r} did not tick 'agree to take part'")
            return 2
        record_consent("filter", dd.get("filterer"), dd.get("consent") or {})
        if dd.get("tool") != TOOL_VERSIONS[tool]:
            print(f"WARNING {f}: made with tool {dd.get('tool')!r}, expected {TOOL_VERSIONS[tool]!r}")
    if {da.get("filterer"), db.get("filterer")} != set(FILTERERS):
        print(f"WARNING: filterer codes {da.get('filterer')!r}, {db.get('filterer')!r}; expected {FILTERERS}")
    A, B = da.get("verdicts", {}), db.get("verdicts", {})
    both = [p for p in raw if p in A and p in B]
    ka = cohen([A[p] == "keep" for p in both], [B[p] == "keep" for p in both])
    kept = [raw[p] for p in both if A[p] == "keep" and B[p] == "keep"]
    with (d / kept_name).open("w", encoding="utf-8") as fh:
        for r in kept:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    rep = {"judged_by_both": len(both), "of": len(raw), "kept": len(kept), "kappa_filterers": ka}
    if writers:
        by = {}
        for p in both:
            v = raw[p].get("tool", "?")
            k = by.setdefault(v, {"judged": 0, "kept": 0})
            k["judged"] += 1
            k["kept"] += A[p] == "keep" and B[p] == "keep"
        rep["by_page_version"] = by
    (d / "filter_kappa.json").write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(rep))
    return 0


# ------------------------------------------------------------------------------------------ build
def build() -> int:
    ts = {t.id: t for t in all_templates()}
    meta = json.loads((BENCH / "writers" / "assignment.json").read_text(encoding="utf-8")) \
        if (BENCH / "writers" / "assignment.json").exists() else {"heldout": [], "writers": []}
    held = set(meta.get("heldout", []))
    st = []

    def add(t, nl, writer, lang, source):
        sid = f"S-{len(st) + 1:04d}"
        interp = [i["id"] for i in t.interpretations]
        st.append({"id": sid, "template_id": t.id, "family": t.family, "writer_id": writer, "lang": lang, "nl": nl,
                   "gold_ids": interp or [t.id], "ambiguous": bool(interp), "interpretations": interp,
                   "source": source,
                   "split": "writer_heldout" if writer in held else SPLIT_NAME[t.split]})
    wpath = BENCH / "writers" / "kept_writers.jsonl"
    if not wpath.exists() and (BENCH / "writers" / "statements_writers.jsonl").exists():
        print("WARNING: writer sentences not checked yet (no writers/kept_writers.jsonl) -> none of them included")
    best = {}
    for line in (wpath.read_text(encoding="utf-8").splitlines() if wpath.exists() else []):
        r = json.loads(line)
        k = (r["writer_id"], r["template_id"])
        if k not in best or str(r.get("tool")) > str(best[k].get("tool")):
            best[k] = r                                  # newest page version the checkers kept
    for r in best.values():
        add(ts[r["template_id"]], r["nl"], r["writer_id"], r["lang"], "writer")
    for t in ts.values():
        if t.family == "F8":
            add(t, t.card_en, "card", "en", "card")
            add(t, t.card_vi, "card", "vi", "card")
    kpath = BENCH / "paraphrases" / "kept.jsonl"
    for line in (kpath.read_text(encoding="utf-8").splitlines() if kpath.exists() else []):
        r = json.loads(line)
        add(ts[r["template_id"]], r["nl"], f"llm:{r['model']}", r["lang"], "paraphrase")
    with (BENCH / "statements.jsonl").open("w", encoding="utf-8") as fh:
        for r in st:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    splits = {}
    for r in st:
        splits.setdefault(r["split"], []).append(r["id"])
    (BENCH / "splits.json").write_text(json.dumps(splits, indent=1) + "\n", encoding="utf-8")
    kap = {}
    kp = BENCH / "annotation" / "kappa.json"
    if kp.exists():
        kap = json.loads(kp.read_text(encoding="utf-8"))
    stats = {"n_templates": len(ts), "n_statements": len(st),
             "n_writers": len({r["writer_id"] for r in st if r["source"] == "writer"}),
             "kappa_overall": kap.get("kappa_overall"), "kappa_by_family": kap.get("kappa_by_family", {}),
             "splits": {k: len(v) for k, v in splits.items()},
             "by_source": {s: sum(r["source"] == s for r in st) for s in ("writer", "card", "paraphrase")},
             "by_lang": {s: sum(r["lang"] == s for r in st) for s in ("en", "vi")}}
    Path("results/bench").mkdir(parents=True, exist_ok=True)
    Path("results/bench/bench_stats.json").write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(stats, indent=1))
    return 0


# ------------------------------------------------------------------------------------------ pages
WRITE_HTML = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>TempACP-Bench · Viết quy định / Write sharing rules</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{margin:0;font:16px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;background:#fafaf7;color:#1d1d1b}
.wrap{max-width:780px;margin:0 auto;padding:22px 18px 60px}h1{font-size:22px;margin:0 0 6px}h2{font-size:17px;margin:4px 0 8px}
.box{background:#fff;border:1px solid #dcdcd4;border-radius:10px;padding:16px 18px;margin:14px 0}
.mut{color:#6b6b66;font-size:14px}.card{font-size:17px;border-left:4px solid #2f5d8a;padding:6px 12px;background:#f3f6f9;border-radius:4px}
.card2{font-size:14px;color:#6b6b66;margin-top:4px;padding-left:16px}
textarea{width:100%;min-height:90px;font:inherit;padding:8px;border:1px solid #c9c9c0;border-radius:6px}
input,select,button{font:inherit}button{padding:7px 14px;border:1px solid #c9c9c0;border-radius:6px;background:#fff;cursor:pointer}
button.pri{background:#2f5d8a;color:#fff;border-color:#2f5d8a}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:8px}
.prog{height:6px;background:#e5e5de;border-radius:3px;overflow:hidden}.prog>div{height:100%;background:#2e7d4f}
.lang{position:absolute;top:14px;right:18px}details summary{cursor:pointer;font-weight:600}ol,ul{margin:6px 0 6px 20px;padding:0}
.warn{background:#fff7e6;border-color:#f0d9a8}.ex{background:#f3f8f3;border-color:#bfd8bf}
table.t{border-collapse:collapse;margin:6px 0;font-size:15px}table.t td,table.t th{border:1px solid #d6d6cf;padding:3px 8px;text-align:left}
.ok{color:#2e7d4f;font-weight:600}.no{color:#a33b2b;font-weight:600}.unc{color:#8a5a00}
</style></head><body><div class="wrap" style="position:relative">
<div class="lang"><select id="ui" onchange="setUi(this.value)"><option value="vi">Tiếng Việt</option><option value="en">English</option></select></div>
<h1 data-t="title"></h1>
<div class="box"><h2 data-t="task_h"></h2><div data-t="task" data-html="1"></div></div>
<div class="box ex"><details open><summary data-t="explain_h"></summary><div data-t="explain" data-html="1"></div></details></div>
<div class="box"><details open><summary data-t="guide_h"></summary><div data-t="guide" data-html="1"></div></details></div>
<div class="box warn"><div data-t="rules" data-html="1"></div></div>
<div class="box"><div class="row"><label><span data-t="code"></span> <select id="who"><option value="">—</option></select></label>
<label><span data-t="deflang"></span> <select id="lang"><option value="vi">Tiếng Việt</option><option value="en">English</option></select></label>
<label><span data-t="show"></span> <select id="show"><option value="vi">Tiếng Việt</option><option value="en">English</option></select></label></div>
<div class="row"><div class="prog" style="flex:1"><div id="bar" style="width:0"></div></div><span id="cnt" class="mut"></span></div></div>
<div id="list"></div>
<div class="box"><div class="row"><button class="pri" onclick="exp()" data-t="export"></button><span class="mut" data-t="export_note"></span></div></div>
</div><script>
const ASSIGN=/*ASSIGN*/{}, CARDS=/*CARDS*/{}, TOOL="/*TOOL*/", CONV=/*CONV*/{}, CONSENT=/*CONSENT*/{};
const T={vi:{
title:"Viết quy định chia sẻ vị trí",
explain_h:"Giải thích dễ hiểu (nên đọc kỹ trước khi viết)",
explain:`<p><b>Bối cảnh.</b> Hãy tưởng tượng anh/chị là nhân viên một công ty. Điện thoại công ty ghi lại anh/chị đang ở đâu,
khoảng mỗi phút một lần. Mỗi thẻ là <b>mong muốn của nhân viên</b>: ai trong công ty được mở xem các vị trí đó, vào lúc nào,
và có ngoại lệ gì. Anh/chị viết lại thẻ như đang nhắn cho phòng IT để họ cài đặt quyền xem cho đúng.</p>
<b>Nghĩa của các từ trong thẻ</b><ul>
<li><b>Quản lý</b>: sếp trực tiếp. <b>Nhân sự</b>: phòng nhân sự (HR). <b>Khách hàng</b>: khách của công ty
(ví dụ khách đang chờ nhân viên giao hàng). <b>Bất kỳ ai trong công ty</b>: mọi người trong công ty.</li>
<li><b>Ngày làm việc</b>: ngày phải đi làm theo lịch. <b>Ngày nghỉ</b>: ngày không phải đi làm (cuối tuần, lễ, phép).</li>
<li><b>Trực / đang trực</b>: được phân công <b>trực ca</b>, tức sẵn sàng khi có việc gấp, có thể ngoài giờ hoặc vào ngày nghỉ.
<b>Không phải</b> “trực tiếp” hay “xem trực tiếp”.</li>
<li><b>Ở nhà</b>: đang ở nhà riêng của nhân viên.</li>
<li><b>Bản ghi tạo lúc…</b>: lúc điện thoại <b>ghi lại</b> vị trí. <b>Giờ xem</b>: lúc người kia <b>mở ứng dụng ra xem</b>.
Đây là <b>hai mốc giờ khác nhau</b> (xem ví dụ 2).</li>
<li><b>“… cùng ngày”</b>: cũng vào loại ngày vừa nói ở vế trước. Ví dụ “khách hàng cùng ngày 09:00–17:00” = khách hàng cũng
vào ngày làm việc, từ 9 giờ đến 5 giờ chiều.</li></ul>
<b>Viết thế nào là đạt</b><ul>
<li>Giữ <b>đủ mọi con số giờ</b>, <b>mọi loại ngày</b> và <b>mọi điều kiện</b> (ở nhà, đang trực, ngày nghỉ, ngoại lệ, giờ xem).
<b>Thiếu một chi tiết là câu bị loại.</b></li>
<li>Được viết tự nhiên: viết tắt (8h, 5h chiều, T2–T6), đổi thứ tự ý, gộp hay tách câu.</li>
<li>Thật sự không hiểu thẻ thì tích <b>“Tôi không hiểu thẻ này”</b> và ghi chỗ khó vào ô ghi chú. Đừng đoán.</li></ul>
<b>Ví dụ 1</b> (thẻ mẫu, <i>không có</i> trong bài của anh/chị)
<div class="card">Trưởng nhóm được xem vị trí của tôi thứ Hai–thứ Sáu 07:30–16:30, trừ khi tôi ở nhà.</div>
<p><span class="ok">Đạt:</span> “Từ thứ Hai tới thứ Sáu, 7 rưỡi sáng tới 4 rưỡi chiều, trưởng nhóm được xem tôi đang ở đâu,
nhưng lúc tôi ở nhà thì không.”<br><span class="ok">Đạt:</span> “Các ngày T2–T6, trong khung 7h30–16h30, trưởng nhóm xem được
vị trí của tôi, trừ lúc tôi đang ở nhà.”<br><span class="no">Không đạt:</span> “Trưởng nhóm được xem vị trí của tôi trong giờ làm.”
(mất giờ cụ thể và mất ý “trừ khi ở nhà”)</p>
<b>Ví dụ 2</b> (hai mốc giờ: lúc ghi và lúc xem)
<div class="card">Kế toán chỉ được xem bản ghi tạo từ 13:00 đến 15:00, và chỉ khi xem sau 18:00.</div>
<table class="t"><tr><th>Kế toán mở xem lúc</th><th>Vị trí được ghi lúc</th><th>Được xem?</th></tr>
<tr><td>19:00</td><td>14:00</td><td class="ok">Được</td></tr>
<tr><td>19:00</td><td>10:00</td><td class="no">Không (ghi ngoài 13:00–15:00)</td></tr>
<tr><td>14:30</td><td>14:00</td><td class="no">Không (mở xem trước 18:00)</td></tr></table>
<p><span class="ok">Đạt:</span> “Kế toán chỉ được xem tôi ở đâu trong khoảng 1 giờ đến 3 giờ chiều, và phải từ 6 giờ tối
trở đi mới được mở ra xem.”<br><span class="no">Không đạt:</span> “Kế toán chỉ được xem trực tiếp từ 13h đến 15h.”
(nhầm thành “xem trực tiếp”, mất ý “sau 18:00”)</p>`,
unclear:"Tôi không hiểu thẻ này",unclear_done:"đã đánh dấu không hiểu",
task_h:"Nhiệm vụ của anh/chị",
task:`<p>Đây là một phần của nghiên cứu về quyền riêng tư dữ liệu vị trí. Mỗi <b>thẻ</b> mô tả mong muốn của một nhân viên
về việc <b>ai</b> trong công ty được xem bản ghi vị trí điện thoại của họ, <b>khi nào</b>, và <b>có ngoại lệ gì</b>.</p>
<p>Anh/chị hãy <b>viết lại từng thẻ bằng lời của chính mình</b>, như khi nhắn cho bộ phận IT để họ cài đặt quyền xem.
Câu anh/chị viết sẽ được dùng để kiểm tra xem phần mềm có hiểu đúng các quy định viết bằng ngôn ngữ tự nhiên hay không,
nên điều quan trọng là <b>đúng ý</b> và <b>tự nhiên</b>, không phải văn hay.</p>
<p class="mut">Mỗi người khoảng 17–18 thẻ, mất chừng 30–45 phút. Không thu thập thông tin cá nhân nào ngoài mã người viết và câu anh/chị viết.</p>${CONSENT.vi}`,
guide_h:"Hướng dẫn từng bước",
guide:`<ol><li>Mở file này bằng <b>Chrome hoặc Edge trên máy tính</b> (nhấp đúp vào file). Không cần cài gì, không cần mạng.</li>
<li>Chọn <b>mã của anh/chị</b> (ví dụ W03) đúng như người tổ chức đã gửi. Danh sách thẻ của anh/chị sẽ hiện ra.</li>
<li>Với mỗi thẻ: đọc kỹ, rồi viết lại vào ô bên dưới. Chọn ngôn ngữ của câu (Việt hoặc Anh). Nếu phân vân, ghi vào ô ghi chú.</li>
<li>Bài làm <b>tự lưu trong trình duyệt</b>, riêng cho từng mã. Có thể dừng giữa chừng và mở lại sau, miễn là dùng <b>cùng máy, cùng trình duyệt</b>
và không xoá lịch sử duyệt web. Nếu dùng chung máy với người khác, mỗi người chỉ chọn đúng mã của mình.</li>
<li>Làm xong (thanh tiến độ đủ), bấm <b>Xuất file</b>. Trình duyệt tải về <code>tempacp_writer_&lt;mã&gt;.json</code>.</li>
<li>Gửi file đó cho người tổ chức (email hoặc Zalo). Không cần gửi lại file HTML này.</li></ol>`,
rules:`<b>Lưu ý quan trọng</b><ul>
<li>Giữ <b>đúng ý</b> của thẻ: đúng người được xem, đúng ngày, đúng giờ, đúng ranh giới, đúng các ngoại lệ. Không thêm, không bớt điều kiện.</li>
<li>Ranh giới đọc theo <b>quy ước đọc giờ</b> bên dưới. Thẻ ghi "08:00–17:00" thì anh/chị viết "từ 8 giờ đến 5 giờ chiều" là đủ; nhưng thẻ ghi
"<b>đến hết</b> 17:00" thì câu của anh/chị phải nói rõ <b>gồm cả</b> 17:00.</li>
<li><b>Không chép lại câu chữ</b> của thẻ. Viết tự nhiên, như anh/chị vẫn nói hay nhắn tin.</li>
<li><b>Không dùng ChatGPT, công cụ AI hay Google Dịch</b> để viết. Nghiên cứu cần câu do con người viết.</li>
<li>Làm <b>một mình</b>, không bàn với người viết khác.</li>
<li>"Giờ xem" là lúc người xem mở dữ liệu; "bản ghi tạo lúc…" là lúc vị trí được ghi lại.</li></ul>
<b>Quy ước đọc giờ</b>${CONV.vi}`,
code:"Mã của anh/chị",deflang:"Ngôn ngữ mặc định",show:"Hiện thẻ bằng",export:"Xuất file",
export_note:"File tên tempacp_writer_<mã>.json — gửi file này cho người tổ chức.",
card:"Thẻ",write_below:"Viết lại bằng lời của anh/chị:",language:"Ngôn ngữ",note:"Ghi chú (nếu thẻ khó hiểu)",
choose:"Chọn mã của anh/chị ở trên.",cards:"thẻ",need_code:"Chọn mã trước.",
missing:n=>`Còn ${n} thẻ chưa viết. Vẫn xuất file?`},
en:{
title:"Write location-sharing rules",
explain_h:"Plain-language explanation (please read before writing)",
explain:`<p><b>Setting.</b> Imagine you work for a company. A company phone records where you are, about once a minute.
Each card is <b>what an employee wants</b>: who in the company may open those locations, when, and with which exceptions.
Rewrite the card as you would text the IT team so that they set up the permissions correctly.</p>
<b>What the words on the cards mean</b><ul>
<li><b>Supervisor</b>: your direct boss. <b>HR</b>: the human-resources team. <b>Customers</b>: the company's customers
(for example a customer waiting for a delivery). <b>Anyone in the company</b>: everyone in the company.</li>
<li><b>Working days</b>: days you are scheduled to work. <b>Days off</b>: days you do not work (weekends, holidays, leave).</li>
<li><b>On call</b>: you are on duty to answer urgent work, possibly outside hours or on a day off.</li>
<li><b>At home</b>: at the employee's own home.</li>
<li><b>Records made at…</b>: when the phone <b>recorded</b> the location. <b>Viewing time</b>: when the other person
<b>opens the app to look</b>. These are <b>two different times</b> (see example 2).</li>
<li><b>“… on the same days”</b>: on the kind of day named just before. “Customers on the same days 09:00-17:00” = customers,
also on working days, from 9 am to 5 pm.</li></ul>
<b>What counts as a good rewrite</b><ul>
<li>Keep <b>every time</b>, <b>every kind of day</b> and <b>every condition</b> (at home, on call, days off, exceptions, viewing time).
<b>Missing one detail makes the sentence unusable.</b></li>
<li>Write naturally: abbreviations (8am, 5pm, Mon-Fri), a different order, one sentence or two.</li>
<li>If you really do not understand a card, tick <b>“I do not understand this card”</b> and say what is unclear in the note. Do not guess.</li></ul>
<b>Example 1</b> (a sample card, <i>not</i> one of yours)
<div class="card">The team lead may see my location Monday-Friday 07:30-16:30, except when I am at home.</div>
<p><span class="ok">Good:</span> “Monday to Friday, from 7:30 am to 4:30 pm, my team lead can see where I am, but not while I'm at home.”<br>
<span class="no">Not good:</span> “My team lead can see my location during work hours.” (times and the at-home exception are lost)</p>
<b>Example 2</b> (two times: when recorded and when viewed)
<div class="card">Accounting may only see records made from 13:00 to 15:00, and only when viewing after 18:00.</div>
<table class="t"><tr><th>Accounting opens the app at</th><th>Location recorded at</th><th>Allowed?</th></tr>
<tr><td>19:00</td><td>14:00</td><td class="ok">Yes</td></tr>
<tr><td>19:00</td><td>10:00</td><td class="no">No (recorded outside 13:00-15:00)</td></tr>
<tr><td>14:30</td><td>14:00</td><td class="no">No (opened before 18:00)</td></tr></table>
<p><span class="ok">Good:</span> “Accounting can only look at where I was between 1 and 3 pm, and only once it's 6 pm or later.”<br>
<span class="no">Not good:</span> “Accounting can watch me live from 1 to 3 pm.” (“live” is wrong; the 6 pm condition is lost)</p>`,
unclear:"I do not understand this card",unclear_done:"marked as not understood",
task_h:"Your task",
task:`<p>This is part of a research project on location-data privacy. Each <b>card</b> describes what an employee wants:
<b>who</b> in the company may see the location records of their phone, <b>when</b>, and <b>with which exceptions</b>.</p>
<p>Please <b>rewrite each card in your own words</b>, as you would message the IT team to set up the permissions.
Your sentences are used to test whether software understands rules written in natural language, so what matters is
the <b>exact meaning</b> and a <b>natural wording</b>, not style.</p>
<p class="mut">About 17–18 cards per person, 30–45 minutes. Nothing personal is collected besides your writer code and your sentences.</p>${CONSENT.en}`,
guide_h:"Step by step",
guide:`<ol><li>Open this file in <b>Chrome or Edge on a computer</b> (double-click it). Nothing to install, no internet needed.</li>
<li>Choose <b>your code</b> (for example W03) as given by the organiser. Your cards appear.</li>
<li>For each card: read it carefully and rewrite it in the box below. Choose the language of your sentence. If unsure, write a note.</li>
<li>Your work is <b>saved in the browser</b> automatically, separately for each code. You can stop and continue later on the <b>same computer and browser</b>,
as long as you do not clear the browsing data. If you share a computer, each person chooses only their own code.</li>
<li>When done (progress bar full), click <b>Export file</b>. The browser downloads <code>tempacp_writer_&lt;code&gt;.json</code>.</li>
<li>Send that file to the organiser (email or chat). You do not need to send this HTML file back.</li></ol>`,
rules:`<b>Important</b><ul>
<li>Keep the <b>exact meaning</b> of the card: the same people, days, times, boundaries and exceptions. Do not add or drop any condition.</li>
<li>Boundaries follow the <b>time conventions</b> below. For a card saying "08:00-17:00", "from 8 to 5 pm" is enough; for a card saying
"<b>until and including</b> 17:00", your sentence must say that 17:00 <b>is included</b>.</li>
<li><b>Do not copy</b> the card's wording. Write naturally, as you would say or text it.</li>
<li><b>Do not use ChatGPT, other AI tools or machine translation.</b> The study needs sentences written by people.</li>
<li>Work <b>alone</b>; do not discuss with other writers.</li>
<li>"Viewing time" is when the viewer opens the data; "records made at…" is when the location was recorded.</li></ul>
<b>Time conventions</b>${CONV.en}`,
code:"Your code",deflang:"Default language",show:"Show cards in",export:"Export file",
export_note:"File tempacp_writer_<code>.json — send it to the organiser.",
card:"Card",write_below:"Rewrite in your own words:",language:"Language",note:"Note (if the card is unclear)",
choose:"Choose your code above.",cards:"cards",need_code:"Choose your code first.",
missing:n=>`${n} card(s) still empty. Export anyway?`}};
let UI="vi";try{UI=localStorage.getItem("tempacp_ui")||"vi"}catch(e){}
function t(k){return T[UI][k]}
function setUi(v){UI=v;document.getElementById("ui").value=v;try{localStorage.setItem("tempacp_ui",v)}catch(e){}document.documentElement.lang=v;
document.querySelectorAll("[data-t]").forEach(e=>{const s=t(e.dataset.t);if(e.dataset.html)e.innerHTML=s;else e.textContent=s});
document.title="TempACP-Bench · "+t("title");document.getElementById("show").value=v;render()}
// one store per writer code: two people on one computer never see or export each other's sentences
function blank(c){return{writer:c,statements:{}}}
function load(c){try{const x=localStorage.getItem("tempacp_writer:"+c);if(x)return JSON.parse(x)}catch(e){}return blank(c)}
let S=blank("");try{const l=localStorage.getItem("tempacp_writer_last");if(l&&ASSIGN[l])S=load(l)}catch(e){}
const who=document.getElementById("who");Object.keys(ASSIGN).sort().forEach(w=>{const o=document.createElement("option");o.value=w;o.textContent=w;who.appendChild(o)});
who.value=S.writer||"";who.onchange=()=>{S=who.value?load(who.value):blank("");save();render()};
document.getElementById("show").onchange=render;
function CODE(){return S.writer}
/*CONSENT_JS*/
function save(){if(S.writer){try{localStorage.setItem("tempacp_writer:"+S.writer,JSON.stringify(S));localStorage.setItem("tempacp_writer_last",S.writer)}catch(e){}}cnt()}
function esc(s){return String(s).replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]))}
function done(){const ids=ASSIGN[S.writer]||[];return ids.filter(i=>{const s=S.statements[i]||{};return s.unclear||(s.text||"").trim()}).length}
function cnt(){const ids=ASSIGN[S.writer]||[];const d=done();
document.getElementById("cnt").textContent=ids.length?`${d}/${ids.length} ${t("cards")}`:"";document.getElementById("bar").style.width=ids.length?(100*d/ids.length)+"%":"0"}
function render(){const ids=ASSIGN[S.writer]||[];const sh=document.getElementById("show").value;const other=sh==="vi"?"en":"vi";const def=document.getElementById("lang").value;
document.getElementById("list").innerHTML=ids.map((id,n)=>{const s=S.statements[id]||{};return `<div class="box"><div class="mut">${t("card")} ${n+1}/${ids.length}</div>
<div class="card">${esc(CARDS[id][sh])}</div><div class="card2">${esc(CARDS[id][other])}</div><p class="mut">${t("write_below")}</p>
<textarea oninput="put('${id}','text',this.value)" ${s.unclear?"disabled":""}>${esc(s.text||"")}</textarea>
<div class="row"><label class="unc"><input type="checkbox" ${s.unclear?"checked":""} onchange="put('${id}','unclear',this.checked);render()"> ${t("unclear")}</label></div>
<div class="row"><label>${t("language")} <select onchange="put('${id}','lang',this.value)">${["vi","en"].map(l=>`<option value="${l}" ${(s.lang||def)===l?"selected":""}>${l==="vi"?"Tiếng Việt":"English"}</option>`).join("")}</select></label>
<input placeholder="${esc(t("note"))}" style="flex:1" value="${esc(s.note||"")}" oninput="put('${id}','note',this.value)"></div></div>`}).join("")||`<p class="mut">${t("choose")}</p>`;cnt()}
function put(id,k,v){S.statements[id]=S.statements[id]||{lang:document.getElementById("lang").value};S.statements[id][k]=v;save()}
function exp(){if(!S.writer){alert(t("need_code"));return}if(!consentOk())return;const left=(ASSIGN[S.writer]||[]).length-done();if(left>0&&!confirm(t("missing")(left)))return;
const mine={};(ASSIGN[S.writer]||[]).forEach(i=>{if(S.statements[i])mine[i]=S.statements[i]});
const b=new Blob([JSON.stringify({writer:S.writer,statements:mine,consent:S.consent||{},tool:TOOL,exported:new Date().toISOString()},null,1)],{type:"application/json"});
const a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=`tempacp_writer_${S.writer}.json`;a.click()}
document.getElementById("ui").value=UI;setUi(UI);
</script></body></html>
"""

FILTER_HTML = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>TempACP-Bench · Lọc câu viết lại / Check paraphrases</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{margin:0;font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:#fafaf7;color:#1d1d1b}
.wrap{max-width:840px;margin:0 auto;padding:20px 18px 60px}h1{font-size:22px;margin:0 0 6px}h2{font-size:17px;margin:4px 0 8px}
.box{background:#fff;border:1px solid #dcdcd4;border-radius:10px;padding:14px 16px;margin:12px 0}
.src{color:#6b6b66}.p{font-size:17px;margin:6px 0}.mut{color:#6b6b66;font-size:14px}
button,select,input{font:inherit}button{padding:5px 12px;border:1px solid #c9c9c0;border-radius:6px;background:#fff;cursor:pointer}
button.on.k{background:#2e7d4f;color:#fff}button.on.r{background:#a33b2b;color:#fff}button.pri{background:#2f5d8a;color:#fff;border-color:#2f5d8a}
.top{position:sticky;top:0;background:#fafaf7;padding:8px 0;border-bottom:1px solid #dcdcd4;z-index:2;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.lang{position:absolute;top:14px;right:18px}details summary{cursor:pointer;font-weight:600}ol,ul{margin:6px 0 6px 20px;padding:0}
.warn{background:#fff7e6;border-color:#f0d9a8}.f8{border-left:4px solid #b7791f}.lab{font-size:12px;color:#6b6b66;text-transform:uppercase;letter-spacing:.04em}
</style></head><body><div class="wrap" style="position:relative">
<div class="lang"><select id="ui" onchange="setUi(this.value)"><option value="vi">Tiếng Việt</option><option value="en">English</option></select></div>
<h1 data-t="title"></h1>
<div class="box"><h2 data-t="task_h"></h2><div data-t="task" data-html="1"></div></div>
<div class="box"><details open><summary data-t="guide_h"></summary><div data-t="guide" data-html="1"></div></details></div>
<div class="box warn"><div data-t="rules" data-html="1"></div></div>
<div class="top"><label><span data-t="code"></span> <select id="who"><option value="">—</option></select></label>
<label><input type="checkbox" id="todo" onchange="render()"> <span data-t="only_todo"></span></label>
<span id="cnt" class="mut"></span><button class="pri" onclick="exp()" data-t="export"></button></div>
<div id="list"></div></div><script>
const ITEMS=/*ITEMS*/[], CODES=/*CODES*/[], TOOL="/*TOOL*/", CONV=/*CONV*/{}, CONSENT=/*CONSENT*/{};
const T={vi:{
title:"Kiểm tra câu viết lại",
task_h:"Nhiệm vụ của anh/chị",
task:`<p>Đây là một phần của nghiên cứu về quyền riêng tư dữ liệu vị trí. Mỗi mục gồm một <b>câu gốc</b> (một quy định
ai được xem vị trí của nhân viên, khi nào) và một <b>câu do máy viết lại</b>. Anh/chị quyết định câu viết lại
<b>có giữ đúng ý</b> câu gốc hay không. Chỉ những câu được <b>cả hai người kiểm tra</b> cùng chọn <b>Giữ</b> mới được dùng
trong nghiên cứu.</p><p class="mut">Có ${ITEMS.length} mục, mất khoảng 1,5–2 giờ; có thể chia làm nhiều lần.
Không thu thập thông tin cá nhân nào ngoài mã người kiểm tra và các lựa chọn.</p>${CONSENT.vi}`,
guide_h:"Hướng dẫn từng bước",
guide:`<ol><li>Mở file này bằng <b>Chrome hoặc Edge trên máy tính</b> (nhấp đúp). Không cần cài gì, không cần mạng.</li>
<li>Chọn <b>mã người kiểm tra</b> do người tổ chức đưa (<b>K1</b> hoặc <b>K2</b>). Mỗi mã có kho lưu riêng.</li>
<li>Với mỗi mục, so sánh câu viết lại với câu gốc rồi bấm <b>Giữ</b> hoặc <b>Bỏ</b>. Bấm lại để đổi ý.</li>
<li>Bài làm <b>tự lưu trong trình duyệt</b> (cùng máy, cùng trình duyệt, không xoá lịch sử). Tích "Chỉ hiện mục chưa chấm" để làm tiếp.</li>
<li>Chấm hết thì bấm <b>Xuất file</b>, rồi gửi file <code>tempacp_filter_&lt;mã&gt;.json</code> cho người tổ chức.</li></ol>`,
rules:`<b>Khi nào chọn Bỏ</b> — câu viết lại khác câu gốc ở bất kỳ điểm nào:<ul>
<li><b>Người xem</b> khác (ví dụ "nhân sự" thành "nhân viên", "quản lý" thành "chỉ quản lý" theo nghĩa khác).</li>
<li><b>Ngày</b> khác hoặc bị mất (ví dụ "ngày làm việc" bị bỏ, "mọi ngày" thành "ngày thường").</li>
<li><b>Giờ hoặc ranh giới</b> khác, đọc theo quy ước bên dưới. Ví dụ "08:00–17:00" và "từ 8 giờ đến 5 giờ chiều" là <b>cùng ý</b> (C1);
nhưng "đến hết 17:00" khác "đến 17:00", và "trước 10:00" khác "từ 10:00".</li>
<li><b>Điều kiện hay ngoại lệ</b> bị thêm, bớt hoặc đổi (đang trực, ở nhà, giờ xem với giờ tạo bản ghi).</li>
<li>Câu viết <b>sai ngôn ngữ</b> (không phải tiếng Việt hay tiếng Anh như câu gốc), sai ngữ pháp đến mức hiểu khác.</li></ul>
<b>Họ F8</b> (khung viền vàng): câu gốc <b>cố ý mơ hồ</b>. Chỉ <b>Giữ</b> nếu câu viết lại <b>vẫn mơ hồ theo đúng cách đó</b>;
<b>Bỏ</b> nếu nó đã chọn hẳn một cách hiểu (ví dụ "buổi tối" thành "18:00–22:00").<br>
Làm <b>một mình</b>, không bàn với người kiểm tra kia, <b>không dùng công cụ AI</b>. Khi phân vân giữa Giữ và Bỏ, chọn <b>Bỏ</b>.
<br><b>Quy ước đọc giờ</b>${CONV.vi}`,
code:"Mã người kiểm tra",only_todo:"Chỉ hiện mục chưa chấm",export:"Xuất file",keep:"Giữ",reject:"Bỏ",
src:"Câu gốc",para:"Câu viết lại",fam:"họ thẻ",done:"đã chấm",need_code:"Chọn mã trước.",
missing:n=>`Còn ${n} mục chưa chấm. Vẫn xuất file?`,all_done:"Đã chấm hết. Bấm Xuất file."},
en:{
title:"Check rewritten sentences",
task_h:"Your task",
task:`<p>This is part of a research project on location-data privacy. Each item has an <b>original sentence</b> (a rule
saying who may see an employee's location, and when) and a <b>machine-rewritten sentence</b>. You decide whether the
rewrite <b>keeps exactly the same meaning</b>. Only sentences that <b>both checkers</b> mark <b>Keep</b> are used in
the study.</p><p class="mut">${ITEMS.length} items, about 1.5–2 hours; you can split it into several sessions.
Nothing personal is collected besides your checker code and your choices.</p>${CONSENT.en}`,
guide_h:"Step by step",
guide:`<ol><li>Open this file in <b>Chrome or Edge on a computer</b> (double-click). Nothing to install, no internet needed.</li>
<li>Choose the <b>checker code</b> given by the organiser (<b>K1</b> or <b>K2</b>). Each code has its own storage.</li>
<li>For each item, compare the rewrite with the original and click <b>Keep</b> or <b>Reject</b>. Click again to change.</li>
<li>Your work is <b>saved in the browser</b> (same computer, same browser, do not clear browsing data). Tick "Show only unchecked items" to continue.</li>
<li>When everything is checked, click <b>Export file</b> and send <code>tempacp_filter_&lt;code&gt;.json</code> to the organiser.</li></ol>`,
rules:`<b>When to Reject</b> — the rewrite differs from the original in any way:<ul>
<li><b>Who</b> may see it changes (for example "HR" becomes "staff").</li>
<li>The <b>days</b> change or are dropped ("working days" lost, "any day" becomes "weekdays").</li>
<li><b>Times or boundaries</b> change, read with the conventions below. "08:00-17:00" and "from 8 to 5 pm" <b>mean the same</b> (C1);
but "until and including 17:00" is not "until 17:00", and "before 10:00" is not "from 10:00".</li>
<li>A <b>condition or exception</b> is added, dropped or changed (on call, at home, viewing time versus record time).</li>
<li>The rewrite is in the <b>wrong language</b> (not the language of the original), or so ungrammatical that the meaning changes.</li></ul>
<b>Family F8</b> (yellow edge): the original is <b>deliberately vague</b>. <b>Keep</b> only if the rewrite <b>stays vague in the same way</b>;
<b>Reject</b> if it picks one reading (for example "in the evening" becomes "18:00–22:00").<br>
Work <b>alone</b>, do not discuss with the other checker, <b>do not use AI tools</b>. When unsure between Keep and Reject, choose <b>Reject</b>.
<br><b>Time conventions</b>${CONV.en}`,
code:"Checker code",only_todo:"Show only unchecked items",export:"Export file",keep:"Keep",reject:"Reject",
src:"Original",para:"Rewrite",fam:"card family",done:"checked",need_code:"Choose your code first.",
missing:n=>`${n} item(s) not checked yet. Export anyway?`,all_done:"All items checked. Click Export file."}};
let UI="vi";try{UI=localStorage.getItem("tempacp_ui")||"vi"}catch(e){}
function t(k){return T[UI][k]}
function setUi(v){UI=v;document.getElementById("ui").value=v;try{localStorage.setItem("tempacp_ui",v)}catch(e){}document.documentElement.lang=v;
document.querySelectorAll("[data-t]").forEach(e=>{const s=t(e.dataset.t);if(e.dataset.html)e.innerHTML=s;else e.textContent=s});
document.title="TempACP-Bench · "+t("title");render()}
function blank(c){return{filterer:c,verdicts:{}}}
function load(c){try{const x=localStorage.getItem("tempacp_filter:"+c);if(x)return JSON.parse(x)}catch(e){}return blank(c)}
let S=blank("");try{const l=localStorage.getItem("tempacp_filter_last");if(l&&CODES.includes(l))S=load(l)}catch(e){}
const who=document.getElementById("who");CODES.forEach(c=>{const o=document.createElement("option");o.value=c;o.textContent=c;who.appendChild(o)});
who.value=S.filterer||"";who.onchange=()=>{S=who.value?load(who.value):blank("");save();render()};
function esc(s){return String(s).replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]))}
function CODE(){return S.filterer}
/*CONSENT_JS*/
function save(){if(S.filterer){try{localStorage.setItem("tempacp_filter:"+S.filterer,JSON.stringify(S));localStorage.setItem("tempacp_filter_last",S.filterer)}catch(e){}}
document.getElementById("cnt").textContent=`${Object.keys(S.verdicts).length}/${ITEMS.length} ${t("done")}`}
function set(p,v){if(!S.filterer){alert(t("need_code"));return}S.verdicts[p]=v;save();const el=document.getElementById("i-"+p);if(el)el.outerHTML=item(ITEMS.find(i=>i.pid===p))}
function item(i){const v=S.verdicts[i.pid];return `<div class="box ${i.family==="F8"?"f8":""}" id="i-${i.pid}"><div class="mut">${i.pid} · ${t("fam")} ${i.family}</div>
<div class="src"><span class="lab">${t("src")}</span> ${esc(i.source)}</div><div class="p"><span class="lab">${t("para")}</span> ${esc(i.nl)}</div>
<button class="k ${v==="keep"?"on":""}" onclick="set('${i.pid}','keep')">${t("keep")}</button> <button class="r ${v==="reject"?"on":""}" onclick="set('${i.pid}','reject')">${t("reject")}</button></div>`}
function render(){const todo=document.getElementById("todo").checked;const xs=ITEMS.filter(i=>!todo||!S.verdicts[i.pid]);
document.getElementById("list").innerHTML=xs.map(item).join("")||`<p class="mut">${t("all_done")}</p>`;save()}
function exp(){if(!S.filterer){alert(t("need_code"));return}if(!consentOk())return;const left=ITEMS.length-Object.keys(S.verdicts).length;if(left>0&&!confirm(t("missing")(left)))return;
const b=new Blob([JSON.stringify({...S,tool:TOOL,exported:new Date().toISOString(),items:ITEMS.length},null,1)],{type:"application/json"});
const a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=`tempacp_filter_${S.filterer}.json`;a.click()}
document.getElementById("ui").value=UI;setUi(UI);
</script></body></html>
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.bench.rq5_writers")
    ap.add_argument("--bench", default="bench/rq5")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("kit")
    p.add_argument("--writers", type=int, default=12)
    p.add_argument("--per-template", type=int, default=3)
    p.add_argument("--heldout", type=int, default=3)
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    p = sub.add_parser("ingest")
    p.add_argument("--files", nargs="+", required=True)
    p = sub.add_parser("paraphrase")
    p.add_argument("--model", default="gemma3:27b")
    p.add_argument("--n", type=int, default=3)
    p.add_argument("--allow-same-family", action="store_true")
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    p = sub.add_parser("filter-page")
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    p = sub.add_parser("filter-ingest")
    p.add_argument("--a", required=True)
    p.add_argument("--b", required=True)
    p.add_argument("--writers", action="store_true", help="check of the writers' sentences (filter_writers.html)")
    p = sub.add_parser("write-page")
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    p = sub.add_parser("filter-writers-page")
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    sub.add_parser("build")
    a = ap.parse_args(argv)
    global BENCH
    BENCH = Path(a.bench)
    if a.cmd == "kit":
        return kit(a.writers, a.per_template, a.heldout, a.contact)
    if a.cmd == "ingest":
        files = [f for pat in a.files for f in (glob.glob(pat) or [pat])]
        return ingest(files)
    if a.cmd == "paraphrase":
        return paraphrase(a.model, a.n, allow_same_family=a.allow_same_family, contact=a.contact)
    if a.cmd == "filter-page":
        return filter_page(a.contact)
    if a.cmd == "filter-ingest":
        return filter_ingest(a.a, a.b, writers=a.writers)
    if a.cmd == "write-page":
        return write_page(a.contact)
    if a.cmd == "filter-writers-page":
        return filter_writers_page(a.contact)
    return build()


if __name__ == "__main__":
    sys.exit(main())
