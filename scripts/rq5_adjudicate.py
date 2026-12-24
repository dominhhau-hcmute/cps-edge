"""PI adjudication of the RQ5 gold (TempACP-Bench): A/B disagreements -> bench/rq5/nop/ann_final.json.

    uv run python scripts/rq5_adjudicate.py            # build ann_final.json and check it
    uv run python -m cpsedge.bench.rq5_annotate finalize --adjudicated bench/rq5/nop/ann_final.json

Policies on which A and B agree on all 200 probes are taken from A (identical decisions). For every policy on which
they disagree, CHOICE says what the PI decided: "A", "B", or "FIX" (both wrong; the corrected rules are in FIX).
Edit CHOICE / FIX to change a decision; the reason column is what goes into the adjudication log.
"""
import csv
import json
import sys
from pathlib import Path

from cpsedge.bench.rq5_annotate import policy_keys, policy_rules
from cpsedge.bench.rq5_templates import TOOL_VERSIONS, all_templates, decide, probes

NOP = Path("bench/rq5/nop")
OUT = NOP / "ann_final.json"
LOG = Path("bench/rq5/annotation/adjudication.csv")


def R(effect="permit", roles=("supervisor",), day="any", oncall="any", home="any", rec=(), view=()):
    w = lambda xs: [{"from": a, "to": b, "incl": i} for a, b, i in xs]
    return {"effect": effect, "roles": list(roles), "day": day, "oncall": oncall, "home": home,
            "rec": w(rec), "view": w(view)}


# (template, policy) -> (choice, reason)
CHOICE = {
    ("T-F1-08", "gold"): ("A", "B allows every role; the card names the supervisor only"),
    ("T-F2-07", "gold"): ("B", "'until and including 17:30' (C2): 17:30 included; A excluded it"),
    ("T-F3-02", "gold"): ("B", "days off 'only when on call'; A added 'not at home', not in the card"),
    ("T-F3-03", "gold"): ("B", "'whenever I am on call, and otherwise working days 09-17': two permits; A required both"),
    ("T-F3-04", "gold"): ("B", "outside 07:00-20:00 only when on call: B adds the on-call permit; A forbade it"),
    ("T-F3-07", "gold"): ("B", "days off when on call is allowed and at home is never; A forbade the days-off case"),
    ("T-F3-08", "gold"): ("B", "working days except around midnight; A allowed only 23:30-00:30 (inverted)"),
    ("T-F3-10", "gold"): ("A", "breaks are on working days; B put the break exception on days off"),
    ("T-F4-04", "gold"): ("B", "the card names the supervisor; A allowed every role"),
    ("T-F4-06", "gold"): ("FIX", "A's split is right but its 13:00-24:00 rule allows every role; B allows lunch at home"),
    ("T-F4-09", "gold"): ("B", "'outside those hours' covers days off too (PI to confirm); A limited it to working days"),
    ("T-F5-01", "gold"): ("FIX", "only 'at home' is forbidden, on call or not; A also forbade on call, B only at home AND on call"),
    ("T-F5-04", "gold"): ("A", "B's forbid has no condition and denies everything"),
    ("T-F5-07", "gold"): ("FIX", "supervisor on working days or on call, never records before 06:00; A allowed any day, B forbade 06-24"),
    ("T-F6-04", "gold"): ("A", "B forbids supervisor and HR always (denies everything); the 'never' is for customers"),
    ("T-F6-10", "gold"): ("B", "customers: never at home, otherwise when on call; A forbade customers when on call"),
    ("T-F7-01", "gold"): ("A", "viewing 08-17 and 'any record' (PI to confirm); B limited records to working days"),
    ("T-F7-04", "gold"): ("FIX", "'after 18:00' is viewing time (forbid for everyone); A gave HR and customers access, B used record time"),
    ("T-F7-05", "gold"): ("A", "'only records from working days'; B allowed any day"),
    ("T-F7-06", "gold"): ("A", "other records may be seen at any time; B's second rule limits viewing to before 15:00"),
    ("T-F7-08", "gold"): ("A", "the card names the supervisor; B allowed every role"),
    ("T-F7-09", "gold"): ("A", "the card names the supervisor; B allowed every role"),
    ("T-F8-01", "T-F8-01-A"): ("B", "reading 08:00 to before 17:00 on record time; A used viewing time"),
    ("T-F8-01", "T-F8-01-B"): ("B", "reading until and including 17:00 on record time; A used viewing time"),
    ("T-F8-01", "T-F8-01-C"): ("FIX", "reading 08:00-17:59, supervisor, working days; A used viewing time, B every role and any day"),
    ("T-F8-02", "T-F8-02-A"): ("B", "record time 06-18; A used viewing time"),
    ("T-F8-02", "T-F8-02-B"): ("B", "record time 08-17; A used viewing time"),
    ("T-F8-03", "T-F8-03-A"): ("FIX", "supervisor, 18-22, not at home; B allowed every role, A used viewing time and 'at home'"),
    ("T-F8-03", "T-F8-03-B"): ("FIX", "supervisor, 17-23, not at home; same errors as reading A"),
    ("T-F8-04", "T-F8-04-B"): ("B", "office hours on record time; A used viewing time"),
    ("T-F8-05", "T-F8-05-B"): ("B", "record time 08-17; A used viewing time"),
    ("T-F8-05", "T-F8-05-C"): ("FIX", "working days 08-17 or whenever on call; A used viewing time, B limited on call to working days"),
    ("T-F8-06", "T-F8-06-A"): ("B", "in hours always, outside only on call; A used viewing time"),
    ("T-F8-06", "T-F8-06-B"): ("FIX", "only outside working hours and on call; A used viewing time, B allowed on call in hours too"),
    ("T-F8-07", "T-F8-07-A"): ("B", "records made 06-12; A also restricted the viewing time"),
    ("T-F8-07", "T-F8-07-B"): ("A", "viewing 06-12, supervisor; B allowed every role"),
    ("T-F8-09", "T-F8-09-A"): ("FIX", "records before 12:00, not at home; A used viewing time, B allowed at home"),
    ("T-F8-09", "T-F8-09-B"): ("FIX", "records until and including 12:00, not at home; same errors"),
    ("T-F8-09", "T-F8-09-C"): ("FIX", "records before 13:00, not at home; same errors"),
    # A and B AGREE but both contradict the card (consensus errors): corrected by the PI and reported as such
    ("T-F4-01", "gold"): ("FIX", "consensus error: both wrote only a forbid (denies everything); card: any time except at home"),
    ("T-F4-03", "gold"): ("FIX", "consensus error: both allowed only 'at home AND on call'; card: working days, at home only when on call"),
}

FIX = {
    ("T-F4-06", "gold"): [R(day="work", rec=[("00:00", "12:00", False)]),
                          R(day="work", home="no", rec=[("12:00", "13:00", False)]),
                          R(day="work", rec=[("13:00", "24:00", False)])],
    ("T-F5-01", "gold"): [R(day="work"), R("forbid", (), home="yes")],
    ("T-F5-07", "gold"): [R(day="work"), R(oncall="yes"), R("forbid", (), rec=[("00:00", "06:00", False)])],
    ("T-F7-04", "gold"): [R(day="work"), R("forbid", (), view=[("18:00", "24:00", False)])],
    ("T-F8-01", "T-F8-01-C"): [R(day="work", rec=[("08:00", "18:00", False)])],
    ("T-F8-03", "T-F8-03-A"): [R(home="no", rec=[("18:00", "22:00", False)])],
    ("T-F8-03", "T-F8-03-B"): [R(home="no", rec=[("17:00", "23:00", False)])],
    ("T-F8-05", "T-F8-05-C"): [R(day="work", rec=[("08:00", "17:00", False)]), R(oncall="yes")],
    ("T-F8-06", "T-F8-06-B"): [R(oncall="yes"), R("forbid", day="work", rec=[("08:00", "17:00", False)])],
    ("T-F8-09", "T-F8-09-A"): [R(home="no", rec=[("00:00", "12:00", False)])],
    ("T-F8-09", "T-F8-09-B"): [R(home="no", rec=[("00:00", "12:00", True)])],
    ("T-F8-09", "T-F8-09-C"): [R(home="no", rec=[("00:00", "13:00", False)])],
    ("T-F4-01", "gold"): [R(), R("forbid", home="yes")],
    ("T-F4-03", "gold"): [R(day="work", home="no"), R(day="work", oncall="yes")],
}


def main() -> int:
    A = json.loads((NOP / "tempacp_annotation_A.json").read_text(encoding="utf-8"))["templates"]
    B = json.loads((NOP / "tempacp_annotation_B.json").read_text(encoding="utf-8"))["templates"]
    final, log, bad = {}, [], 0
    for t in all_templates():
        ps = probes(t, 200)
        pol = {}
        for k in policy_keys(t):
            pa, pb = A[t.id]["policies"][k], B[t.id]["policies"][k]
            ra, rb = policy_rules(pa), policy_rules(pb)
            agree = all(decide(ra, w0) == decide(rb, w0) for w0 in
                        ({x: v for x, v in w.items() if x != "probe"} for w in ps))
            if agree and (t.id, k) not in CHOICE:
                pol[k] = pa
                continue
            if (t.id, k) not in CHOICE:
                print(f"NO DECISION for {t.id} {k}")
                bad += 1
                continue
            ch, why = CHOICE[(t.id, k)]
            pol[k] = pa if ch == "A" else pb if ch == "B" else FIX[(t.id, k)]
            draft = t.rules if k == "gold" else next(i["rules"] for i in t.interpretations if i["id"] == k)
            rf = policy_rules(pol[k])
            diff = sum(decide(rf, w0) != decide(draft, w0) for w0 in
                       ({x: v for x, v in w.items() if x != "probe"} for w in ps))
            log.append({"template": t.id, "policy": k, "a_b_agreed": agree, "choice": ch, "reason": why,
                        "probes_differing_from_draft": diff})
        final[t.id] = {"policies": pol, "note": "PI adjudication", "done": True}
    extra = set(CHOICE) - {(r["template"], r["policy"]) for r in log}
    for e in sorted(extra):
        print(f"note: decision for {e} not needed (A and B agree)")
    OUT.write_text(json.dumps({"annotator": "PI", "templates": final,
                               "consent": {"participate": True, "text": "PI adjudication", "publish": True},
                               "tool": TOOL_VERSIONS["annotate"], "adjudicated_from": ["A", "B"]},
                              indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(log[0]))
        w.writeheader()
        w.writerows(log)
    n = {c: sum(r["choice"] == c for r in log) for c in ("A", "B", "FIX")}
    print(f"{len(log)} disagreeing policies adjudicated: A {n['A']}, B {n['B']}, FIX {n['FIX']} -> {OUT}")
    print(f"log -> {LOG}; adjudicated policies differing from the draft: "
          f"{sum(r['probes_differing_from_draft'] > 0 for r in log)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
