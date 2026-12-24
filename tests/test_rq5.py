"""RQ5 harness end to end with a fake LLM and the bench rules as the 'compiler' (no ollama, no cedarpy)."""
from __future__ import annotations

from pathlib import Path

import pytest

from cpsedge.bench.rq5_templates import all_templates
from cpsedge.harness import rq5

T = {t.id: t for t in all_templates()}


@pytest.fixture
def fake(monkeypatch):
    from cpsedge.authoring import m9
    from cpsedge.disambiguator.m11 import Cand

    texts = {}

    def propose(nl, k, model, temperature, seed, *, statement_id="", template_id="", schema=None, examples=None,
                labelled=None, round_=0):
        from cpsedge.bench.rq5_templates import F, HOME, OFF, ONCALL, P, WORK, within
        t = T[template_id]
        perm = [r for r in t.rules if r.effect == "permit"]
        if labelled:                                 # regeneration with the owner's answers repairs it
            pick = [t.rules] * k
        elif template_id == "T-F3-07":               # consensus error every candidate shares: 17:00 included
            pick = [[P(WORK & within("minute", "08:00", "17:00", True)), P(OFF & ONCALL), F(HOME)]] * k
        else:
            pick = ([t.rules, perm, t.rules, t.rules, perm])[:k] if k > 1 else [t.rules]
        out = []
        for i, rules in enumerate(pick):
            ced = t.cedar(rules) + f"// {round_}.{i}"
            texts[ced] = rules
            out.append(m9.Candidate(statement_id, template_id, i, ced, True))
        return out

    def compile_cands(raw, schema):
        return [Cand(c.candidate, rq5.RulesPolicy(texts[c.cedar]), c.cedar) for c in raw if c.valid]

    monkeypatch.setattr(m9, "propose", propose)
    monkeypatch.setattr(rq5, "compile_cands", compile_cands)
    import cpsedge.contracts as C
    monkeypatch.setattr(C, "load_attributes", lambda p: None)


def test_end_to_end(fake, tmp_path):
    cfg = rq5.load_config(str(Path(__file__).resolve().parents[1] / "configs/rq5/confirm.yaml"))
    cfg.raw["bench"] = "bench/rq5"
    st = [{"id": f"S-{i:04d}", "template_id": tid, "nl": T[tid].card_en, "split": "template_heldout",
           "family": T[tid].family, "interpretations": [x["id"] for x in T[tid].interpretations], "writer_id": "W01"}
          for i, tid in enumerate(["T-F3-07", "T-F1-05", "T-F8-05"], 1)]
    res = rq5.run(cfg, st, ["fake"], [0], "draft", tmp_path, log=lambda *_: None)
    assert res["report"]["errors"] == {}
    import csv
    out = list(csv.DictReader(open(tmp_path / "outcomes.csv", encoding="utf-8")))
    f307 = [r for r in out if r["template_id"] == "T-F3-07"]
    sc = next(r for r in f307 if r["pipeline"] == "SC")
    assert sc["accepted_overperm"] == "True"                    # SC accepts the consensus error
    p0 = next(r for r in f307 if r["pipeline"] == "OURS" and r["p"] == "0" and r["eta"] == "0.0"
              and r["strategy"] == "pairwise")
    p2 = next(r for r in f307 if r["pipeline"] == "OURS" and r["p"] == "2" and r["eta"] == "0.0"
              and r["strategy"] == "pairwise")
    assert p0["accepted_overperm"] == "True"                    # no probe: accepted
    assert p2["state"] == "ACCEPT" and p2["accepted_equiv"] == "True" and p2["regenerations"] == "1"
    h = res["report"]["H5"]
    assert h["overperm_p_probe"] < h["overperm_p_base"] and h["refuted"] is False
    gr = list(csv.DictReader(open(tmp_path / "goldremoved.csv", encoding="utf-8")))
    assert gr and {r["template_id"] for r in gr} >= {"T-F1-05"}
    summ = list(csv.DictReader(open(tmp_path / "summary.csv", encoding="utf-8")))
    assert any(r["split"] == "security_critical" for r in summ)


def test_mcnemar():
    assert rq5.mcnemar_one_sided(0, 0) is None
    assert rq5.mcnemar_one_sided(5, 0) == 1 / 32
    assert rq5.mcnemar_one_sided(1, 1) == 0.75
