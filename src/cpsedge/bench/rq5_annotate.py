"""Gold annotation for TempACP-Bench (spec 08 §M17 step 2-3): two annotators who are not authors write the gold.

    uv run python -m cpsedge.bench.rq5_annotate tool     --bench bench/rq5            # -> bench/rq5/annotate.html
    uv run python -m cpsedge.bench.rq5_annotate kappa    --a ann_A.json --b ann_B.json --bench bench/rq5
    uv run python -m cpsedge.bench.rq5_annotate finalize --adjudicated ann_final.json --bench bench/rq5

Annotators never see the draft Cedar. In annotate.html each one writes, for every card (and for every reading of an
F8 card), a policy as a list of rules in a form: allow / forbid; roles; day type; on call; at home; record-time
windows; viewing-time windows (deny by default, a matching forbid wins: the Cedar semantics). The page keeps the
work in the browser and exports one JSON file.
`kappa` evaluates both annotators' policies on the 200 probes of every template and reports Cohen's kappa per
template, per family and overall (target >= 0.8 per family), plus the disagreeing probes for adjudication.
`finalize` turns the adjudicated file into bench/rq5/gold/*.cedar, checks every gold with M10 (differential test)
and reports where the final gold differs from the authors' draft.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Optional

from cpsedge.bench.rq5_templates import (CONSENT_JS, CONTACT_DEFAULT, ROLES, TOOL_VERSIONS, Rule, all_templates,
                                         consent_html, conventions_html, decide, eq, flag, ge, le, lt, probes)

ANNOTATORS = ("A", "B")


# ------------------------------------------------------------------------------------------ form rules -> Rule
def window(attr: str, w: dict):
    """{from: "08:00", to: "17:00", incl: false}; to "24:00" = end of day; from >= to wraps over midnight."""
    def m(s):
        h, mi = str(s).split(":")
        return int(h) * 60 + int(mi)
    a, b, inc = m(w["from"]), m(w["to"]), bool(w.get("incl"))
    if b >= 1440:                                   # "until the end of the day"
        return None if a == 0 else ge(attr, a)
    hi = le(attr, b) if inc else lt(attr, b)
    if b > a:
        return hi if a == 0 else (ge(attr, a) & hi)
    return ge(attr, a) | hi                         # wraps over midnight


def any_of(conds):
    conds = [c for c in conds]
    if any(c is None for c in conds):
        return None
    out = conds[0]
    for c in conds[1:]:
        out = out | c
    return out


def form_rule(r: dict) -> Rule:
    conds = []
    if r.get("day") in ("work", "off"):
        conds.append(eq("dayType", r["day"]))
    for attr, key in (("onCall", "oncall"), ("atHome", "home")):
        v = r.get(key)
        if v == "yes":
            conds.append(flag(attr))
        elif v == "no":
            conds.append(~flag(attr))
    for attr, key in (("minute", "rec"), ("accessMinute", "view")):
        ws = r.get(key) or []
        if ws:
            c = any_of([window(attr, w) for w in ws])
            if c is not None:
                conds.append(c)
    when = None
    for c in conds:
        when = c if when is None else (when & c)
    roles = tuple(x for x in ROLES if x in (r.get("roles") or []))
    return Rule("forbid" if r.get("effect") == "forbid" else "permit", roles or None, when)


def policy_rules(p: list[dict]) -> list[Rule]:
    return [form_rule(r) for r in p]


# ------------------------------------------------------------------------------------------ kappa
def cohen(a: list[bool], b: list[bool]) -> Optional[float]:
    n = len(a)
    if n == 0:
        return None
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def policy_keys(t) -> list[str]:
    return ["gold"] if not t.interpretations else [i["id"] for i in t.interpretations]


def load_ann(path: str) -> dict:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    if d.get("tool") not in ("rq5-annotate-v2", TOOL_VERSIONS["annotate"]):
        print(f"WARNING {path}: made with tool {d.get('tool')!r}, expected {TOOL_VERSIONS['annotate']!r}")
    if d.get("annotator") not in ANNOTATORS:
        print(f"WARNING {path}: annotator code {d.get('annotator')!r} is not one of {ANNOTATORS}")
    c = d.get("consent") or {}
    if not c.get("participate"):
        raise SystemExit(f"STOP {path}: annotator {d.get('annotator')!r} did not tick 'agree to take part'")
    from cpsedge.bench.rq5_writers import record_consent
    record_consent("annotate", d.get("annotator"), c)
    return d.get("templates", {}), d.get("annotator", Path(path).stem)


def kappa(a_path: str, b_path: str, bench: Path) -> int:
    A, na = load_ann(a_path)
    B, nb = load_ann(b_path)
    rows, dis, fam = [], [], {}
    for t in all_templates():
        ps = probes(t, 200)
        for k in policy_keys(t):
            pa = ((A.get(t.id) or {}).get("policies") or {}).get(k)
            pb = ((B.get(t.id) or {}).get("policies") or {}).get(k)
            if pa is None or pb is None:
                rows.append({"template": t.id, "family": t.family, "policy": k, "kappa": None, "agree": None,
                             "missing": ",".join(x for x, p in ((na, pa), (nb, pb)) if p is None)})
                continue
            ra, rb = policy_rules(pa), policy_rules(pb)
            draft = t.rules if k == "gold" else next(i["rules"] for i in t.interpretations if i["id"] == k)
            da, db = [], []
            for w in ps:
                world = {x: v for x, v in w.items() if x != "probe"}
                x, y = decide(ra, world), decide(rb, world)
                da.append(x)
                db.append(y)
                if x != y:
                    dis.append({"template": t.id, "policy": k, "probe": w["probe"], **world, na: x, nb: y,
                                "draft": decide(draft, world)})
            fam.setdefault(t.family, ([], []))
            fam[t.family][0].extend(da)
            fam[t.family][1].extend(db)
            rows.append({"template": t.id, "family": t.family, "policy": k, "kappa": cohen(da, db),
                         "agree": sum(x == y for x, y in zip(da, db)) / len(da), "missing": ""})
    allA = [x for f in fam.values() for x in f[0]]
    allB = [x for f in fam.values() for x in f[1]]
    rep = {"annotators": [na, nb], "kappa_overall": cohen(allA, allB),
           "kappa_by_family": {f: cohen(*v) for f, v in sorted(fam.items())},
           "templates_below_0.8": sorted({r["template"] for r in rows if r["kappa"] is not None and r["kappa"] < 0.8}),
           "missing": sorted({r["template"] for r in rows if r["missing"]}), "disagreeing_probes": len(dis)}
    out = bench / "annotation"
    out.mkdir(parents=True, exist_ok=True)
    with (out / "kappa_by_template.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    if dis:
        with (out / "disagreements.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(dis[0]))
            w.writeheader()
            w.writerows(dis)
    (out / "kappa.json").write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(rep, indent=1))
    print(f"-> {out}/kappa.json, kappa_by_template.csv" + (", disagreements.csv" if dis else ""))
    return 0


# ------------------------------------------------------------------------------------------ finalize
def finalize(adj_path: str, bench: Path, schema_path: str = "schema/attributes.yaml") -> int:
    from cpsedge.bench.rq5_templates import Template
    from cpsedge.compiler import compile_cedar
    from cpsedge.compiler.kleene import classical
    from cpsedge.contracts import load_attributes

    F, who = load_ann(adj_path)
    schema = load_attributes(schema_path)
    gold_dir = bench / "gold"
    gold_dir.mkdir(parents=True, exist_ok=True)
    diff, problems, index = [], [], {}
    for t in all_templates():
        for k in policy_keys(t):
            p = ((F.get(t.id) or {}).get("policies") or {}).get(k)
            if p is None:
                problems.append(f"{t.id} {k}: missing in the adjudicated file")
                continue
            rules = policy_rules(p)
            if not any(r.effect == "permit" for r in rules):
                problems.append(f"{t.id} {k}: no allow rule (denies everything)")
            name = t.id if k == "gold" else k
            text = Template(t.id, t.family, "", "", rules).cedar()
            (gold_dir / f"{name}.cedar").write_text(text, encoding="utf-8")
            index[name] = {"template": t.id, "family": t.family, "split": t.split, "policy": k,
                           "rules": p, "file": f"gold/{name}.cedar"}
            try:
                ir = compile_cedar(text, schema)
            except Exception as e:  # noqa: BLE001
                problems.append(f"{name}: M10 compile error {e}")
                continue
            draft = t.rules if k == "gold" else next(i["rules"] for i in t.interpretations if i["id"] == k)
            n_diff = 0
            for w in probes(t, 200):
                world = {x: v for x, v in w.items() if x != "probe"}
                if classical(ir, world) != decide(rules, world):
                    problems.append(f"{name}: M10 differs from the form semantics on {world}")
                    break
                n_diff += decide(draft, world) != decide(rules, world)
            diff.append({"policy": name, "family": t.family, "probes_differing_from_draft": n_diff})
    (bench / "gold.json").write_text(json.dumps({"adjudicated_by": who, "policies": index}, indent=1,
                                                ensure_ascii=False) + "\n", encoding="utf-8")
    with (bench / "annotation" / "gold_vs_draft.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["policy", "family", "probes_differing_from_draft"])
        w.writeheader()
        w.writerows(diff)
    print(f"{len(index)} gold policies -> {gold_dir}; differing from the draft: "
          f"{sum(d['probes_differing_from_draft'] > 0 for d in diff)}")
    for p in problems:
        print("PROBLEM:", p)
    return 1 if problems else 0


# ------------------------------------------------------------------------------------------ the HTML tool
def tool(bench: Path, contact: str = CONTACT_DEFAULT) -> int:
    cards = []
    for t in all_templates():
        cards.append({"id": t.id, "family": t.family, "en": t.card_en, "vi": t.card_vi,
                      "readings": [{"id": i["id"], "en": i["reading_en"], "vi": i["reading_vi"]}
                                   for i in t.interpretations]})
    html = (HTML.replace("/*CARDS*/[]", json.dumps(cards, ensure_ascii=False))
            .replace("/*CODES*/[]", json.dumps(list(ANNOTATORS)))
            .replace("/*TOOL*/", TOOL_VERSIONS["annotate"])
            .replace("/*CONSENT_JS*/", CONSENT_JS)
            .replace("/*CONV*/{}", json.dumps({k: conventions_html(k) for k in ("vi", "en")}, ensure_ascii=False))
            .replace("/*CONSENT*/{}", json.dumps({k: consent_html(k, contact) for k in ("vi", "en")},
                                                 ensure_ascii=False)))
    out = bench / "annotate.html"
    out.write_text(html, encoding="utf-8")
    print(f"-> {out} ({len(cards)} cards). Send this ONE file to each annotator; they open it in a browser.")
    return 0


HTML = r"""<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8"><title>TempACP-Bench · gán nhãn chính sách</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#fafaf7;--fg:#1d1d1b;--mut:#6b6b66;--line:#dcdcd4;--acc:#2f5d8a;--ok:#2e7d4f;--bad:#a33b2b;--card:#fff}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg)}
header{display:flex;gap:12px;align-items:center;padding:10px 18px;border-bottom:1px solid var(--line);background:var(--card);position:sticky;top:0;z-index:2;flex-wrap:wrap}
header h1{font-size:16px;margin:0 12px 0 0}header input{padding:5px 8px;border:1px solid var(--line);border-radius:6px}
button{font:inherit;padding:5px 11px;border:1px solid var(--line);border-radius:6px;background:var(--card);cursor:pointer}
button.pri{background:var(--acc);color:#fff;border-color:var(--acc)}button.sm{padding:2px 8px;font-size:13px}
main{display:grid;grid-template-columns:250px 1fr;min-height:calc(100vh - 54px)}
nav{border-right:1px solid var(--line);overflow:auto;max-height:calc(100vh - 54px);position:sticky;top:54px;background:var(--card)}
nav div{padding:6px 14px;cursor:pointer;border-bottom:1px solid #eee;font-size:14px;display:flex;justify-content:space-between}
nav div.cur{background:#e8eef5}nav .done{color:var(--ok)}nav .fam{background:#f3f3ee;font-weight:600;cursor:default;font-size:12px;color:var(--mut)}
section{padding:18px 26px;max-width:1000px}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px 16px;margin-bottom:14px}
.card .en{font-size:16px}.card .vi{color:var(--mut)}.reading{border-left:3px solid var(--acc);padding-left:10px;margin:10px 0}
.rule{border:1px solid var(--line);border-radius:8px;padding:10px 12px;margin:8px 0;background:var(--card)}
.rule.forbid{border-left:4px solid var(--bad)}.rule.permit{border-left:4px solid var(--ok)}
.row{display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin:4px 0}.row label{font-size:14px}
.lab{font-size:12px;color:var(--mut);text-transform:uppercase;letter-spacing:.04em;margin-right:4px}
.win{display:inline-flex;gap:4px;align-items:center;margin-right:10px;padding:2px 6px;border:1px solid var(--line);border-radius:6px}
.win input[type=time]{width:92px}select{font:inherit;padding:2px 4px}
.help{color:var(--mut);font-size:13px}.try{background:#f3f6f9;border-radius:8px;padding:10px 12px;margin-top:12px}
.dec{font-weight:600}.dec.y{color:var(--ok)}.dec.n{color:var(--bad)}textarea{width:100%;font:inherit;min-height:44px}
#gd{position:fixed;inset:0;background:rgba(0,0,0,.35);z-index:9;display:none;overflow:auto}
#gd .in{background:#fff;max-width:760px;margin:40px auto;padding:20px 24px;border-radius:10px}#gd h2{margin:0 0 8px;font-size:18px}
#gd ol,#gd ul{margin:6px 0 6px 20px;padding:0}.warn{background:#fff7e6;border:1px solid #f0d9a8;border-radius:8px;padding:10px 12px;margin-top:10px}
</style></head><body>
<header><h1>TempACP-Bench · gán nhãn chính sách</h1>
<label>Mã người gán nhãn <select id="who"><option value="">—</option></select></label>
<span id="prog" class="help"></span>
<button onclick="gopen()">Hướng dẫn / Guide</button>
<button onclick="exportJson()" class="pri">Xuất file JSON</button>
<label class="help">Mở file đã lưu <input type="file" id="imp" accept=".json" onchange="importJson(this)"></label>
</header>
<main><nav id="nav"></nav><section id="pane"></section></main>
<div id="gd"><div class="in"><div style="float:right"><select id="gl" onchange="gl(this.value)"><option value="vi">Tiếng Việt</option><option value="en">English</option></select>
<button class="pri" onclick="gclose()">OK</button></div><div id="gbody"></div></div></div>
<script>
const CARDS=/*CARDS*/[];
const ROLES=[["supervisor","quản lý"],["customer","khách hàng"],["hr","nhân sự"]];
const CODES=/*CODES*/[], TOOL="/*TOOL*/", CONV=/*CONV*/{}, CONSENT=/*CONSENT*/{};
// v3: what the words on the cards mean and where they go in the form (shown on every card and in the guide)
const EXPLAIN={vi:`<p>Mỗi thẻ là mong muốn của một nhân viên: <b>ai</b> trong công ty được mở xem vị trí điện thoại của họ, <b>khi nào</b>, có <b>ngoại lệ</b> gì.</p><ul>
<li><b>Quản lý</b>, <b>nhân sự</b> (phòng HR), <b>khách hàng</b> (khách của công ty) là ba vai trò trong ô “Ai xem”. <b>Mọi người / bất kỳ ai / mọi vai trò / không ai</b>: không tích vai trò nào (= mọi vai trò).</li>
<li><b>Ngày làm việc / ngày nghỉ</b>: ô “Loại ngày”. Thẻ ghi “mọi ngày” hoặc không nói gì về ngày: “bất kỳ”.</li>
<li><b>Trực / đang trực</b>: được phân công <b>trực ca</b> (ô “Đang trực” = có). <b>Không phải</b> “trực tiếp”.</li>
<li><b>Ở nhà / không ở nhà / ra khỏi nhà</b>: ô “Ở nhà”.</li>
<li><b>Hai mốc giờ.</b> “Bản ghi tạo…”, “vị trí lúc…”, “tôi ở đâu lúc…” là <b>giờ tạo bản ghi</b> (lúc điện thoại ghi lại vị trí). “Giờ xem”, “khi xem”, “nếu họ xem”, “lúc họ đang làm việc (giờ xem)” là <b>giờ người xem xem</b> (lúc người kia mở ứng dụng). Thẻ chỉ ghi giờ mà <b>không nói gì về lúc xem</b> thì giờ đó là <b>giờ tạo bản ghi</b>; để trống khung giờ người xem xem.</li>
<li><b>“Không ai được xem…”, “không bao giờ”</b>: luật <b>CẤM</b> (thắng mọi luật cho phép). <b>“… trừ …”</b> viết bằng luật CẤM hay bằng cách thu hẹp luật CHO PHÉP đều được, miễn kết quả như nhau; kiểm lại bằng “Thử một tình huống”.</li>
<li><b>“… cùng ngày”</b>: cũng vào loại ngày vừa nói ở vế trước (ví dụ “khách hàng cùng ngày 09:00–17:00” = khách hàng, cũng ngày làm việc, 09:00–17:00).</li></ul>`,
en:`<p>Each card states what an employee wants: <b>who</b> in the company may open the location of their phone, <b>when</b>, with which <b>exceptions</b>.</p><ul>
<li><b>Supervisor</b>, <b>HR</b>, <b>customers</b> are the three roles in “Ai xem” (who views). <b>Everyone / anyone / any role / no one</b>: tick no role (= every role).</li>
<li><b>Working days / days off</b>: “Loại ngày” (day type). “Any day” or nothing said about days: “bất kỳ” (any).</li>
<li><b>On call</b>: on duty for urgent work (“Đang trực” = có/yes).</li>
<li><b>At home / not at home / out of the house</b>: “Ở nhà” (at home).</li>
<li><b>Two times.</b> “Records made…”, “my location at…”, “where I was at…” are the <b>record time</b> (when the phone recorded the location). “Viewing time”, “when viewing”, “if they look”, “while they are at work (viewing time)” are the <b>viewing time</b> (when the other person opens the app). A card that gives times but <b>says nothing about viewing</b> means <b>record time</b>; leave the viewing-time windows empty.</li>
<li><b>“No one may…”, “never”</b>: a <b>FORBID</b> rule (beats every ALLOW). <b>“… except …”</b> may be written as a FORBID rule or by narrowing the ALLOW rule, as long as the result is the same; check with “Try a situation”.</li>
<li><b>“… on the same days”</b>: on the kind of day named just before.</li></ul>`};
// one store per annotator code, so two people on one computer never see or overwrite each other's work
function blank(c){return{annotator:c,templates:{}}}
function load(c){try{const x=localStorage.getItem("tempacp_ann:"+c);if(x)return JSON.parse(x)}catch(e){}return blank(c)}
let S=blank("");try{const l=localStorage.getItem("tempacp_ann_last");if(l&&CODES.includes(l))S=load(l)}catch(e){}
let cur=0;
function save(){if(S.annotator){try{localStorage.setItem("tempacp_ann:"+S.annotator,JSON.stringify(S));localStorage.setItem("tempacp_ann_last",S.annotator)}catch(e){}}prog()}
function CODE(){return S.annotator}
/*CONSENT_JS*/
function ui(){let v="vi";try{v=localStorage.getItem("tempacp_ui")||"vi"}catch(e){}return v}
function keys(c){return c.readings.length?c.readings.map(r=>r.id):["gold"]}
function st(c){if(!S.templates[c.id])S.templates[c.id]={policies:{},note:"",done:false};for(const k of keys(c))if(!S.templates[c.id].policies[k])S.templates[c.id].policies[k]=[];return S.templates[c.id]}
function prog(){const d=CARDS.filter(c=>S.templates[c.id]&&S.templates[c.id].done).length;document.getElementById("prog").textContent=`Đã xong ${d}/${CARDS.length}`;nav()}
function nav(){const n=document.getElementById("nav");let h="",f="";CARDS.forEach((c,i)=>{if(c.family!==f){f=c.family;h+=`<div class="fam">Họ ${f}</div>`}
const dn=S.templates[c.id]&&S.templates[c.id].done;h+=`<div class="${i===cur?"cur":""}" onclick="go(${i})"><span>${c.id}</span><span class="done">${dn?"✓":""}</span></div>`});n.innerHTML=h}
function go(i){cur=i;render();nav();window.scrollTo(0,0)}
function newRule(){return{effect:"permit",roles:[],day:"any",oncall:"any",home:"any",rec:[],view:[]}}
function sel(name,val,opts,on){return `<select onchange="${on}">`+opts.map(([v,l])=>`<option value="${v}" ${v===val?"selected":""}>${l}</option>`).join("")+"</select>"}
function wins(k,j,kind,ws){let h=ws.map((w,x)=>`<span class="win">từ <input type="time" value="${w.from}" onchange="setW('${k}',${j},'${kind}',${x},'from',this.value)"> đến <input type="time" value="${w.to==="24:00"?"23:59":w.to}" ${w.to==="24:00"?'data-eod="1"':""} onchange="setW('${k}',${j},'${kind}',${x},'to',this.value)">
<label><input type="checkbox" ${w.incl?"checked":""} onchange="setW('${k}',${j},'${kind}',${x},'incl',this.checked)">gồm cả phút cuối</label>
<label><input type="checkbox" ${w.to==="24:00"?"checked":""} onchange="setW('${k}',${j},'${kind}',${x},'eod',this.checked)">tới hết ngày</label>
<button class="sm" onclick="delW('${k}',${j},'${kind}',${x})">×</button></span>`).join("");
return h+`<button class="sm" onclick="addW('${k}',${j},'${kind}')">+ khung giờ</button>`+(ws.length?"":' <span class="help">(không có khung = mọi giờ)</span>')}
function ruleHtml(k,j,r){return `<div class="rule ${r.effect}"><div class="row"><span class="lab">Luật ${j+1}</span>
${sel("e",r.effect,[["permit","CHO PHÉP xem"],["forbid","CẤM xem (thắng mọi cho phép)"]],`setR('${k}',${j},'effect',this.value)`)}
<button class="sm" onclick="delR('${k}',${j})">Xoá luật</button></div>
<div class="row"><span class="lab">Ai xem</span>${ROLES.map(([v,l])=>`<label><input type="checkbox" ${r.roles.includes(v)?"checked":""} onchange="setRole('${k}',${j},'${v}',this.checked)">${l}</label>`).join("")}<span class="help">(không chọn = mọi vai trò)</span></div>
<div class="row"><span class="lab">Loại ngày</span>${sel("d",r.day,[["any","bất kỳ"],["work","ngày làm việc"],["off","ngày nghỉ"]],`setR('${k}',${j},'day',this.value)`)}
<span class="lab">Đang trực</span>${sel("o",r.oncall,[["any","bất kỳ"],["yes","có"],["no","không"]],`setR('${k}',${j},'oncall',this.value)`)}
<span class="lab">Ở nhà</span>${sel("h",r.home,[["any","bất kỳ"],["yes","có"],["no","không"]],`setR('${k}',${j},'home',this.value)`)}</div>
<div class="row"><span class="lab">Giờ tạo bản ghi</span>${wins(k,j,"rec",r.rec)}</div>
<div class="row"><span class="lab">Giờ người xem xem</span>${wins(k,j,"view",r.view)}</div></div>`}
function policyHtml(c,k,title){const P=st(c).policies[k];return `<div class="card">${title}${P.map((r,j)=>ruleHtml(k,j,r)).join("")}
<button onclick="addR('${k}')">+ Thêm luật</button>${tryHtml(k)}</div>`}
function tryHtml(k){return `<div class="try"><span class="lab">Thử một tình huống</span><div class="row">
${sel("r","supervisor",ROLES,"")} ${sel("d","work",[["work","ngày làm việc"],["off","ngày nghỉ"]],"")}
<label>giờ tạo <input type="time" value="09:00"></label><label>giờ xem <input type="time" value="10:00"></label>
<label><input type="checkbox">đang trực</label><label><input type="checkbox">ở nhà</label>
<button class="sm" onclick="tryIt(this,'${k}')">Xem kết quả</button><span class="dec"></span></div></div>`}
function render(){if(!S.annotator){document.getElementById("pane").innerHTML=`<div class="card"><b>Chọn mã người gán nhãn (A hoặc B) ở góc trên để bắt đầu.</b><br><span class="help">Choose your annotator code (A or B) at the top to start.</span></div>`;return}
const c=CARDS[cur],s=st(c);let h=`<div class="card"><div class="help">${c.id} · họ thẻ ${c.family}</div><div class="en">${esc(c.en)}</div><div class="vi">${esc(c.vi)}</div></div>
<details class="card" open><summary><b>Giải thích từ ngữ trên thẻ</b> <span class="help">· Words on the cards</span></summary>${EXPLAIN[ui()]}</details>
<details class="card"><summary><b>Quy ước đọc giờ (C1–C5)</b> <span class="help">· Time conventions</span></summary>${CONV[ui()]}</details>`;
if(c.readings.length){h+=`<p class="help">Câu này mơ hồ. Hãy viết MỘT chính sách cho MỖI cách hiểu dưới đây.</p>`;c.readings.forEach(r=>{h+=policyHtml(c,r.id,`<div class="reading"><b>${r.id}</b>: ${esc(r.en)}<br><span class="help">${esc(r.vi)}</span></div>`)})}
else h+=policyHtml(c,"gold","<p class='help'>Mặc định là KHÔNG được xem. Thêm các luật CHO PHÉP; luật CẤM thắng mọi luật cho phép.</p>");
h+=`<div class="card"><span class="lab">Ghi chú (chỗ phân vân)</span><textarea onchange="S.templates['${c.id}'].note=this.value;save()">${esc(s.note||"")}</textarea>
<div class="row"><label><input type="checkbox" ${s.done?"checked":""} onchange="S.templates['${c.id}'].done=this.checked;save()"> Đã xong thẻ này</label>
<button onclick="go(Math.max(0,cur-1))">← Trước</button><button class="pri" onclick="go(Math.min(CARDS.length-1,cur+1))">Tiếp →</button></div></div>`;
document.getElementById("pane").innerHTML=h}
function esc(s){return String(s).replace(/[&<>"]/g,m=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[m]))}
function P(k){return st(CARDS[cur]).policies[k]}
function addR(k){P(k).push(newRule());save();render()}function delR(k,j){P(k).splice(j,1);save();render()}
function setR(k,j,f,v){P(k)[j][f]=v;save();render()}
function setRole(k,j,v,on){const r=P(k)[j];r.roles=r.roles.filter(x=>x!==v);if(on)r.roles.push(v);save()}
function addW(k,j,kind){P(k)[j][kind].push({from:"08:00",to:"17:00",incl:false});save();render()}
function delW(k,j,kind,x){P(k)[j][kind].splice(x,1);save();render()}
function setW(k,j,kind,x,f,v){const w=P(k)[j][kind][x];if(f==="eod"){w.to=v?"24:00":"23:59";w.incl=false}else w[f]=v;save();render()}
function mm(s){const[a,b]=s.split(":").map(Number);return a*60+b}
function inW(m,w){const a=mm(w.from),b=w.to==="24:00"?1440:mm(w.to);if(b>=1440)return m>=a;const hi=w.incl?m<=b:m<b;return b>a?(m>=a&&hi):(m>=a||hi)}
function match(r,x){if(r.roles.length&&!r.roles.includes(x.role))return false;if(r.day!=="any"&&r.day!==x.day)return false;
if(r.oncall!=="any"&&(r.oncall==="yes")!==x.oncall)return false;if(r.home!=="any"&&(r.home==="yes")!==x.home)return false;
if(r.rec.length&&!r.rec.some(w=>inW(x.rec,w)))return false;if(r.view.length&&!r.view.some(w=>inW(x.view,w)))return false;return true}
function tryIt(b,k){const p=b.parentElement,s=p.querySelectorAll("select"),t=p.querySelectorAll("input[type=time]"),c=p.querySelectorAll("input[type=checkbox]");
const x={role:s[0].value,day:s[1].value,rec:mm(t[0].value),view:mm(t[1].value),oncall:c[0].checked,home:c[1].checked};
const R=P(k);const ok=!R.some(r=>r.effect==="forbid"&&match(r,x))&&R.some(r=>r.effect==="permit"&&match(r,x));
const d=p.querySelector(".dec");d.textContent=ok?"ĐƯỢC xem":"KHÔNG được xem";d.className="dec "+(ok?"y":"n")}
function exportJson(){save();if(!S.annotator){alert("Chọn mã người gán nhãn trước.");return}
if(!consentOk()){gopen();return}
const left=CARDS.filter(c=>!(S.templates[c.id]&&S.templates[c.id].done)).length;if(left&&!confirm(`Còn ${left} thẻ chưa đánh dấu xong. Vẫn xuất file?`))return;
const b=new Blob([JSON.stringify({...S,tool:TOOL,exported:new Date().toISOString(),cards:CARDS.length},null,1)],{type:"application/json"});
const a=document.createElement("a");a.href=URL.createObjectURL(b);a.download=`tempacp_annotation_${S.annotator}.json`;a.click()}
function importJson(inp){const f=inp.files[0];if(!f)return;const r=new FileReader();r.onload=()=>{try{const x=JSON.parse(r.result);if(!CODES.includes(x.annotator)){alert("File không có mã A hoặc B");return}
if(S.annotator&&S.annotator!==x.annotator&&!confirm(`File là của ${x.annotator}, không phải ${S.annotator}. Chuyển sang ${x.annotator}?`))return;
S=x;document.getElementById("who").value=S.annotator;save();render()}catch(e){alert("File không đọc được")}};r.readAsText(f)}
(function(){const w=document.getElementById("who");CODES.forEach(c=>{const o=document.createElement("option");o.value=c;o.textContent=c;w.appendChild(o)});w.value=S.annotator||"";
w.onchange=()=>{S=w.value?load(w.value):blank("");cur=0;save();render()}})();prog();render();
const G={vi:`<h2>Nhiệm vụ của anh/chị</h2><p>Đây là một phần của nghiên cứu về quyền riêng tư dữ liệu vị trí. Mỗi <b>thẻ</b> là mong muốn của một
nhân viên về việc <b>ai</b> được xem bản ghi vị trí của họ và <b>khi nào</b>. Anh/chị dịch từng thẻ thành một <b>chính sách</b> bằng
biểu mẫu (luật CHO PHÉP và luật CẤM). Hai người gán nhãn làm <b>độc lập</b>; chỗ hai người khác nhau sẽ được người tổ chức xem lại.
Kết quả là "đáp án chuẩn" để chấm phần mềm.</p><p>Có ${CARDS.length} thẻ, ước tính <b>4–6 giờ</b>; nên chia làm nhiều buổi. Không thu thập thông
tin cá nhân nào ngoài mã người gán nhãn và các chính sách.</p>
<h2>Hướng dẫn từng bước</h2><ol><li>Mở file bằng <b>Chrome hoặc Edge trên máy tính</b> (nhấp đúp). Không cần cài gì, không cần mạng.</li>
<li>Chọn <b>mã người gán nhãn</b> (A hoặc B) ở góc trên. Mỗi mã có kho lưu riêng; nếu dùng chung máy với người kia, mỗi người chỉ chọn đúng mã của mình
(tốt nhất là mỗi người một máy hoặc một hồ sơ trình duyệt riêng).</li>
<li>Chọn thẻ ở cột trái. Đọc câu (tiếng Anh và tiếng Việt). <b>Mặc định là KHÔNG được xem</b>: thêm luật CHO PHÉP cho các trường hợp
được xem; thêm luật CẤM cho trường hợp không bao giờ được xem (luật CẤM thắng mọi luật cho phép).</li>
<li>Mỗi luật: chọn ai xem (không chọn = mọi vai trò), loại ngày, đang trực, ở nhà, khung giờ tạo bản ghi, khung giờ người xem xem.
Ranh giới đọc theo <b>Quy ước đọc giờ</b> bên dưới: chỉ tích "gồm cả phút cuối" khi thẻ ghi rõ "đến hết".</li>
<li>Thẻ <b>F8</b> mơ hồ: viết <b>một chính sách cho mỗi cách hiểu</b> được liệt kê.</li>
<li>Dùng ô <b>Thử một tình huống</b> để kiểm tra vài trường hợp, nhất là ở ranh giới. Xong thẻ thì tích <b>Đã xong thẻ này</b>.</li>
<li>Bài làm <b>tự lưu trong trình duyệt</b> (cùng máy, cùng trình duyệt, không xoá lịch sử). Nên bấm <b>Xuất file JSON</b> sau mỗi buổi để
có bản sao; file mới nhất là file gửi đi. Xong hết thì gửi <code>tempacp_annotation_&lt;mã&gt;.json</code> cho người tổ chức.</li></ol>
<h2>Giải thích từ ngữ trên thẻ</h2>${EXPLAIN.vi}
<h2>Quy ước đọc giờ</h2>${CONV.vi}
<div class="warn">Làm <b>một mình</b>, không bàn với người gán nhãn kia, <b>không dùng công cụ AI</b>. Chỗ nào phân vân, chọn cách hiểu tự nhiên
nhất và ghi vào ô <b>Ghi chú</b>.</div>${CONSENT.vi}`,
en:`<h2>Your task</h2><p>This is part of a research project on location-data privacy. Each <b>card</b> states what an employee wants:
<b>who</b> may see their location records and <b>when</b>. You translate each card into a <b>policy</b> with the form (ALLOW and
FORBID rules). The two annotators work <b>independently</b>; the organiser reviews every disagreement. The result is the
"gold standard" used to score the software.</p><p>${CARDS.length} cards, an estimated <b>4–6 hours</b>; better split into several sessions.
Nothing personal is collected besides your annotator code and the policies.</p>
<h2>Step by step</h2><ol><li>Open the file in <b>Chrome or Edge on a computer</b> (double-click). Nothing to install, no internet needed.</li>
<li>Choose your <b>annotator code</b> (A or B) at the top. Each code has its own storage; if you share a computer with the other
annotator, each chooses only their own code (better: one computer or one browser profile each).</li>
<li>Pick a card on the left. Read it (English and Vietnamese). <b>By default nobody may see anything</b>: add ALLOW rules for the
cases that may be seen; add FORBID rules for cases that may never be seen (FORBID beats every ALLOW).</li>
<li>Each rule: who views (none ticked = every role), day type, on call, at home, record-time windows, viewing-time windows.
Boundaries follow the <b>time conventions</b> below: tick "include the last minute" only when the card says "until and including".</li>
<li><b>F8</b> cards are vague: write <b>one policy for each listed reading</b>.</li>
<li>Use <b>Try a situation</b> to check a few cases, especially at boundaries. When a card is finished, tick <b>Done</b>.</li>
<li>Work is <b>saved in the browser</b> (same computer and browser, do not clear browsing data). Click <b>Export JSON</b> after each
session as a backup; the newest file is the one to send. When everything is done, send <code>tempacp_annotation_&lt;code&gt;.json</code> to the organiser.</li></ol>
<div class="warn">Work <b>alone</b>, do not discuss with the other annotator, <b>do not use AI tools</b>. Where unsure, choose the most natural
reading and write it in the <b>Note</b> box. (The form itself is in Vietnamese; the cards are bilingual.)</div>
<h2>Words on the cards</h2>${EXPLAIN.en}
<h2>Time conventions</h2>${CONV.en}${CONSENT.en}`};
function gl(v){document.getElementById("gbody").innerHTML=G[v];document.getElementById("gl").value=v;try{localStorage.setItem("tempacp_ui",v)}catch(e){}}
function gopen(){let v="vi";try{v=localStorage.getItem("tempacp_ui")||"vi"}catch(e){}gl(v);document.getElementById("gd").style.display="block"}
function gclose(){document.getElementById("gd").style.display="none";try{localStorage.setItem("tempacp_ann_seen","1")}catch(e){}}
try{if(!localStorage.getItem("tempacp_ann_seen"))gopen()}catch(e){gopen()}

</script></body></html>
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.bench.rq5_annotate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("tool")
    p.add_argument("--bench", default="bench/rq5")
    p.add_argument("--contact", default=CONTACT_DEFAULT)
    p = sub.add_parser("kappa")
    p.add_argument("--a", required=True)
    p.add_argument("--b", required=True)
    p.add_argument("--bench", default="bench/rq5")
    p = sub.add_parser("finalize")
    p.add_argument("--adjudicated", required=True)
    p.add_argument("--bench", default="bench/rq5")
    a = ap.parse_args(argv)
    bench = Path(a.bench)
    if a.cmd == "tool":
        return tool(bench, a.contact)
    if a.cmd == "kappa":
        return kappa(a.a, a.b, bench)
    return finalize(a.adjudicated, bench)


if __name__ == "__main__":
    sys.exit(main())
