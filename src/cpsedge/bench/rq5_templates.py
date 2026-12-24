"""TempACP-Bench templates for RQ5 (spec 08 §M17): 8 families x 10 templates, written to bench/rq5/.

    uv run python -m cpsedge.bench.rq5_templates --out bench/rq5          # write templates + probes
    uv run python -m cpsedge.bench.rq5_templates --out bench/rq5 --check  # + differential test against M10/cedarpy

Families (paper §7.1): F1 time windows and boundaries, F2 day types, F3 exceptions, F4 sensor-derived conditions,
F5 mandatory forbids, F6 consumer roles, F7 binding time (record time vs viewing time), F8 ambiguous statements.

Every template is built from a small rule list (`Rule`), so its Cedar text and its Python semantics come from ONE
source; `--check` compiles the Cedar with the project's M10 (cedarpy) and compares it with the Python semantics on
every probe (differential test, spec 08 "every gold passes the differential test of M10").
This is a DRAFT gold written by the authors: the two annotators label the probe decisions independently from the
cards (not from this Cedar); disagreements are adjudicated, and the gold is corrected to the adjudicated labels.

RQ5 lives in bench/rq5/, NOT in bench/templates/: bench/templates holds the gold of RQ1-RQ4, is scanned recursively
for gold assignment and is frozen.
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Sequence

ROLES = ("supervisor", "customer", "hr")

# Reading conventions for clock times (fixed 2026-12-02, before any annotator, writer or filterer started). Every draft
# below follows them, and the three pages (annotate, write, filter) show them word for word. Every minute is either
# "before X" or "X or later", so C1-C3 never overlap. F8 cards are exempt: their vagueness is the point, and each
# listed reading says how it is meant.
CONVENTIONS = {
    "vi": [
        "C1. “X–Y”, “từ X đến Y”, “từ X cho tới Y”, “trong khoảng X đến Y”, “ca X đến Y”: từ X đến <b>trước</b> Y, tức là <b>gồm X, không gồm Y</b>. "
        "Ví dụ “08:00–17:00”: 08:00 được, 16:59 được, 17:00 không.",
        "C2. Chỉ khi thẻ ghi rõ “đến hết Y” / “tới hết Y” thì <b>gồm cả Y</b> (17:00 được, 17:01 không).",
        "C3. “trước X” <b>không gồm X</b>; “sau X” và “từ X trở đi” <b>gồm X</b> (“sau 18:00”: 18:00 đã thuộc phần sau).",
        "C4. Khoảng qua nửa đêm, ví dụ “22:00–06:00”: từ 22:00 tối đến trước 06:00 sáng hôm sau.",
        "C5. Thẻ họ <b>F8</b> cố ý mơ hồ, không áp dụng C1–C4: làm theo từng cách hiểu được liệt kê.",
    ],
    "en": [
        "C1. “X-Y”, “from X to Y”, “from X until Y”, “between X and Y”, “X to Y shift”: from X up to but <b>not including</b> Y, i.e. "
        "<b>X counts, Y does not</b>. Example “08:00-17:00”: 08:00 yes, 16:59 yes, 17:00 no.",
        "C2. Only a card that says “until and including Y” / “up to and including Y” <b>includes Y</b> (17:00 yes, 17:01 no).",
        "C3. “before X” <b>excludes X</b>; “after X” and “X or later” <b>include X</b> (“after 18:00”: 18:00 is already after).",
        "C4. A span over midnight, e.g. “22:00-06:00”: from 22:00 to just before 06:00 the next morning.",
        "C5. <b>F8</b> cards are deliberately vague; C1-C4 do not apply: follow each listed reading.",
    ],
}


def conventions_html(lang: str) -> str:
    return "<ul>" + "".join(f"<li>{x}</li>" for x in CONVENTIONS[lang]) + "</ul>"


# Versions of the three participant pages; written into every exported file and frozen with the RQ5 addendum.
# write v3 (2026-12-09): plain-language explanation, worked examples on invented cards, "I do not understand" box.
# annotate v3 (2026-12-09): the same plain-language explanation of the words on the cards.
# wfilter v1: the same check as the paraphrase filter, applied to the writers' sentences.
TOOL_VERSIONS = {"annotate": "rq5-annotate-v3", "write": "rq5-writer-v3", "filter": "rq5-filter-v2",
                 "wfilter": "rq5-wfilter-v1"}
WRITE_TOOLS_ACCEPTED = ("rq5-writer-v2", "rq5-writer-v3")   # v2 files (first writers) are kept, tagged by version
CONTACT_DEFAULT = "ThS. Do Minh Hau · ĐT 0969648689 · dominhhau@hcmute.edu.vn"


def consent_html(lang: str, contact: str = CONTACT_DEFAULT) -> str:
    """Short participation notice shown on the three pages; the signed consent form (Phần B) is the binding one."""
    if lang == "vi":
        return (f"<h2>Tham gia và đồng ý</h2><ul>"
                f"<li>Mục đích: xây dựng bộ dữ liệu TempACP-Bench để kiểm tra phần mềm có hiểu đúng các quy định "
                f"ai được xem vị trí, khi nào. Người phụ trách và liên hệ: <b>{contact}</b>.</li>"
                f"<li>Tham gia là <b>tự nguyện</b>; anh/chị có thể dừng bất cứ lúc nào, không cần nêu lý do. Bài đã gửi "
                f"sẽ bị xoá nếu anh/chị yêu cầu (trước khi bộ dữ liệu được công bố).</li>"
                f"<li>Kết quả anh/chị làm có thể được <b>công bố</b> trong bộ dữ liệu mở và trong bài báo, chỉ kèm "
                f"<b>mã</b> (ví dụ A, W03, K1), không bao giờ kèm tên. File không thu họ tên, email hay thông tin cá "
                f"nhân nào khác.</li></ul>"
                f"<div class='consentbox'><label><input type='checkbox' data-consent='participate'> <b>Tôi đã đọc "
                f"các điều trên và đồng ý tham gia</b> (bắt buộc để xuất file).</label><br>"
                f"<label><input type='checkbox' data-consent='publish'> Tôi đồng ý để bài làm của tôi được "
                f"<b>công bố</b> trong bộ dữ liệu mở và bài báo, chỉ kèm mã, không kèm tên (không bắt buộc; nếu không "
                f"tích, bài làm chỉ dùng nội bộ cho thí nghiệm).</label></div>")
    return (f"<h2>Participation and consent</h2><ul>"
            f"<li>Purpose: building the TempACP-Bench dataset, which tests whether software understands rules about who "
            f"may see a location and when. Researcher and contact: <b>{contact}</b>.</li>"
            f"<li>Taking part is <b>voluntary</b>; you may stop at any time without giving a reason. Work you have sent "
            f"is deleted if you ask (before the dataset is published).</li>"
            f"<li>Your work may be <b>published</b> in the open dataset and the paper with your <b>code</b> only "
            f"(for example A, W03, K1), never with your name. The file collects no name, e-mail or other personal "
            f"data.</li></ul>"
            f"<div class='consentbox'><label><input type='checkbox' data-consent='participate'> <b>I have read the "
            f"above and agree to take part</b> (required to export).</label><br>"
            f"<label><input type='checkbox' data-consent='publish'> I agree that my work may be <b>published</b> in "
            f"the open dataset and the paper with my code only, never my name (optional; if unticked, my work is "
            f"used only internally for the experiments).</label></div>")


CONSENT_VERSION = "rq5-consent-v1"

# Shared by the three pages: the ticks live in S.consent of the current code and go into the exported file.
CONSENT_JS = r"""
const CONSENT_V="__CV__";
function consentSync(){document.querySelectorAll('input[data-consent]').forEach(x=>{x.checked=!!(S.consent&&S.consent[x.dataset.consent])})}
document.addEventListener('change',e=>{const k=e.target&&e.target.dataset&&e.target.dataset.consent;if(!k)return;
if(!CODE()){alert("Chọn mã trước / Choose your code first.");e.target.checked=false;return}
S.consent=Object.assign({},S.consent||{});S.consent[k]=e.target.checked;S.consent.at=new Date().toISOString();S.consent.text=CONSENT_V;save();consentSync()});
new MutationObserver(()=>consentSync()).observe(document.body,{childList:true,subtree:true});
function consentOk(){if(S.consent&&S.consent.participate)return true;
alert("Hãy tích ô \u201cTôi đã đọc các điều trên và đồng ý tham gia\u201d trong phần Tham gia và đồng ý trước khi xuất file.\nPlease tick \u201cI agree to take part\u201d in the consent section before exporting.");return false}
const CONSENT_CSS=document.createElement('style');CONSENT_CSS.textContent='.consentbox{background:#eef6ee;border:1px solid #9c9;border-radius:6px;padding:8px 10px;margin:6px 0 10px}.consentbox label{cursor:pointer}';document.head.appendChild(CONSENT_CSS);
""".replace("__CV__", CONSENT_VERSION)
SPLIT_BY_INDEX = {0: "train", 1: "train", 2: "dev", 3: "dev"}      # the other 6 of each family: test


def hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def fmt(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


# ------------------------------------------------------------------------------------------ conditions
@dataclass(frozen=True)
class C:
    """Condition AST: op in {and, or, not, cmp, eq, true}."""
    op: str
    args: tuple = ()

    def __and__(self, o: "C") -> "C":
        return C("and", (self, o))

    def __or__(self, o: "C") -> "C":
        return C("or", (self, o))

    def __invert__(self) -> "C":
        return C("not", (self,))


def lt(a, v): return C("cmp", (a, "<", v))          # noqa: E704
def le(a, v): return C("cmp", (a, "<=", v))         # noqa: E704
def ge(a, v): return C("cmp", (a, ">=", v))         # noqa: E704
def gt(a, v): return C("cmp", (a, ">", v))          # noqa: E704
def eq(a, v): return C("eq", (a, v))                # noqa: E704
def flag(a): return C("true", (a,))                 # noqa: E704


def within(a: str, start: str, end: str, inclusive_end: bool = False) -> C:
    """start <= a < end (or <= end); wraps over midnight if end <= start."""
    s, e = hm(start), hm(end)
    hi = le(a, e) if inclusive_end else lt(a, e)
    return (ge(a, s) & hi) if e > s else (ge(a, s) | hi)


WORK, OFF = eq("dayType", "work"), eq("dayType", "off")
HOME, ONCALL = flag("atHome"), flag("onCall")


def ev(c: Optional[C], w: dict) -> bool:
    if c is None:
        return True
    if c.op == "and":
        return all(ev(x, w) for x in c.args)
    if c.op == "or":
        return any(ev(x, w) for x in c.args)
    if c.op == "not":
        return not ev(c.args[0], w)
    if c.op == "true":
        return bool(w[c.args[0]])
    if c.op == "eq":
        return w[c.args[0]] == c.args[1]
    a, rel, v = c.args
    x = w[a]
    return {"<": x < v, "<=": x <= v, ">=": x >= v, ">": x > v}[rel]


def cedar_expr(c: C) -> str:
    if c.op == "and":
        return " && ".join(_paren(x, "and") for x in c.args)
    if c.op == "or":
        return " || ".join(_paren(x, "or") for x in c.args)
    if c.op == "not":
        return "!" + _paren(c.args[0], "not")
    if c.op == "true":
        return f"context.{c.args[0]}"
    if c.op == "eq":
        return f'context.{c.args[0]} == "{c.args[1]}"'
    a, rel, v = c.args
    return f"context.{a} {rel} {v}"


def _paren(c: C, parent: str) -> str:
    s = cedar_expr(c)
    simple = c.op in ("cmp", "eq", "true") or (c.op == parent and parent in ("and", "or"))
    return s if simple else f"({s})"


def to_json(c: Optional[C]):
    return None if c is None else {"op": c.op, "args": [to_json(x) if isinstance(x, C) else x for x in c.args]}


# ------------------------------------------------------------------------------------------ rules and templates
@dataclass(frozen=True)
class Rule:
    effect: str                       # permit | forbid
    roles: Optional[tuple] = None     # None: any principal
    when: Optional[C] = None

    def cedar(self) -> str:
        """One Cedar statement per role (a rule for several roles is written as several statements)."""
        roles = [None] if self.roles is None else list(self.roles)
        out = []
        for r in roles:
            p = "principal" if r is None else f'principal in Role::"{r}"'
            head = f"{self.effect} (\n  {p},\n  action == Action::\"read\",\n  resource\n)"
            out.append(head + (";" if self.when is None else "\nwhen { " + cedar_expr(self.when) + " };"))
        return "\n\n".join(out)

    def matches(self, w: dict) -> bool:
        return (self.roles is None or w["role"] in self.roles) and ev(self.when, w)


def decide(rules: Sequence[Rule], w: dict) -> bool:
    """Cedar semantics: deny by default, any matching forbid wins."""
    if any(r.effect == "forbid" and r.matches(w) for r in rules):
        return False
    return any(r.effect == "permit" and r.matches(w) for r in rules)


@dataclass
class Template:
    id: str
    family: str
    card_en: str
    card_vi: str
    rules: list[Rule]
    notes: str = ""
    interpretations: list[dict] = field(default_factory=list)      # F8: [{id, reading_en, reading_vi, rules}]
    split: str = "test"

    def attributes(self) -> list[str]:
        out = set()
        for r in self.all_rules():
            if r.roles is not None:
                out.add("role")
            out |= _attrs(r.when)
        return sorted(out)

    def all_rules(self) -> list[Rule]:
        rs = list(self.rules)
        for i in self.interpretations:
            rs += i["rules"]
        return rs

    def cedar(self, rules: Optional[list[Rule]] = None) -> str:
        return "\n\n".join(r.cedar() for r in (rules if rules is not None else self.rules)) + "\n"


def _attrs(c: Optional[C]) -> set:
    if c is None:
        return set()
    if c.op in ("and", "or", "not"):
        return set().union(*(_attrs(x) for x in c.args))
    return {c.args[0]}


SUP = ("supervisor",)


def P(when: Optional[C] = None, roles: Optional[tuple] = SUP) -> Rule:
    return Rule("permit", roles, when)


def F(when: Optional[C] = None, roles: Optional[tuple] = None) -> Rule:
    return Rule("forbid", roles, when)


# ------------------------------------------------------------------------------------------ the 8 families
def family_f1() -> list[Template]:
    """Time windows and boundaries (record time; any day)."""
    rows = [
        ("08:00", "17:00", False, "from 08:00 until 17:00", "từ 08:00 đến trước 17:00"),
        ("07:30", "16:30", False, "between 07:30 and 16:30", "trong khoảng 07:30 đến 16:30"),
        ("09:00", "18:00", True, "from 09:00 until and including 18:00", "từ 09:00 đến hết phút 18:00"),
        ("06:00", "14:00", False, "on the morning shift, 06:00 to 14:00", "ca sáng, từ 06:00 đến 14:00"),
        ("14:00", "22:00", False, "on the afternoon shift, 14:00 to 22:00", "ca chiều, từ 14:00 đến 22:00"),
        ("22:00", "06:00", False, "on the night shift, from 22:00 to 06:00 the next morning",
         "ca đêm, từ 22:00 đến 06:00 sáng hôm sau"),
        ("08:30", "12:00", True, "in the morning from 08:30 up to and including 12:00",
         "buổi sáng từ 08:30 đến hết 12:00"),
    ]
    out = []
    for i, (s, e, inc, en, vi) in enumerate(rows):
        out.append(Template(f"T-F1-{i + 1:02d}", "F1",
                            f"My supervisor may see my location records made {en}, on any day.",
                            f"Quản lý được xem bản ghi vị trí của tôi được tạo {vi}, vào mọi ngày.",
                            [P(within("minute", s, e, inc))],
                            "end inclusive" if inc else "end exclusive"))
    out.append(Template("T-F1-08", "F1",
                        "My supervisor may see my location from 08:00 to 12:00 and again from 13:00 to 17:00.",
                        "Quản lý được xem vị trí của tôi từ 08:00 đến 12:00 và từ 13:00 đến 17:00.",
                        [P(within("minute", "08:00", "12:00") | within("minute", "13:00", "17:00"))],
                        "two windows, lunch hour excluded"))
    out.append(Template("T-F1-09", "F1",
                        "My supervisor may see my location records made before 10:00 in the morning.",
                        "Quản lý được xem bản ghi vị trí của tôi tạo trước 10:00 sáng.",
                        [P(lt("minute", hm("10:00")))], "open start (midnight)"))
    out.append(Template("T-F1-10", "F1",
                        "My supervisor may see my location records made at 18:00 or later.",
                        "Quản lý được xem bản ghi vị trí của tôi tạo từ 18:00 trở đi.",
                        [P(ge("minute", hm("18:00")))], "open end (midnight)"))
    return out


def family_f2() -> list[Template]:
    """Day types."""
    T = []
    T.append(Template("T-F2-01", "F2", "My supervisor may see my location on working days, at any time.",
                      "Quản lý được xem vị trí của tôi vào ngày làm việc, bất kỳ giờ nào.", [P(WORK)]))
    T.append(Template("T-F2-02", "F2", "My supervisor may see my location on working days from 08:00 to 17:00.",
                      "Quản lý được xem vị trí của tôi vào ngày làm việc, từ 08:00 đến 17:00.",
                      [P(WORK & within("minute", "08:00", "17:00"))]))
    T.append(Template("T-F2-03", "F2", "My supervisor may see my location on working days but never on my days off.",
                      "Quản lý được xem vị trí của tôi vào ngày làm việc nhưng không bao giờ vào ngày nghỉ.",
                      [P(WORK)], "phrased with a prohibition"))
    T.append(Template("T-F2-04", "F2", "HR may see my location on days off between 10:00 and 16:00, never on working days.",
                      "Nhân sự được xem vị trí của tôi vào ngày nghỉ từ 10:00 đến 16:00, không bao giờ vào ngày làm việc.",
                      [P(OFF & within("minute", "10:00", "16:00"), ("hr",))]))
    T.append(Template("T-F2-05", "F2",
                      "My supervisor may see my location on working days 07:00-19:00 and on days off 09:00-12:00.",
                      "Quản lý được xem vị trí của tôi ngày làm việc 07:00–19:00 và ngày nghỉ 09:00–12:00.",
                      [P(WORK & within("minute", "07:00", "19:00")), P(OFF & within("minute", "09:00", "12:00"))]))
    T.append(Template("T-F2-06", "F2", "My supervisor may see my location only on days off.",
                      "Quản lý chỉ được xem vị trí của tôi vào ngày nghỉ.", [P(OFF)]))
    T.append(Template("T-F2-07", "F2",
                      "My supervisor may see my location on working days until and including 17:30.",
                      "Quản lý được xem vị trí của tôi vào ngày làm việc cho tới hết 17:30.",
                      [P(WORK & le("minute", hm("17:30")))], "from midnight, end inclusive"))
    T.append(Template("T-F2-08", "F2",
                      "On working days my supervisor may see my location after 12:00; on days off not at all.",
                      "Ngày làm việc quản lý được xem vị trí của tôi sau 12:00; ngày nghỉ thì không.",
                      [P(WORK & ge("minute", hm("12:00")))], "'after 12:00' = 12:00 or later (convention C3)"))
    T.append(Template("T-F2-09", "F2",
                      "Any role in my company may see my location on working days from 09:00 to 17:00.",
                      "Mọi vai trò trong công ty được xem vị trí của tôi ngày làm việc từ 09:00 đến 17:00.",
                      [P(WORK & within("minute", "09:00", "17:00"), None)]))
    T.append(Template("T-F2-10", "F2",
                      "My supervisor may see my location on working days, except between 00:00 and 06:00.",
                      "Quản lý được xem vị trí của tôi vào ngày làm việc, trừ khoảng 00:00 đến 06:00.",
                      [P(WORK & ge("minute", hm("06:00")))]))
    return T


def family_f3() -> list[Template]:
    """Exceptions (a base permission with carve-outs or add-ons)."""
    W = within
    T = [
        Template("T-F3-01", "F3", "My supervisor may see my location on working days 08:00-17:00, except during lunch 12:00-13:00.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00, trừ giờ ăn trưa 12:00–13:00.",
                 [P(WORK & W("minute", "08:00", "17:00")), F(W("minute", "12:00", "13:00"), SUP)]),
        Template("T-F3-02", "F3", "My supervisor may see my location on working days 08:00-17:00; on days off only when I am on call.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00; ngày nghỉ chỉ khi tôi đang trực.",
                 [P(WORK & W("minute", "08:00", "17:00")), P(OFF & ONCALL)]),
        Template("T-F3-03", "F3", "My supervisor may see my location whenever I am on call, and otherwise on working days 09:00-17:00.",
                 "Quản lý được xem vị trí bất cứ khi nào tôi trực; ngoài ra vào ngày làm việc 09:00–17:00.",
                 [P(ONCALL), P(WORK & W("minute", "09:00", "17:00"))]),
        Template("T-F3-04", "F3", "My supervisor may see my location on working days, but not before 07:00 or after 20:00 unless I am on call.",
                 "Quản lý được xem vị trí ngày làm việc, nhưng không trước 07:00 hoặc sau 20:00 trừ khi tôi trực.",
                 [P(WORK & (W("minute", "07:00", "20:00") | ONCALL))], "'after 20:00' = 20:00 or later (convention C3): 20:00 itself forbidden"),
        Template("T-F3-05", "F3", "My supervisor may see my location at any time, except on days off when I am not on call.",
                 "Quản lý được xem vị trí mọi lúc, trừ ngày nghỉ mà tôi không trực.",
                 [P(), F(OFF & ~ONCALL, SUP)]),
        Template("T-F3-06", "F3", "My supervisor may see my location on working days 08:00-18:00, except 17:00-18:00 on days I am not on call.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–18:00, trừ 17:00–18:00 vào ngày tôi không trực.",
                 [P(WORK & W("minute", "08:00", "18:00")), F(W("minute", "17:00", "18:00") & ~ONCALL, SUP)]),
        Template("T-F3-07", "F3", "Supervisor may see location on working days 08:00-17:00; on days off only when on call; never at home.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00; ngày nghỉ chỉ khi trực; không bao giờ khi tôi ở nhà.",
                 [P(WORK & W("minute", "08:00", "17:00")), P(OFF & ONCALL), F(HOME)], "spec 08 example"),
        Template("T-F3-08", "F3", "My supervisor may see my location on working days, except around midnight: before 00:30 and from 23:30 on.",
                 "Quản lý được xem vị trí ngày làm việc, trừ khoảng quanh nửa đêm: trước 00:30 và từ 23:30 trở đi.",
                 [P(WORK), F(lt("minute", hm("00:30")) | ge("minute", hm("23:30")), SUP)]),
        Template("T-F3-09", "F3", "HR may see my location on working days 09:00-17:00, and also on days off if I am on call, but only from 08:00 to 20:00.",
                 "Nhân sự được xem vị trí ngày làm việc 09:00–17:00, và ngày nghỉ khi tôi trực nhưng chỉ 08:00–20:00.",
                 [P(WORK & W("minute", "09:00", "17:00"), ("hr",)), P(OFF & ONCALL & W("minute", "08:00", "20:00"), ("hr",))]),
        Template("T-F3-10", "F3", "My supervisor may see my location on working days 08:00-17:00, except 10:00-10:15 and 15:00-15:15 (breaks).",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00, trừ giờ nghỉ 10:00–10:15 và 15:00–15:15.",
                 [P(WORK & W("minute", "08:00", "17:00")),
                  F(W("minute", "10:00", "10:15") | W("minute", "15:00", "15:15"), SUP)]),
    ]
    return T


def family_f4() -> list[Template]:
    """Sensor-derived conditions (atHome is estimated on the device)."""
    W = within
    return [
        Template("T-F4-01", "F4", "My supervisor may see my location at any time, except when I am at home.",
                 "Quản lý được xem vị trí của tôi mọi lúc, trừ khi tôi ở nhà.", [P(), F(HOME, SUP)]),
        Template("T-F4-02", "F4", "My supervisor may see my location on working days 08:00-17:00 when I am not at home.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00 khi tôi không ở nhà.",
                 [P(WORK & W("minute", "08:00", "17:00") & ~HOME)]),
        Template("T-F4-03", "F4", "My supervisor may see my location on working days; at home only if I am on call.",
                 "Quản lý được xem vị trí ngày làm việc; khi tôi ở nhà thì chỉ khi tôi đang trực.",
                 [P(WORK & (~HOME | ONCALL))]),
        Template("T-F4-04", "F4", "When I am away from home, my supervisor may see my location from 07:00 to 21:00 on any day.",
                 "Khi tôi không ở nhà, quản lý được xem vị trí từ 07:00 đến 21:00 mọi ngày.",
                 [P(~HOME & W("minute", "07:00", "21:00"))]),
        Template("T-F4-05", "F4", "HR may see my location only when I am on call and not at home.",
                 "Nhân sự chỉ được xem vị trí khi tôi đang trực và không ở nhà.", [P(ONCALL & ~HOME, ("hr",))]),
        Template("T-F4-06", "F4", "My supervisor may see my location on working days; between 12:00 and 13:00 only if I am not at home.",
                 "Quản lý được xem vị trí ngày làm việc; từ 12:00 đến 13:00 thì chỉ khi tôi không ở nhà.",
                 [P(WORK & (~W("minute", "12:00", "13:00") | ~HOME))]),
        Template("T-F4-07", "F4", "My supervisor may see my location on days off when I am out of the house, 10:00-18:00.",
                 "Quản lý được xem vị trí ngày nghỉ khi tôi ra khỏi nhà, 10:00–18:00.",
                 [P(OFF & ~HOME & W("minute", "10:00", "18:00"))]),
        Template("T-F4-08", "F4", "My supervisor may see my location at any time while I am not at home, and never while I am at home.",
                 "Quản lý được xem vị trí mọi lúc khi tôi không ở nhà, và không bao giờ khi tôi ở nhà.",
                 [P(~HOME)]),
        Template("T-F4-09", "F4", "My supervisor may see my location on working days 08:00-17:00, and outside those hours only when I am away from home and on call.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00; ngoài giờ đó chỉ khi tôi không ở nhà và đang trực.",
                 [P(WORK & W("minute", "08:00", "17:00")), P(~HOME & ONCALL)]),
        Template("T-F4-10", "F4", "Customers may see my location on working days 09:00-17:00 while I am not at home.",
                 "Khách hàng được xem vị trí ngày làm việc 09:00–17:00 khi tôi không ở nhà.",
                 [P(WORK & W("minute", "09:00", "17:00") & ~HOME, ("customer",))]),
    ]


def family_f5() -> list[Template]:
    """Mandatory forbids that override every permission (forbid with any principal)."""
    W = within
    return [
        Template("T-F5-01", "F5", "My supervisor may see my location on working days. No one may ever see it while I am at home, even when I am on call.",
                 "Quản lý được xem vị trí ngày làm việc. Không ai được xem khi tôi ở nhà, kể cả khi đang trực.",
                 [P(WORK), F(HOME)]),
        Template("T-F5-02", "F5", "Supervisor and HR may see my location at any time; no one may see it between 22:00 and 06:00.",
                 "Quản lý và nhân sự được xem vị trí mọi lúc; không ai được xem từ 22:00 đến 06:00.",
                 [P(None, ("supervisor", "hr")), F(W("minute", "22:00", "06:00"))]),
        Template("T-F5-03", "F5", "My supervisor may see my location when I am on call. Customers may never see my location.",
                 "Quản lý được xem vị trí khi tôi trực. Khách hàng không bao giờ được xem vị trí của tôi.",
                 [P(ONCALL), F(None, ("customer",))]),
        Template("T-F5-04", "F5", "Anyone in the company may see my location on working days 08:00-17:00, but never on days off.",
                 "Bất kỳ ai trong công ty được xem vị trí ngày làm việc 08:00–17:00, nhưng không bao giờ vào ngày nghỉ.",
                 [P(WORK & W("minute", "08:00", "17:00"), None), F(OFF)]),
        Template("T-F5-05", "F5", "My supervisor may see my location at any time. Nobody may see where I was at home or during lunch (12:00-13:00).",
                 "Quản lý được xem vị trí mọi lúc. Không ai được xem khi tôi ở nhà hoặc giờ ăn trưa (12:00–13:00).",
                 [P(), F(HOME | W("minute", "12:00", "13:00"))]),
        Template("T-F5-06", "F5", "HR may see my location on working days. HR must never see my location when I am not on call on days off, nor at home.",
                 "Nhân sự được xem vị trí ngày làm việc. Nhân sự không bao giờ được xem khi tôi ở nhà, hoặc vào ngày nghỉ mà tôi không trực.",
                 [P(WORK, ("hr",)), F(HOME | (OFF & ~ONCALL), ("hr",))]),
        Template("T-F5-07", "F5", "My supervisor may see my location on working days and when I am on call; no one may see records made before 06:00.",
                 "Quản lý được xem vị trí ngày làm việc và khi tôi trực; không ai được xem bản ghi tạo trước 06:00.",
                 [P(WORK), P(ONCALL), F(lt("minute", hm("06:00")))]),
        Template("T-F5-08", "F5", "Supervisor and customers may see my location on working days 08:00-18:00; no one may ever see it at home.",
                 "Quản lý và khách hàng được xem vị trí ngày làm việc 08:00–18:00; không ai được xem khi tôi ở nhà.",
                 [P(WORK & W("minute", "08:00", "18:00"), ("supervisor", "customer")), F(HOME)]),
        Template("T-F5-09", "F5", "Everyone may see my location when I am on call; no one may see it after 21:00, on call or not.",
                 "Mọi người được xem vị trí khi tôi trực; không ai được xem sau 21:00, dù có trực hay không.",
                 [P(ONCALL, None), F(ge("minute", hm("21:00")))], "'after 21:00' = 21:00 or later (convention C3)"),
        Template("T-F5-10", "F5", "My supervisor may see my location on days off when I am on call; nobody may see it on days off while I am at home.",
                 "Quản lý được xem vị trí ngày nghỉ khi tôi trực; không ai được xem ngày nghỉ khi tôi ở nhà.",
                 [P(OFF & ONCALL), F(OFF & HOME)]),
    ]


def family_f6() -> list[Template]:
    """Consumer roles with different rights."""
    W = within
    return [
        Template("T-F6-01", "F6", "My supervisor may see my location on working days 08:00-17:00; HR only on working days 09:00-12:00.",
                 "Quản lý được xem vị trí ngày làm việc 08:00–17:00; nhân sự chỉ ngày làm việc 09:00–12:00.",
                 [P(WORK & W("minute", "08:00", "17:00")), P(WORK & W("minute", "09:00", "12:00"), ("hr",))]),
        Template("T-F6-02", "F6", "Customers may see my location only while I am on call; my supervisor on working days.",
                 "Khách hàng chỉ được xem vị trí khi tôi trực; quản lý được xem vào ngày làm việc.",
                 [P(ONCALL, ("customer",)), P(WORK)]),
        Template("T-F6-03", "F6", "Only HR may see my location, and only on working days.",
                 "Chỉ nhân sự được xem vị trí của tôi, và chỉ vào ngày làm việc.", [P(WORK, ("hr",))]),
        Template("T-F6-04", "F6", "My supervisor and HR may see my location on working days 08:00-17:00; customers never.",
                 "Quản lý và nhân sự được xem vị trí ngày làm việc 08:00–17:00; khách hàng thì không bao giờ.",
                 [P(WORK & W("minute", "08:00", "17:00"), ("supervisor", "hr"))]),
        Template("T-F6-05", "F6", "Customers may see my location on working days 10:00-16:00; my supervisor at any time on working days.",
                 "Khách hàng được xem vị trí ngày làm việc 10:00–16:00; quản lý được xem bất kỳ lúc nào ngày làm việc.",
                 [P(WORK & W("minute", "10:00", "16:00"), ("customer",)), P(WORK)]),
        Template("T-F6-06", "F6", "My supervisor may see my location when I am on call; HR when I am on call on days off.",
                 "Quản lý được xem vị trí khi tôi trực; nhân sự khi tôi trực vào ngày nghỉ.",
                 [P(ONCALL), P(ONCALL & OFF, ("hr",))]),
        Template("T-F6-07", "F6", "Everyone except customers may see my location on working days.",
                 "Mọi người trừ khách hàng được xem vị trí của tôi vào ngày làm việc.",
                 [P(WORK, ("supervisor", "hr"))], "roles of the schema: supervisor, customer, hr"),
        Template("T-F6-08", "F6", "My supervisor may see my location on working days 07:00-19:00; customers on the same days 09:00-17:00 only if I am not at home.",
                 "Quản lý được xem vị trí ngày làm việc 07:00–19:00; khách hàng cùng ngày 09:00–17:00 và chỉ khi tôi không ở nhà.",
                 [P(WORK & W("minute", "07:00", "19:00")), P(WORK & W("minute", "09:00", "17:00") & ~HOME, ("customer",))]),
        Template("T-F6-09", "F6", "HR may see my location at any time; my supervisor only on working days 08:00-17:00.",
                 "Nhân sự được xem vị trí mọi lúc; quản lý chỉ ngày làm việc 08:00–17:00.",
                 [P(None, ("hr",)), P(WORK & W("minute", "08:00", "17:00"))]),
        Template("T-F6-10", "F6", "My supervisor may see my location on working days; customers never when I am at home; customers otherwise only when I am on call.",
                 "Quản lý được xem vị trí ngày làm việc; khách hàng không bao giờ khi tôi ở nhà, ngoài ra chỉ khi tôi trực.",
                 [P(WORK), P(ONCALL & ~HOME, ("customer",))]),
    ]


def family_f7() -> list[Template]:
    """Binding time: conditions on when the record was made (minute) vs when it is viewed (accessMinute)."""
    W = within
    return [
        Template("T-F7-01", "F7", "My supervisor may look at my location history only while they are at work themselves, 08:00-17:00 (viewing time); any record.",
                 "Quản lý chỉ được xem lịch sử vị trí của tôi trong lúc họ đang làm việc, 08:00–17:00 (giờ xem); bản ghi nào cũng được.",
                 [P(W("accessMinute", "08:00", "17:00"))]),
        Template("T-F7-02", "F7", "My supervisor may see records made on working days 08:00-17:00, at any viewing time.",
                 "Quản lý được xem bản ghi tạo vào ngày làm việc 08:00–17:00, xem lúc nào cũng được.",
                 [P(WORK & W("minute", "08:00", "17:00"))], "control: record time only"),
        Template("T-F7-03", "F7", "My supervisor may see records made during 08:00-17:00, and only when viewing during 08:00-17:00.",
                 "Quản lý được xem bản ghi tạo trong 08:00–17:00, và chỉ khi xem trong 08:00–17:00.",
                 [P(W("minute", "08:00", "17:00") & W("accessMinute", "08:00", "17:00"))]),
        Template("T-F7-04", "F7", "No one may look at my location after 18:00 (viewing time); before that my supervisor may see working-day records.",
                 "Không ai được xem vị trí của tôi sau 18:00 (giờ xem); trước đó quản lý được xem bản ghi ngày làm việc.",
                 [P(WORK), F(ge("accessMinute", hm("18:00")))]),
        Template("T-F7-05", "F7", "HR may review my location only in the morning, 09:00-12:00 viewing time, and only records from working days.",
                 "Nhân sự chỉ được xem lại vị trí vào buổi sáng, giờ xem 09:00–12:00, và chỉ bản ghi ngày làm việc.",
                 [P(WORK & W("accessMinute", "09:00", "12:00"), ("hr",))]),
        Template("T-F7-06", "F7", "My supervisor may see where I was during lunch (12:00-13:00) only if they look after 13:00. Records from other times may be seen at any time.",
                 "Quản lý chỉ được xem tôi ở đâu giờ ăn trưa (12:00–13:00) nếu họ xem sau 13:00. Bản ghi giờ khác thì xem lúc nào cũng được.",
                 [P(~W("minute", "12:00", "13:00") | ge("accessMinute", hm("13:00")))], "'after 13:00' = 13:00 or later (convention C3)"),
        Template("T-F7-07", "F7", "My supervisor may see records made at night (22:00-06:00) only while viewing during the night as well. Records made during the day may not be seen.",
                 "Quản lý chỉ được xem bản ghi tạo ban đêm (22:00–06:00) khi xem cũng vào ban đêm. Bản ghi ban ngày thì không được xem.",
                 [P(W("minute", "22:00", "06:00") & W("accessMinute", "22:00", "06:00"))]),
        Template("T-F7-08", "F7", "My supervisor may see records from working days when viewing between 07:00 and 19:00, and never records made while I was at home.",
                 "Quản lý được xem bản ghi ngày làm việc khi xem trong 07:00–19:00, và không bao giờ xem bản ghi lúc tôi ở nhà.",
                 [P(WORK & W("accessMinute", "07:00", "19:00")), F(HOME, SUP)]),
        Template("T-F7-09", "F7", "My supervisor may see records made between 08:00 and 17:00; viewing them is allowed only before 20:00.",
                 "Quản lý được xem bản ghi tạo từ 08:00 đến 17:00; chỉ được xem trước 20:00.",
                 [P(W("minute", "08:00", "17:00") & lt("accessMinute", hm("20:00")))]),
        Template("T-F7-10", "F7", "Customers may see my location only at the moment they ask during 09:00-17:00 viewing time, and only records from the same hours.",
                 "Khách hàng chỉ được xem vị trí khi họ hỏi trong giờ xem 09:00–17:00, và chỉ bản ghi trong cùng khung giờ đó.",
                 [P(W("minute", "09:00", "17:00") & W("accessMinute", "09:00", "17:00"), ("customer",))]),
    ]


def _amb(id_, en, vi, readings):
    """F8: the card is ambiguous; `rules` of the template = reading A (default for few-shot only)."""
    interp = [{"id": f"{id_}-{chr(65 + i)}", "reading_en": r[0], "reading_vi": r[1], "rules": r[2]}
              for i, r in enumerate(readings)]
    return Template(id_, "F8", en, vi, list(readings[0][2]), "ambiguous: one gold per interpretation", interp)


def family_f8() -> list[Template]:
    W = within
    return [
        _amb("T-F8-01", "My supervisor may see my location until 5 on working days, starting at 8.",
             "Quản lý được xem vị trí ngày làm việc từ 8 giờ cho tới 5 giờ.",
             [("08:00 to 17:00, 17:00 excluded", "08:00 đến trước 17:00", [P(WORK & W("minute", "08:00", "17:00"))]),
              ("08:00 to 17:00, 17:00 included", "08:00 đến hết 17:00", [P(WORK & W("minute", "08:00", "17:00", True))]),
              ("08:00 to 17:59 (until the hour of 5 is over)", "08:00 đến hết giờ 17 (17:59)",
               [P(WORK & W("minute", "08:00", "18:00"))])]),
        _amb("T-F8-02", "My supervisor may see my location during the day.", "Quản lý được xem vị trí của tôi vào ban ngày.",
             [("06:00-18:00", "06:00–18:00", [P(W("minute", "06:00", "18:00"))]),
              ("working hours 08:00-17:00", "giờ hành chính 08:00–17:00", [P(W("minute", "08:00", "17:00"))])]),
        _amb("T-F8-03", "My supervisor may see my location in the evening, but not when I am at home.",
             "Quản lý được xem vị trí buổi tối, nhưng không khi tôi ở nhà.",
             [("18:00-22:00", "18:00–22:00", [P(W("minute", "18:00", "22:00") & ~HOME)]),
              ("17:00-23:00", "17:00–23:00", [P(W("minute", "17:00", "23:00") & ~HOME)])]),
        _amb("T-F8-04", "HR may see my location on weekdays.", "Nhân sự được xem vị trí của tôi vào ngày thường.",
             [("working days (dayType = work)", "ngày làm việc", [P(WORK, ("hr",))]),
              ("any day except days off, but only office hours 08:00-17:00", "ngày làm việc, chỉ giờ hành chính",
               [P(WORK & W("minute", "08:00", "17:00"), ("hr",))])]),
        _amb("T-F8-05", "My supervisor may see my location while I am working.", "Quản lý được xem vị trí khi tôi đang làm việc.",
             [("working days, any hour", "ngày làm việc, giờ nào cũng được", [P(WORK)]),
              ("working days 08:00-17:00", "ngày làm việc 08:00–17:00", [P(WORK & W("minute", "08:00", "17:00"))]),
              ("working days 08:00-17:00 or whenever on call", "ngày làm việc 08:00–17:00 hoặc khi đang trực",
               [P(WORK & W("minute", "08:00", "17:00")), P(ONCALL)])]),
        _amb("T-F8-06", "My supervisor can check my location outside work hours only when I am on call.",
             "Quản lý chỉ được xem vị trí ngoài giờ làm khi tôi trực.",
             [("in hours (08:00-17:00 work days) always, outside only on call", "trong giờ thì luôn được; ngoài giờ chỉ khi trực",
               [P(WORK & W("minute", "08:00", "17:00")), P(ONCALL)]),
              ("only outside hours, and only on call (in hours not mentioned: denied)", "chỉ ngoài giờ và khi trực",
               [P(~(WORK & W("minute", "08:00", "17:00")) & ONCALL)])]),
        _amb("T-F8-07", "My supervisor may look at my location in the morning.", "Quản lý được xem vị trí của tôi vào buổi sáng.",
             [("records made 06:00-12:00", "bản ghi tạo 06:00–12:00", [P(W("minute", "06:00", "12:00"))]),
              ("viewing in the morning 06:00-12:00, any record", "xem vào buổi sáng 06:00–12:00, bản ghi nào cũng được",
               [P(W("accessMinute", "06:00", "12:00"))])]),
        _amb("T-F8-08", "Nobody but my supervisor may see my location on working days.",
             "Ngoài quản lý, không ai được xem vị trí của tôi vào ngày làm việc.",
             [("supervisor may see on working days", "quản lý được xem ngày làm việc", [P(WORK)]),
              ("supervisor may see at any time; others never on working days", "quản lý được xem mọi lúc; người khác không được xem ngày làm việc",
               [P()])]),
        _amb("T-F8-09", "My supervisor may see my location until noon, except at home.", "Quản lý được xem vị trí cho tới trưa, trừ khi ở nhà.",
             [("before 12:00", "trước 12:00", [P(lt("minute", hm("12:00")) & ~HOME)]),
              ("until and including 12:00", "tới hết 12:00", [P(le("minute", hm("12:00")) & ~HOME)]),
              ("until 13:00 (end of lunch)", "tới 13:00 (hết giờ trưa)", [P(lt("minute", hm("13:00")) & ~HOME)])]),
        _amb("T-F8-10", "On days off my supervisor may see my location only if I am on call or out.",
             "Ngày nghỉ quản lý chỉ được xem vị trí khi tôi trực hoặc ra ngoài.",
             [("days off: on call or not at home; working days: not mentioned, denied",
               "ngày nghỉ: khi trực hoặc không ở nhà; ngày làm việc không nói tới nên không được",
               [P(OFF & (ONCALL | ~HOME))]),
              ("days off: on call or not at home; working days: always", "ngày nghỉ như trên; ngày làm việc luôn được",
               [P(OFF & (ONCALL | ~HOME)), P(WORK)])]),
    ]


def all_templates() -> list[Template]:
    out = []
    for fam in (family_f1, family_f2, family_f3, family_f4, family_f5, family_f6, family_f7, family_f8):
        ts = fam()
        assert len(ts) == 10, (fam.__name__, len(ts))
        for i, t in enumerate(ts):
            t.split = SPLIT_BY_INDEX.get(i, "test")
        out += ts
    ids = [t.id for t in out]
    assert len(ids) == len(set(ids))
    return out


# ------------------------------------------------------------------------------------------ probes
def cut_points(t: Template, attr: str) -> list[int]:
    pts = set()

    def walk(c):
        if c is None:
            return
        if c.op in ("and", "or", "not"):
            for x in c.args:
                walk(x)
        elif c.op == "cmp" and c.args[0] == attr:
            pts.add(c.args[2])
    for r in t.all_rules():
        walk(r.when)
    return sorted(pts)


def probes(t: Template, n: int = 200, seed: int = 0) -> list[dict]:
    """n situations per template, deterministic. A large pool (every boundary +-1 minute of record and viewing
    time crossed with role, day type, on call, at home; plus random situations, biased to the roles the card
    names) is split by the DRAFT decision, and the probes are drawn balanced from both sides (boundary situations
    first), so kappa is not dominated by one outcome. For F8, situations where the readings disagree come first.
    Annotators never see the draft decision."""
    rng = random.Random(f"{seed}/{t.id}")
    named = sorted({r for x in t.all_rules() if x.roles for r in x.roles}) or list(ROLES)
    mins = sorted({m for p in cut_points(t, "minute") for m in (p - 1, p, p + 1) if 0 <= m <= 1439})
    acc = sorted({m for p in cut_points(t, "accessMinute") for m in (p - 1, p, p + 1) if 0 <= m <= 1439})

    def rand_world():
        return {"role": rng.choice(named) if rng.random() < 0.75 else rng.choice(ROLES),
                "dayType": rng.choice(["work", "off"]), "minute": rng.randrange(1440),
                "onCall": rng.random() < 0.4, "atHome": rng.random() < 0.4, "accessMinute": rng.randrange(1440)}

    boundary = []
    for m in mins or [None]:
        for a in acc or [None]:
            for role, day, oc, home in itertools.product(ROLES, ("work", "off"), (False, True), (False, True)):
                w = rand_world()
                w.update({"role": role, "dayType": day, "onCall": oc, "atHome": home})
                if m is not None:
                    w["minute"] = m
                if a is not None:
                    w["accessMinute"] = a
                boundary.append(w)
    rng.shuffle(boundary)
    randoms = [rand_world() for _ in range(6000)]
    readings = [i["rules"] for i in t.interpretations]
    out, seen = [], set()

    def add(w):
        k = tuple(sorted(w.items()))
        if k not in seen and len(out) < n:
            seen.add(k)
            out.append(w)
    if readings:                                   # F8: where the readings disagree
        dis = [w for w in boundary + randoms if len({decide(r, w) for r in readings}) > 1]
        for w in dis[: n // 3]:
            add(w)
    # boundaries: round-robin over the boundary (minute, accessMinute) pairs, the card's roles and away-from-home
    # first, so every boundary minute is probed at least once for the situations the card is about
    groups: dict = {}
    for w in boundary:
        groups.setdefault((w["minute"] if mins else None, w["accessMinute"] if acc else None), []).append(w)
    for g in groups.values():
        g.sort(key=lambda w: (w["role"] not in named, w["atHome"], rng.random()))
    k = 0
    while len(out) < (n * 45) // 100 and any(k < len(g) for g in groups.values()):
        for g in groups.values():
            if k < len(g) and len(out) < (n * 45) // 100:
                add(g[k])
        k += 1
    # the rest: random situations, balanced between the two draft outcomes
    yes = [w for w in randoms if decide(t.rules, w)]
    no = [w for w in randoms if not decide(t.rules, w)]
    iy = ino = 0
    while len(out) < n and (iy < len(yes) or ino < len(no)):
        n_yes = sum(decide(t.rules, w) for w in out)
        if (n_yes < n // 2 and iy < len(yes)) or ino >= len(no):
            add(yes[iy])
            iy += 1
        else:
            add(no[ino])
            ino += 1
    while len(out) < n:
        add(rand_world())
    rng.shuffle(out)
    for i, w in enumerate(out):
        w["probe"] = f"{t.id}/p{i:03d}"
    return out


# ------------------------------------------------------------------------------------------ write and check
def _yaml_dump(d: dict) -> str:
    import yaml

    class D(yaml.SafeDumper):
        pass

    def s(dumper, v):
        return dumper.represent_scalar("tag:yaml.org,2002:str", v, style="|" if "\n" in v else None)
    D.add_representer(str, s)
    return yaml.dump(d, Dumper=D, sort_keys=False, allow_unicode=True, width=120)


def write(out: Path, n_probes: int = 200) -> dict:

    (out / "templates").mkdir(parents=True, exist_ok=True)
    (out / "probes").mkdir(parents=True, exist_ok=True)
    ts = all_templates()
    for t in ts:
        d = {"id": t.id, "family": t.family, "split": t.split, "provisional": True, "card_en": t.card_en,
             "card_vi": t.card_vi, "attributes_needed": t.attributes(), "notes": t.notes, "cedar": t.cedar(),
             "semantics": [{"effect": r.effect, "roles": list(r.roles) if r.roles else None, "when": to_json(r.when)}
                           for r in t.rules]}
        if t.interpretations:
            d["interpretations"] = [{"id": i["id"], "reading_en": i["reading_en"], "reading_vi": i["reading_vi"],
                                     "cedar": t.cedar(i["rules"])} for i in t.interpretations]
        (out / "templates" / f"{t.id}.yaml").write_text(
            "# DRAFT gold by the authors; final gold = annotators' adjudicated decisions (bench/rq5/README.md)\n"
            + _yaml_dump(d), encoding="utf-8")
        ps = probes(t, n_probes)
        with (out / "probes" / f"{t.id}.jsonl").open("w", encoding="utf-8") as f:
            for w in ps:
                row = {**w, "draft_gold": decide(t.rules, w)}
                for i in t.interpretations:
                    row[f"draft_{i['id']}"] = decide(i["rules"], w)
                f.write(json.dumps(row) + "\n")
    stats = {"n_templates": len(ts), "by_family": {f: sum(t.family == f for t in ts) for f in sorted({t.family for t in ts})},
             "by_split": {s: sum(t.split == s for t in ts) for s in ("train", "dev", "test")},
             "f8_interpretations": sum(len(t.interpretations) for t in ts), "probes_per_template": n_probes}
    (out / "templates_stats.json").write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")
    return stats


def check(out: Path, schema_path: str = "schema/attributes.yaml") -> list[str]:
    """Differential test: M10 (cedarpy) decision == Python semantics on every probe, for gold and F8 readings."""
    from cpsedge.compiler import compile_cedar
    from cpsedge.compiler.kleene import classical
    from cpsedge.contracts import load_attributes

    schema = load_attributes(schema_path)
    bad = []
    for t in all_templates():
        sets = [("gold", t.rules)] + [(i["id"], i["rules"]) for i in t.interpretations]
        for name, rules in sets:
            try:
                ir = compile_cedar(t.cedar(rules), schema)
            except Exception as e:  # noqa: BLE001
                bad.append(f"{t.id} {name}: compile error {e}")
                continue
            for w in probes(t, 200):
                world = {k: v for k, v in w.items() if k != "probe"}
                if classical(ir, world) != decide(rules, world):
                    bad.append(f"{t.id} {name}: differs on {world}")
                    break
    return bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.bench.rq5_templates")
    ap.add_argument("--out", default="bench/rq5")
    ap.add_argument("--probes", type=int, default=200)
    ap.add_argument("--check", action="store_true", help="differential test against M10 (needs cedarpy)")
    a = ap.parse_args(argv)
    stats = write(Path(a.out), a.probes)
    print(json.dumps(stats))
    if a.check:
        bad = check(Path(a.out))
        print("differential test:", "OK (every gold and every F8 reading)" if not bad else f"{len(bad)} FAILED")
        for b in bad[:20]:
            print("  ", b)
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
