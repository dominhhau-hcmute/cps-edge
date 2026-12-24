#!/usr/bin/env python3
"""Independent check of the paper's running example (spec 09 §9.1).

This script must NOT import cpsedge. It re-implements, from scratch and as
plainly as possible, the semantics the paper defines (Definitions 1-4, Algorithm 1,
Mondrian sets, veto, mandatory rules) on the running example, and prints every
required answer next to the value it computes. Two independent implementations
(this script and `src/`, tested by tests/test_running_example.py) must agree.

Requirements: z3-solver. Optional: cedarpy==4.12.2 (adds the Cedar cross-checks).

    uv run python scripts/verify_cps_edge_v2.py            # exit 1 on any mismatch
    uv run python scripts/verify_cps_edge_v2.py --json notes/verify.json

Not covered here (they need the policy-authoring candidates phi2..phi5 of
Supplement §S2.5): the M11 disambiguation rows. They are tested in M11.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import sys
from datetime import datetime, timedelta, timezone

import z3

UTC = timezone.utc
HCM_OFFSET = timedelta(hours=7)  # Asia/Ho_Chi_Minh, no DST

# ===========================================================================
# 1. A tiny policy language (independent of cpsedge.compiler)
# ===========================================================================
# ("and", a, b, ...) ("or", ...) ("not", a) ("eq", attr, v) ("ge", attr, c)
# ("le", attr, c) ("lt", attr, c) ("bool", attr) ("true",) ("false",)
DOMAINS = {
    "role": ["supervisor", "customer", "hr"],
    "dayType": ["work", "off"],
    "onCall": [True, False],
    "atHome": [True, False],
    "minute": (0, 1439),
}

PERMIT_V1 = ("and", ("eq", "role", "supervisor"),
             ("or", ("and", ("eq", "dayType", "work"), ("ge", "minute", 480), ("le", "minute", 1020)),
                    ("and", ("eq", "dayType", "off"), ("bool", "onCall"))))
FORBID_HOME = ("bool", "atHome")
FORBID_LUNCH = ("and", ("ge", "minute", 720), ("lt", "minute", 780))
PERMIT_V3_EXTRA = ("and", ("eq", "role", "supervisor"), ("eq", "dayType", "off"),
                   ("ge", "minute", 540), ("lt", "minute", 720))


def policy(permits, forbids):
    """Definition 3: default deny, forbid wins."""
    return ("and", ("or", *permits), ("not", ("or", *forbids)) if forbids else ("true",))


PHI_V1 = policy([PERMIT_V1], [FORBID_HOME])
PHI_V2 = policy([PERMIT_V1], [FORBID_HOME, FORBID_LUNCH])
PHI_V3 = policy([PERMIT_V1, PERMIT_V3_EXTRA], [FORBID_HOME, FORBID_LUNCH])
M1 = ("eq", "role", "hr")              # "HR never reads"
M2 = ("lt", "minute", 300)             # "nobody reads 00:00-05:00"


def classical(f, w) -> bool:
    op = f[0]
    if op == "true":
        return True
    if op == "false":
        return False
    if op == "and":
        return all(classical(a, w) for a in f[1:])
    if op == "or":
        return any(classical(a, w) for a in f[1:])
    if op == "not":
        return not classical(f[1], w)
    attr = f[1]
    x = w[attr]
    return {"eq": lambda: x == f[2], "ge": lambda: x >= f[2], "le": lambda: x <= f[2],
            "lt": lambda: x < f[2], "bool": lambda: x is True}[op]()


def kleene(f, s) -> str:
    """Strong Kleene; an atom is known only if its attribute's set is a singleton."""
    op = f[0]
    if op == "true":
        return "T"
    if op == "false":
        return "F"
    if op in ("and", "or"):
        vals = [kleene(a, s) for a in f[1:]]
        stop, keep = ("F", "T") if op == "and" else ("T", "F")
        if stop in vals:
            return stop
        return keep if all(v == keep for v in vals) else "U"
    if op == "not":
        return {"T": "F", "F": "T", "U": "U"}[kleene(f[1], s)]
    vals = s.get(f[1])
    if vals is None or len(vals) != 1:
        return "U"
    return "T" if classical(f, {f[1]: vals[0]}) else "F"


class Z3:
    """One fresh encoding per copy; counts solver calls."""

    def __init__(self):
        self.calls = 0

    def vars(self, copy):
        return {"role": z3.Int(f"role{copy}"), "dayType": z3.Int(f"day{copy}"), "minute": z3.Int(f"min{copy}"),
                "onCall": z3.Bool(f"oc{copy}"), "atHome": z3.Bool(f"home{copy}")}

    @staticmethod
    def enc(attr, v):
        if attr in ("onCall", "atHome"):
            return z3.BoolVal(v)
        if attr == "minute":
            return z3.IntVal(v)
        return z3.IntVal(DOMAINS[attr].index(v))

    def formula(self, f, V):
        op = f[0]
        if op == "true":
            return z3.BoolVal(True)
        if op == "false":
            return z3.BoolVal(False)
        if op == "and":
            return z3.And(*[self.formula(a, V) for a in f[1:]])
        if op == "or":
            return z3.Or(*[self.formula(a, V) for a in f[1:]])
        if op == "not":
            return z3.Not(self.formula(f[1], V))
        x = V[f[1]]
        if op == "bool":
            return x
        c = self.enc(f[1], f[2])
        return {"eq": x == c, "ge": x >= c, "le": x <= c, "lt": x < c}[op]

    def K(self, V, extra=()):
        return [V["role"] >= 0, V["role"] < 3, V["dayType"] >= 0, V["dayType"] < 2,
                V["minute"] >= 0, V["minute"] <= 1439, *extra]

    def obs(self, s, V):
        return [z3.Or(*[V[a] == self.enc(a, v) for v in vals]) if vals else z3.BoolVal(False)
                for a, vals in s.items()]

    def sat(self, constraints) -> bool:
        self.calls += 1
        sol = z3.Solver()
        sol.add(*constraints)
        r = sol.check()
        if r == z3.unknown:
            raise RuntimeError("solver returned unknown")
        return r == z3.sat

    def exact(self, f, s):
        """K AND Obs AND NOT phi UNSAT -> release; K AND Obs AND phi UNSAT -> redact; else withhold."""
        V = self.vars(1)
        base = self.K(V) + self.obs(s, V)
        phi = self.formula(f, V)
        can_deny = self.sat(base + [z3.Not(phi)])
        can_allow = self.sat(base + [phi])
        if not can_deny and not can_allow:
            return "inconsistent"
        if not can_deny:
            return "release"
        if not can_allow:
            return "redact"
        return "withhold"

    def deciding_sets(self, f, s, unknown):
        V1, V2 = self.vars(1), self.vars(2)
        base = (self.K(V1) + self.obs(s, V1) + self.K(V2) + self.obs(s, V2)
                + [self.formula(f, V1), z3.Not(self.formula(f, V2))])
        found = []
        for size in range(1, len(unknown) + 1):
            for D in itertools.combinations(unknown, size):
                if any(set(x) <= set(D) for x in found):
                    continue
                if not self.sat(base + [V1[a] == V2[a] for a in D]):
                    found.append(list(D))
        return found


# ===========================================================================
# 2. Conformal (Mondrian) arithmetic
# ===========================================================================
def rank(n, eps):
    return math.ceil((n + 1) * (1 - eps))


def qhat_inf(n, eps):
    return rank(n, eps) > n


def mondrian(p_home, q_true, q_false):
    s = sorted([c for c, p in ((True, p_home), (False, 1 - p_home))
                if 1 - p <= (q_true if c else q_false)], key=lambda c: not c)
    return s if s else [True, False]


# ===========================================================================
# 3. The running example data (09 §9.1)
# ===========================================================================
def utc(day, hhmm):
    return datetime.fromisoformat(f"{day}T{hhmm}:00") - HCM_OFFSET


def local_minute(t):
    t = t + HCM_OFFSET
    return t.hour * 60 + t.minute


def tuesday_atHome(m):
    """(frozen set, truly home)."""
    if m < 600:
        return [False], False
    if m < 645:
        return [True], True
    if m < 660:
        return [True, False], True
    if m < 670:
        return [True, False], False
    return [False], False


def argmax_of(frozen):
    """Scores of the example (0.03 / 0.40 / 0.95): arg-max is 'home' only for {true}."""
    return [True] if frozen == [True] else [False]


def minutes(day, start, end):
    t, stop = utc(day, start), utc(day, end)
    while t < stop:
        yield t
        t += timedelta(minutes=1)


def tuesday_records(day="2026-11-03", start="09:00", end="15:00", refine=None):
    out = []
    for t in minutes(day, start, end):
        m = local_minute(t)
        s, home = tuesday_atHome(m)
        for (lo, hi), rs in (refine or {}).items():
            if lo <= m < hi:
                s = [v for v in s if v in rs]
        out.append({"t": t, "m": m, "s": {"role": None, "dayType": ["work"], "onCall": [False], "atHome": s},
                    "home": home, "conflicted": False, "frozen": tuesday_atHome(m)[0]})
    return out


def flat_records(day, start, end, dayType, onCall, atHome):
    return [{"t": t, "m": local_minute(t), "s": {"role": None, "dayType": dayType, "onCall": onCall, "atHome": atHome},
             "home": atHome == [True], "conflicted": False} for t in minutes(day, start, end)]


# ===========================================================================
# 4. Algorithm 1 (record-time, grouped by key) and the baselines
# ===========================================================================
def cell(m, bps):
    return max(i for i, b in enumerate(bps) if b <= m)


def bps_of(*constants):
    return sorted({0, 1440, *constants})


def algorithm1(recs, phi, role, solver, evaluator="exact", bps=(0, 480, 1021, 1440)):
    """Returns (per-record outcomes, number of distinct keys, Kleene-decided keys)."""
    cache, outs, prefilter = {}, [], 0
    for r in recs:
        s = dict(r["s"])
        s["role"] = [role]
        s["minute"] = [r["m"]]
        key = (cell(r["m"], bps), tuple((a, tuple(s[a])) for a in ("dayType", "onCall", "atHome")), r["conflicted"])
        if key not in cache:
            if r["conflicted"]:
                cache[key] = "redact"
            else:
                tv = kleene(phi, s)
                if tv != "U":
                    prefilter += 1
                    cache[key] = "release" if tv == "T" else "redact"
                elif evaluator == "kleene":
                    cache[key] = "withhold"
                else:
                    o = solver.exact(phi, s)
                    cache[key] = "redact" if o == "inconsistent" else o
        outs.append(cache[key])
    return outs, len(cache), prefilter


def counts(outs):
    return {o: outs.count(o) for o in ("release", "redact", "withhold")}


def segments(recs, outs):
    segs = []
    for r, o in zip(recs, outs):
        if segs and segs[-1][2] == o and segs[-1][1] == r["m"]:
            segs[-1][1] = r["m"] + 1
        else:
            segs.append([r["m"], r["m"] + 1, o])
    return [(f"{a // 60:02d}:{a % 60:02d}", f"{b // 60:02d}:{b % 60:02d}", o) for a, b, o in segs]


def leaked(recs, outs):
    return sum(1 for r, o in zip(recs, outs) if o == "release" and r["home"])


# Cedar-like evaluation for the ARGMAX baseline: a missing attribute makes the
# rule that reads it error out, and an erroring rule is skipped (Cedar diagnostics).
class Missing(Exception):
    pass


def cedar_like(ctx, role):
    def get(a):
        if a not in ctx:
            raise Missing(a)
        return ctx[a]

    def permit():
        return role == "supervisor" and (
            (get("dayType") == "work" and get("minute") >= 480 and get("minute") <= 1020)
            or (get("dayType") == "off" and get("onCall")))

    def forbid():
        return get("atHome")

    try:
        p = permit()
    except Missing:
        p = False   # rule skipped
    try:
        f = forbid()
    except Missing:
        f = False   # rule skipped
    return p and not f


def argmax_cedar(recs, role):
    outs = []
    for r in recs:
        ctx = {"minute": r["m"]}
        for a in ("dayType", "onCall"):
            if len(r["s"][a]) == 1:
                ctx[a] = r["s"][a][0]          # provenance none (non-singleton) -> dropped
        ctx["atHome"] = argmax_of(r["s"]["atHome"])[0]
        outs.append("release" if cedar_like(ctx, role) else "redact")
    return outs


# ===========================================================================
# 5. Checks
# ===========================================================================
RESULTS = []


def check(row, got, expected):
    ok = got == expected
    RESULTS.append({"row": row, "got": got, "expected": expected, "ok": ok})
    print(f"[{'PASS' if ok else 'FAIL'}] {row}\n        got      {got}\n        expected {expected}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write every result to this file")
    args = ap.parse_args()
    S = Z3()

    # --- Conformal ranks -----------------------------------------------------------------
    check("Conformal ranks: home k, not-home k, n=50 eps=0.01 -> +inf",
          (rank(399, 0.01), rank(1599, 0.05), rank(50, 0.01), qhat_inf(50, 0.01)),
          (396, 1520, 51, True))
    check("Prediction sets with q_hat=(0.93, 0.80)",
          [mondrian(p, 0.93, 0.80) for p in (0.03, 0.40, 0.95, 0.06, 0.08, 0.81)],
          [[False], [True, False], [True], [False], [True, False], [True]])

    # --- q_A FROZEN --------------------------------------------------------------------
    recs = tuesday_records()
    S.calls = 0
    outs, nkeys, pre = algorithm1(recs, PHI_V1, "supervisor", S)
    check("q_A FROZEN: counts / keys / Kleene-decided keys / Z3 calls / leaked",
          (counts(outs), nkeys, pre, S.calls, leaked(recs, outs)),
          ({"release": 290, "redact": 45, "withhold": 25}, 3, 2, 2, 0))
    check("q_A FROZEN: segments",
          segments(recs, outs),
          [("09:00", "10:00", "release"), ("10:00", "10:45", "redact"),
           ("10:45", "11:10", "withhold"), ("11:10", "15:00", "release")])
    u = {"role": ["supervisor"], "dayType": ["work"], "onCall": [False], "atHome": [True, False], "minute": [650]}
    check("q_A deciding sets of the uncertain key", S.deciding_sets(PHI_V1, u, ["atHome"]), [["atHome"]])

    # --- q_A after testimony -------------------------------------------------------------
    refined = tuesday_records(refine={(645, 660): [True], (660, 670): [False]})
    outs_t, _, _ = algorithm1(refined, PHI_V1, "supervisor", S)
    check("q_A after testimony 'home until 11:00': counts / leaked",
          (counts(outs_t), leaked(refined, outs_t)), ({"release": 300, "redact": 60, "withhold": 0}, 0))

    # --- REQ (request-time, arg-max at t_a = 15:05: work day, not on call, not home) ------
    at_ta = {"role": ["supervisor"], "dayType": ["work"], "onCall": [False], "atHome": [False], "minute": [905]}
    req_out = {"T": "release", "F": "redact", "U": "withhold"}[kleene(PHI_V1, at_ta)]
    outs_req = [req_out] * len(recs)
    check("q_A REQ: released / leaked", (counts(outs_req)["release"], leaked(recs, outs_req)), (360, 60))

    # --- ARGMAX ---------------------------------------------------------------------------
    outs_am = argmax_cedar(recs, "supervisor")
    check("q_A ARGMAX: allow / deny / leaked",
          (outs_am.count("release"), outs_am.count("redact"), leaked(recs, outs_am)), (315, 45, 15))
    exact_am = [("release" if classical(PHI_V1, {"role": "supervisor", "dayType": "work", "onCall": False,
                                                    "atHome": argmax_of(r["s"]["atHome"])[0], "minute": r["m"]})
                 else "redact") for r in recs]
    check("q_A ARGMAX-X (exact on arg-max evidence): allow / deny",
          (exact_am.count("release"), exact_am.count("redact")), (315, 45))

    # --- q_B -----------------------------------------------------------------------------
    qb = flat_records("2026-11-07", "19:00", "20:00", ["off"], [True, False], [False])
    o, _, _ = algorithm1(qb, PHI_V1, "supervisor", S)
    sb = {"role": ["supervisor"], "dayType": ["off"], "onCall": [True, False], "atHome": [False], "minute": [1140]}
    check("q_B FROZEN (roster down): counts / Kleene / deciding sets",
          (counts(o), kleene(PHI_V1, sb), S.deciding_sets(PHI_V1, sb, ["onCall"])),
          ({"release": 0, "redact": 0, "withhold": 60}, "U", [["onCall"]]))
    for oc, exp in ((True, "release"), (False, "redact")):
        o, _, _ = algorithm1(flat_records("2026-11-07", "19:00", "20:00", ["off"], [oc], [False]), PHI_V1, "supervisor", S)
        check(f"q_B after roster retry onCall={oc}", counts(o)[exp], 60)
    check("q_B ARGMAX: deny", argmax_cedar(qb, "supervisor").count("redact"), 60)

    # --- q_C -----------------------------------------------------------------------------
    qc = flat_records("2026-11-18", "10:00", "11:00", ["work", "off"], [True], [False])
    o_ex, _, _ = algorithm1(qc, PHI_V1, "supervisor", S)
    o_kl, _, _ = algorithm1(qc, PHI_V1, "supervisor", S, evaluator="kleene")
    check("q_C: FROZEN released / KLEENE withheld / ARGMAX denied",
          (counts(o_ex)["release"], counts(o_kl)["withhold"], argmax_cedar(qc, "supervisor").count("redact")),
          (60, 60, 60))

    # --- q_D -----------------------------------------------------------------------------
    o_d, _, _ = algorithm1(recs, PHI_V1, "customer", S)
    check("q_D (customer): FROZEN redacted / ARGMAX denied",
          (counts(o_d)["redact"], argmax_cedar(recs, "customer").count("redact")), (360, 360))

    # --- Versions ------------------------------------------------------------------------
    V = S.vars(1)
    narrowing = not S.sat(S.K(V) + [S.formula(PHI_V2, V), z3.Not(S.formula(PHI_V1, V))])
    o_v2, _, _ = algorithm1(refined, PHI_V2, "supervisor", S, bps=bps_of(480, 720, 780, 1021))
    check("v2 = v1 + 'not 12:00-13:00': narrowing / q_A rerun counts",
          (narrowing, counts(o_v2)), (True, {"release": 240, "redact": 120, "withhold": 0}))
    expansion = S.sat(S.K(V) + [S.formula(PHI_V3, V), z3.Not(S.formula(PHI_V2, V))])
    witness = {"role": "supervisor", "dayType": "off", "minute": 716, "onCall": False, "atHome": False}
    sat_rec = {"role": "supervisor", "dayType": "off", "minute": 600, "onCall": False, "atHome": False}
    check("v3 = v2 + 'days off 09:00-12:00': expansion / witness 716 / Saturday 10:00 record under v3 AND v1",
          (expansion, classical(PHI_V3, witness) and not classical(PHI_V2, witness),
           "release" if classical(("and", PHI_V3, PHI_V1), sat_rec) else "redact"),
          (True, True, "redact"))

    # --- Repeat 100 times ----------------------------------------------------------------
    sub = tuesday_records(start="10:00", end="11:00")
    seen = {json.dumps(counts(algorithm1(sub, PHI_V1, "supervisor", S)[0])) for _ in range(100)}
    o_sub = algorithm1(sub, PHI_V1, "supervisor", S)[0]
    check("[10:00, 11:00) repeated 100 times: distinct results / leaked", (len(seen), leaked(sub, o_sub)), (1, 0))

    # --- Bound illustration ----------------------------------------------------------------
    check("Bound illustration |P*|=1500: expected <= 15 (eps .01), <= 1.5 (eps .001)",
          (round(1500 * 0.01, 6), round(1500 * 0.001, 6)), (15.0, 1.5))

    # --- Mandatory rules (M = M1 OR M2) ---------------------------------------------------
    def eff(role, m, grant, home=False):
        w = {"role": role, "dayType": "work", "onCall": False, "atHome": home, "minute": m}
        base = True if grant else classical(PHI_V1, w)
        M = classical(M1, w) or classical(M2, w)
        return "release" if base and not M else "redact"
    check("Mandatory: HR 10:00 / HR 10:00 with grant / Binh 10:00 / Binh 03:00 / Binh at home with grant",
          (eff("hr", 600, False), eff("hr", 600, True), eff("supervisor", 600, False),
           eff("supervisor", 180, False), eff("supervisor", 600, True, home=True)),
          ("redact", "redact", "release", "redact", "release"))

    # --- Evidence conflict -----------------------------------------------------------------
    conf = tuesday_records()
    for r in conf:
        if r["m"] == 620:                       # 10:20, frozen {true}, testimony {false}
            inter = [v for v in r["s"]["atHome"] if v in [False]]
            r["conflicted"] = inter == []
    o_c, _, _ = algorithm1(conf, PHI_V1, "supervisor", S)
    check("Conflict at 10:20: intersection empty / q_A rerun counts",
          (any(r["conflicted"] for r in conf), counts(o_c)), (True, {"release": 290, "redact": 45, "withhold": 25}))

    # --- FRESH-VETO ------------------------------------------------------------------------
    vrecs = tuesday_records()
    frozen_out = algorithm1(vrecs, PHI_V1, "supervisor", S)[0]
    veto_out = []
    for r, o in zip(vrecs, frozen_out):
        if o == "release" and 570 <= r["m"] < 600:      # simulated state: {true,false} for 09:30-09:59
            s = {"role": ["supervisor"], "dayType": ["work"], "onCall": [False], "atHome": [True, False], "minute": [r["m"]]}
            o = "release" if kleene(PHI_V1, s) == "T" else "withhold"
        veto_out.append(o)
    moved = sum(1 for a, b in zip(frozen_out, veto_out) if a == "release" and b == "withhold")
    backwards = sum(1 for a, b in zip(frozen_out, veto_out) if a != "release" and b == "release")
    check("FRESH-VETO on q_A: release->withhold / anything->release / released subset of FROZEN",
          (moved, backwards, all(b != "release" or a == "release" for a, b in zip(frozen_out, veto_out))),
          (30, 0, True))

    # --- Counterexamples (v0.3.1) -----------------------------------------------------------
    s_link = z3.Solver()
    h, b = z3.Bool("h"), z3.Bool("b")
    # K: home <-> b; Obs: b = false, home in {T,F}; phi = not home. Release iff K AND Obs AND NOT phi is UNSAT.
    s_link.add(h == b, b == False, h)  # noqa: E712
    check("K links home<->b, b={false}, Gamma_home={T,F}, policy 'not home': released",
          s_link.check() == z3.unsat, True)
    H = [{"oncall_true": True, "oncall_ev": [True]}, {"oncall_true": True, "oncall_ev": [True, False]},
         {"oncall_true": False, "oncall_ev": [False]}]
    p_gold = sum(1 for r in H if r["oncall_true"])                      # allowed if home were false
    p_robust = sum(1 for r in H if r["oncall_ev"] == [True])            # released once home is excluded
    check("H_all / P_gold / P_robust (policy onCall AND not home)", (len(H), p_gold, p_robust), (3, 2, 1))

    # --- Optional Cedar cross-check -----------------------------------------------------------
    try:
        import cedarpy
    except ImportError:
        print("[SKIP] cedarpy not installed: Cedar cross-checks skipped")
    else:
        text = ('permit (principal in Role::"supervisor", action == Action::"read", resource) when {\n'
                '  (context.dayType == "work" && context.minute >= 480 && context.minute <= 1020)\n'
                '  || (context.dayType == "off" && context.onCall) };\n'
                'forbid (principal, action == Action::"read", resource) when { context.atHome };')
        ents = [{"uid": {"__entity": {"type": "Role", "id": r}}, "attrs": {}, "parents": []} for r in DOMAINS["role"]]

        def cedar(role, ctx):
            e = ents + [{"uid": {"__entity": {"type": "User", "id": "u"}}, "attrs": {},
                         "parents": [{"__entity": {"type": "Role", "id": role}}]},
                        {"uid": {"__entity": {"type": "Stream", "id": "an/location"}}, "attrs": {}, "parents": []}]
            req = {"principal": 'User::"u"', "action": 'Action::"read"', "resource": 'Stream::"an/location"',
                   "context": ctx}
            return cedarpy.is_authorized(req, text, e).allowed

        def real_argmax(rs, role):
            out = []
            for r in rs:
                ctx = {"minute": r["m"], "atHome": argmax_of(r["s"]["atHome"])[0]}
                for a in ("dayType", "onCall"):
                    if len(r["s"][a]) == 1:
                        ctx[a] = r["s"][a][0]
                out.append("release" if cedar(role, ctx) else "redact")
            return out
        check("cedarpy ARGMAX equals the Cedar-like emulation on q_A, q_B, q_C, q_D",
              (real_argmax(recs, "supervisor") == argmax_cedar(recs, "supervisor"),
               real_argmax(qb, "supervisor") == argmax_cedar(qb, "supervisor"),
               real_argmax(qc, "supervisor") == argmax_cedar(qc, "supervisor"),
               real_argmax(recs, "customer") == argmax_cedar(recs, "customer")),
              (True, True, True, True))
        agree = all(cedar(role, {"dayType": d, "minute": m, "onCall": oc, "atHome": ah})
                    == classical(PHI_V1, {"role": role, "dayType": d, "minute": m, "onCall": oc, "atHome": ah})
                    for role, d, m, oc, ah in itertools.product(DOMAINS["role"], DOMAINS["dayType"],
                                                                [0, 479, 480, 650, 1020, 1021, 1439],
                                                                [True, False], [True, False]))
        check("cedarpy equals classical phi1 on the bounded grid", agree, True)

    failed = [r for r in RESULTS if not r["ok"]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(RESULTS, f, indent=2, default=str, ensure_ascii=False)
        print(f"wrote {args.json}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()