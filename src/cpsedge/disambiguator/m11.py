"""M11 disambiguator: equivalence classes, distinguishing situations, probes, end states (spec 05 §M11,
Supplement Algorithm S2).

    result = disambiguate(cands, owner, strategy="pairwise", p=2, R=1, budget=8, regenerate=fn)

Candidates are compared on a FINITE GRID that is exact for the supported fragment: every attribute is discrete
except `minute` and `accessMinute`, which only occur in comparisons with constants; a policy is constant between
consecutive constants, so the points {0, 1439} U {c-1, c, c+1 : c a constant of any candidate} meet every region
of every candidate. Equality of decisions on this grid is therefore exactly logical equivalence (what the spec does
with `Solver().check(K, Xor(phi_i, phi_j))`; K is the attribute domains here). The same grid is the situation grid
of the information-gain strategy (spec step 3).

Algorithm:
  1. classes = candidates grouped by their decision vector on the grid; mass = number of candidates.
  2. while more than one class is alive and the budget allows: ask one situation that separates alive classes
       pairwise : the two largest alive classes, the most readable situation where they differ
       infogain : the situation minimising sum_y mass_y^2 / mass over the alive classes (ties: readability)
     the owner answers yes / no / unknown; every alive class that decides otherwise is eliminated.
     2 unknowns -> ABSTAIN; every class eliminated -> REGENERATE (consensus error).
  3. one class left: p probes over its atoms (probe_situations, v2): the permit side of every boundary first
     (numeric constants, then atHome / role / dayType / onCall), then one situation per exception, then the
     deny sides. A probe answer that contradicts the class -> REGENERATE; all agree -> ACCEPT.
  4. REGENERATE: the labelled situations go back to M9 as constraints (callback), at most R times; new candidates
     inconsistent with an earlier answer are dropped at once. Out of regenerations or budget -> ABSTAIN
     (the caller keeps the previous version; a new flow denies everything).
"""
from __future__ import annotations

import itertools
import random
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional, Protocol, Sequence

ROLES = ("supervisor", "customer", "hr")
ROLE_VI = {"supervisor": "quản lý", "customer": "khách hàng", "hr": "nhân sự"}
DEFAULT_ACCESS = 600            # viewing time shown when no candidate looks at it (10:00)


class Policy(Protocol):
    def decide(self, w: dict) -> bool: ...
    def constants(self, attr: str) -> set: ...


@dataclass
class IRPolicy:
    """A compiled candidate (production path)."""
    ir: object
    cedar: str = ""

    def decide(self, w: dict) -> bool:
        from cpsedge.compiler.kleene import classical
        return classical(self.ir, w)

    def constants(self, attr: str) -> set:
        from cpsedge.compiler.ir import int_comparisons
        out = set()
        for r in self.ir.rules:
            out |= {int(c) for _, c in int_comparisons(r.target, attr) + int_comparisons(r.cond, attr)}
        return out

    def permit_part(self) -> "IRPolicy":
        """The policy without its forbids (to find situations where an exception does work)."""
        from cpsedge.compiler.ir import PolicyIR
        return IRPolicy(PolicyIR(tuple(r for r in self.ir.rules if r.effect == "permit")))


@dataclass
class Cand:
    index: int
    policy: Policy
    cedar: str = ""


@dataclass
class QA:
    kind: str                     # distinguish | probe
    situation: dict
    text: str
    answer: str                   # yes | no | unknown
    eliminated: list = field(default_factory=list)
    expected: Optional[bool] = None


@dataclass
class AuthoringResult:
    statement_id: str
    state: str                    # ACCEPT | REGENERATE (internal) | ABSTAIN
    accepted_cedar: Optional[str]
    accepted_index: Optional[int]
    classes_initial: int
    questions: int
    probes: int
    regenerations: int
    reason: str = ""
    qa_log: list = field(default_factory=list)

    def to_json(self) -> dict:
        d = asdict(self)
        d["qa_log"] = [asdict(q) if isinstance(q, QA) else q for q in self.qa_log]
        return d


# ------------------------------------------------------------------------------------------ grid and classes
def points(consts: set) -> list[int]:
    pts = {0, 1439}
    for c in consts:
        pts |= {c - 1, c, c + 1}
    return sorted(p for p in pts if 0 <= p <= 1439)


def grid(policies: Sequence[Policy]) -> list[dict]:
    mc = set().union(*(p.constants("minute") for p in policies)) if policies else set()
    ac = set().union(*(p.constants("accessMinute") for p in policies)) if policies else set()
    mins = points(mc)
    accs = points(ac) if ac else [DEFAULT_ACCESS]
    return [{"role": r, "dayType": d, "onCall": oc, "atHome": h, "minute": m, "accessMinute": a}
            for r, d, oc, h, m, a in itertools.product(ROLES, ("work", "off"), (False, True), (False, True), mins, accs)]


def readability(w: dict, consts: set, aconsts: set) -> tuple:
    """Lower is easier to read: constants of the policies, round times, the usual case first."""
    def tm(m, cs):
        return 0 if m in cs else (1 if m % 30 == 0 else 2)
    return (tm(w["minute"], consts) + (tm(w["accessMinute"], aconsts) if aconsts else 0),
            w["role"] != "supervisor", w["atHome"], w["onCall"], w["dayType"] != "work", w["minute"])


def classes_of(cands: Sequence[Cand], G: list[dict]) -> list[list[Cand]]:
    by: dict = {}
    for c in cands:
        by.setdefault(tuple(c.policy.decide(w) for w in G), []).append(c)
    return sorted(by.values(), key=lambda cl: (-len(cl), cl[0].index))


# ------------------------------------------------------------------------------------------ text
def hhmm(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


def situation_text(w: dict, show_access: bool, lang: str = "vi") -> str:
    if lang == "en":
        s = (f"{'Working day' if w['dayType'] == 'work' else 'Day off'}, record made at {hhmm(w['minute'])}, "
             f"{'on call' if w['onCall'] else 'not on call'}, {'at home' if w['atHome'] else 'not at home'}")
        if show_access:
            s += f", viewed at {hhmm(w['accessMinute'])}"
        return s + f": may your {w['role']} see this location record?"
    s = (f"{'Ngày làm việc' if w['dayType'] == 'work' else 'Ngày nghỉ'}, bản ghi lúc {hhmm(w['minute'])}, "
         f"{'đang trực' if w['onCall'] else 'không trực'}, {'đang ở nhà' if w['atHome'] else 'không ở nhà'}")
    if show_access:
        s += f", xem lúc {hhmm(w['accessMinute'])}"
    return s + f": {ROLE_VI[w['role']]} có được xem bản ghi vị trí này không?"


# ------------------------------------------------------------------------------------------ owner
class Owner(Protocol):
    def answer(self, situation: dict) -> str: ...


@dataclass
class SimulatedOwner:
    """Answers from the gold (or the assigned F8 reading); flips with eta, 'unknown' with delta (spec 07 §7.3)."""
    gold: Policy
    eta: float = 0.0
    delta: float = 0.0
    seed: str = "0"
    asked: int = 0

    def answer(self, situation: dict) -> str:
        rng = random.Random(f"{self.seed}/{self.asked}")
        self.asked += 1
        if rng.random() < self.delta:
            return "unknown"
        v = self.gold.decide(situation)
        if rng.random() < self.eta:
            v = not v
        return "yes" if v else "no"


# ------------------------------------------------------------------------------------------ choosing situations
def pick_pairwise(alive: list[list[Cand]], G: list[dict], consts, aconsts) -> Optional[dict]:
    a, b = alive[0][0].policy, alive[1][0].policy
    diff = [w for w in G if a.decide(w) != b.decide(w)]
    return min(diff, key=lambda w: readability(w, consts, aconsts)) if diff else None


def pick_infogain(alive: list[list[Cand]], G: list[dict], consts, aconsts) -> Optional[dict]:
    mass = sum(len(c) for c in alive)
    best, best_key = None, None
    for w in G:
        yes = sum(len(c) for c in alive if c[0].policy.decide(w))
        no = mass - yes
        if yes == 0 or no == 0:
            continue
        key = ((yes * yes + no * no) / mass, readability(w, consts, aconsts))
        if best_key is None or key < best_key:
            best, best_key = w, key
    return best


BOOL_ATOMS = ("atHome", "role", "dayType", "onCall")     # protected attribute first
FLIP = {"atHome": lambda v: not v, "onCall": lambda v: not v, "dayType": lambda v: "off" if v == "work" else "work"}


def probe_situations(cls: list[Cand], G: list[dict], consts, aconsts) -> list[tuple[dict, str]]:
    """Probe situations for the surviving class (v2, security first).

    Every atom the class's decision depends on is a boundary: a numeric constant (the decision flips between
    c and c-1 or c+1) or a discrete attribute (atHome, role, dayType, onCall: the decision flips when only that
    attribute changes). For each boundary we take the most readable pair (permit side, deny side).
    Order: the PERMIT side of every numeric boundary (minute then accessMinute, constants descending), the
    permit side of every discrete boundary, one situation per exception (a forbid overriding a permit), then
    the deny sides. Permit sides come first because an accepted over-permissive policy is the harm H5 is about:
    a candidate that grants too much is wrong somewhere it says yes. Duplicates are dropped."""
    p = cls[0].policy
    first, second = [], []
    key = lambda w: readability(w, consts, aconsts)  # noqa: E731
    for attr in ("minute", "accessMinute"):
        for c in sorted(p.constants(attr), reverse=True):
            got = None
            for w in sorted(G, key=key):
                for other in (c - 1, c + 1):
                    if not (0 <= other <= 1439):
                        continue
                    a, b = dict(w, **{attr: c}), dict(w, **{attr: other})
                    if p.decide(a) != p.decide(b):
                        got = (a, b) if p.decide(a) else (b, a)
                        break
                if got:
                    break
            if got:
                first.append((got[0], f"{attr}={c}"))
                second.append((got[1], f"{attr}={c}'"))
    for attr in BOOL_ATOMS:
        got = None
        for w in sorted((w for w in G if p.decide(w)), key=key):
            alts = [dict(w, role=r) for r in ROLES if r != w["role"]] if attr == "role" else [dict(w, **{attr: FLIP[attr](w[attr])})]
            for b in alts:
                if not p.decide(b):
                    got = (w, b)
                    break
            if got:
                break
        if got:
            first.append((got[0], attr))
            second.append((got[1], attr + "'"))
    exc = []
    if hasattr(p, "permit_part"):
        pp = p.permit_part()
        hit = [w for w in G if pp.decide(w) and not p.decide(w)]
        if hit:
            exc.append((min(hit, key=key), "exception"))
    out, seen = [], set()
    for w, tag in first + exc + second:
        k = tuple(sorted(w.items()))
        if k not in seen:
            seen.add(k)
            out.append((w, tag))
    return out


# ------------------------------------------------------------------------------------------ main loop
def disambiguate(cands: Sequence[Cand], owner: Owner, *, strategy: str = "pairwise", p: int = 2, R: int = 1,
                 budget: int = 8, statement_id: str = "",
                 regenerate: Optional[Callable[[list], Sequence[Cand]]] = None, lang: str = "vi") -> AuthoringResult:
    qa: list[QA] = []
    unknowns = 0
    regens = 0
    pool = list(cands)
    classes_initial = None
    questions = probes = 0

    def consistent(c: Cand) -> bool:
        return all(q.answer == "unknown" or c.policy.decide(q.situation) == (q.answer == "yes") for q in qa)

    while True:
        pool = [c for c in pool if consistent(c)]
        if not pool:
            state = "REGENERATE"
        else:
            G = grid([c.policy for c in pool])
            consts = set().union(*(c.policy.constants("minute") for c in pool))
            aconsts = set().union(*(c.policy.constants("accessMinute") for c in pool))
            alive = classes_of(pool, G)
            if classes_initial is None:
                classes_initial = len(alive)
            show_access = bool(aconsts)
            state = None
            # 2. distinguish
            while len(alive) > 1:
                if questions + probes >= budget:
                    state = "ABSTAIN_BUDGET"
                    break
                pick = pick_pairwise if strategy == "pairwise" else pick_infogain
                w = pick(alive, G, consts, aconsts)
                if w is None:
                    break
                ans = owner.answer(w)
                questions += 1
                if ans == "unknown":
                    unknowns += 1
                    qa.append(QA("distinguish", w, situation_text(w, show_access, lang), ans))
                    if unknowns >= 2:
                        state = "ABSTAIN_UNKNOWN"
                        break
                    G = [x for x in G if x != w]
                    continue
                want = ans == "yes"
                gone = [cl for cl in alive if cl[0].policy.decide(w) != want]
                alive = [cl for cl in alive if cl[0].policy.decide(w) == want]
                qa.append(QA("distinguish", w, situation_text(w, show_access, lang), ans,
                             [[c.index for c in cl] for cl in gone]))
                if not alive:
                    state = "REGENERATE"
                    break
            # 3. probes
            if state is None:
                cls = alive[0]
                probe_list = probe_situations(cls, G, consts, aconsts)
                asked = 0
                for w, _lab in probe_list:
                    if asked >= p:
                        break
                    if questions + probes >= budget:
                        state = "ABSTAIN_BUDGET"
                        break
                    if any(q.situation == w for q in qa):
                        continue
                    ans = owner.answer(w)
                    probes += 1
                    asked += 1
                    exp = cls[0].policy.decide(w)
                    qa.append(QA("probe", w, situation_text(w, show_access, lang), ans, [], exp))
                    if ans == "unknown":
                        unknowns += 1
                        if unknowns >= 2:
                            state = "ABSTAIN_UNKNOWN"
                            break
                        continue
                    if (ans == "yes") != exp:
                        state = "REGENERATE"
                        break
                if state is None:
                    best = min(cls, key=lambda c: c.index)
                    return AuthoringResult(statement_id, "ACCEPT", best.cedar, best.index, classes_initial or 0,
                                           questions, probes, regens, "", qa)
        if state == "REGENERATE" and regenerate is not None and regens < R:
            regens += 1
            pool = list(regenerate([{"situation": q.situation, "answer": q.answer} for q in qa
                                    if q.answer != "unknown"]))
            continue
        reason = {"REGENERATE": "regeneration budget exhausted" if regenerate else "no class consistent with answers",
                  "ABSTAIN_UNKNOWN": "two 'unknown' answers", "ABSTAIN_BUDGET": "question budget exhausted"
                  }.get(state, state or "")
        return AuthoringResult(statement_id, "ABSTAIN", None, None, classes_initial or 0, questions, probes, regens,
                               reason, qa)


def self_consistency(cands: Sequence[Cand], statement_id: str = "") -> AuthoringResult:
    """SC baseline: the largest equivalence class, no questions."""
    if not cands:
        return AuthoringResult(statement_id, "ABSTAIN", None, None, 0, 0, 0, 0, "no valid candidate")
    G = grid([c.policy for c in cands])
    cls = classes_of(cands, G)
    best = min(cls[0], key=lambda c: c.index)
    return AuthoringResult(statement_id, "ACCEPT", best.cedar, best.index, len(cls), 0, 0, 0)


def equivalent(a: Policy, b: Policy) -> bool:
    G = grid([a, b])
    return all(a.decide(w) == b.decide(w) for w in G)


def over_permissive(a: Policy, gold: Policy) -> bool:
    """a allows some situation the gold denies."""
    G = grid([a, gold])
    return any(a.decide(w) and not gold.decide(w) for w in G)
