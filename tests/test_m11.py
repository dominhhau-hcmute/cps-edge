"""M11: classes, pairwise / infogain questions, probes, end states, Proposition S1 (eta = 0)."""
from __future__ import annotations

from dataclasses import dataclass

from cpsedge.bench.rq5_templates import (OFF, ONCALL, WORK, HOME, F, P, all_templates, decide, ge, lt, within)
from cpsedge.disambiguator import m11


@dataclass
class RP:
    """Test adapter: a policy given as bench rules."""
    rules: list

    def decide(self, w):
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
        return RP([r for r in self.rules if r.effect == "permit"])


def C(i, rules):
    return m11.Cand(i, RP(rules), f"phi{i}")


GOLD = [P(WORK & within("minute", "08:00", "17:00")), P(OFF & ONCALL), F(HOME)]


def example_cands():
    """Five candidates in four classes: A{1,3} = gold, B{2} 17:00 included, C{4} no home forbid, D{5} work only."""
    return [C(1, GOLD),
            C(2, [P(WORK & within("minute", "08:00", "17:00", True)), P(OFF & ONCALL), F(HOME)]),
            C(3, [P(WORK & ge("minute", 480) & lt("minute", 1020)), P(OFF & ONCALL), F(HOME)]),
            C(4, [P(WORK & within("minute", "08:00", "17:00")), P(OFF & ONCALL)]),
            C(5, [P(WORK & within("minute", "08:00", "17:00")), F(HOME)])]


def test_classes_and_pairwise_accept():
    cands = example_cands()
    G = m11.grid([c.policy for c in cands])
    assert [sorted(c.index for c in cl) for cl in m11.classes_of(cands, G)] == [[1, 3], [2], [4], [5]]
    r = m11.disambiguate(cands, m11.SimulatedOwner(RP(GOLD)), strategy="pairwise", p=2)
    assert r.state == "ACCEPT" and r.accepted_index == 1 and r.classes_initial == 4
    assert r.questions == 3 and r.probes == 2
    asked = [q.situation for q in r.qa_log if q.kind == "distinguish"]
    probes = [q.situation for q in r.qa_log if q.kind == "probe"]
    assert not any(p in asked for p in probes)               # a probe never repeats a question
    assert asked[0]["minute"] == 1020                        # 17:00 separates A from B (end included or not)
    assert probes[0]["minute"] == 1019                       # probes v2: permit side of 17:00 first (16:59)


def test_infogain_accepts_gold_class():
    r = m11.disambiguate(example_cands(), m11.SimulatedOwner(RP(GOLD)), strategy="infogain", p=2)
    assert r.state == "ACCEPT" and r.accepted_index in (1, 3) and r.questions <= 3


def test_consensus_error_regenerates():
    wrong = [C(i, [P(WORK & within("minute", "08:00", "17:00", True)), P(OFF & ONCALL), F(HOME)]) for i in range(5)]
    r = m11.disambiguate(wrong, m11.SimulatedOwner(RP(GOLD)), p=2)
    assert r.state == "ABSTAIN" and r.questions == 0 and r.probes >= 1          # the 17:00 probe fails
    assert r.qa_log[-1].kind == "probe" and r.qa_log[-1].situation["minute"] == 1020
    seen = []

    def regen(labelled):
        seen.append(labelled)
        return [C(10, GOLD)]
    r = m11.disambiguate(wrong, m11.SimulatedOwner(RP(GOLD)), p=2, R=1, regenerate=regen)
    assert r.state == "ACCEPT" and r.accepted_index == 10 and r.regenerations == 1
    assert seen and seen[0][0]["answer"] == "no"


def test_unknown_twice_abstains():
    r = m11.disambiguate(example_cands(), m11.SimulatedOwner(RP(GOLD), delta=1.0), p=2)
    assert r.state == "ABSTAIN" and "unknown" in r.reason


def test_proposition_s1_on_bench():
    """eta = 0: whenever a candidate is equivalent to the gold, OURS accepts a gold-equivalent policy."""
    for t in all_templates():
        if t.interpretations:
            continue
        gold = RP(t.rules)
        perturbed = [r for r in t.rules if r.effect == "permit"]           # drops the exceptions
        cands = [C(0, perturbed or t.rules), C(1, t.rules), C(2, [P()])]
        r = m11.disambiguate(cands, m11.SimulatedOwner(gold), p=2, budget=12)
        assert r.state == "ACCEPT", (t.id, r.reason)
        acc = next(c for c in cands if c.index == r.accepted_index)
        assert m11.equivalent(acc.policy, gold), t.id


def test_sc_and_metrics():
    cands = example_cands()
    r = m11.self_consistency(cands)
    assert r.accepted_index == 1 and r.questions == 0
    assert m11.over_permissive(cands[1].policy, RP(GOLD)) and not m11.over_permissive(cands[3].policy, RP(GOLD)) is False
    assert m11.equivalent(cands[0].policy, cands[2].policy)


def test_text():
    w = {"role": "supervisor", "dayType": "off", "minute": 1200, "onCall": True, "atHome": True, "accessMinute": 600}
    assert m11.situation_text(w, False) == ("Ngày nghỉ, bản ghi lúc 20:00, đang trực, đang ở nhà: quản lý có được "
                                            "xem bản ghi vị trí này không?")
    assert "viewed at 10:00" in m11.situation_text(w, True, "en")


def test_ir_policy_path():
    import pytest
    pytest.importorskip("cedarpy")
    from cpsedge.compiler import compile_cedar
    from cpsedge.contracts import load_attributes

    schema = load_attributes("schema/attributes.yaml")
    t = next(x for x in all_templates() if x.id == "T-F3-07")
    gold = m11.IRPolicy(compile_cedar(t.cedar(), schema), t.cedar())
    wrong = m11.IRPolicy(compile_cedar(t.cedar([r for r in t.rules if r.effect == "permit"]), schema))
    cands = [m11.Cand(0, wrong, "w"), m11.Cand(1, gold, "g")]
    r = m11.disambiguate(cands, m11.SimulatedOwner(RP(t.rules)), p=2)
    assert r.state == "ACCEPT" and r.accepted_index == 1
    assert m11.equivalent(gold, RP(t.rules)) and m11.over_permissive(wrong, RP(t.rules))


def _consensus(gold_rules, wrong_rules, p):
    """Five identical wrong candidates (one class); the owner answers from the gold."""
    cands = [C(i, wrong_rules) for i in range(5)]
    return m11.disambiguate(cands, m11.SimulatedOwner(RP(gold_rules)), strategy="pairwise", p=p)


def test_probes_catch_shifted_window_either_reading():
    # T-F8-03 on dev: every candidate said "evening" = 22:00-08:00; readings are 18-22 and 17-23 (not at home)
    wrong = [P(within("minute", "22:00", "08:00")), F(HOME)]
    for gold in ([P(within("minute", "18:00", "22:00") & ~HOME)], [P(within("minute", "17:00", "23:00") & ~HOME)]):
        assert _consensus(gold, wrong, 2).state != "ACCEPT"
        assert _consensus(gold, wrong, 0).state == "ACCEPT"


def test_probes_catch_boolean_consensus_error():
    # T-F4-03 on dev: gold WORK & (~HOME | ONCALL); candidates WORK | (HOME & ONCALL) grant days off
    gold = [P(WORK & (~HOME | ONCALL))]
    wrong = [P(WORK | (HOME & ONCALL))]
    assert _consensus(gold, wrong, 2).state != "ACCEPT"
    assert _consensus(gold, wrong, 0).state == "ACCEPT"
