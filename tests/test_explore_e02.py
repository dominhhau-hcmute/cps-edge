"""E02: audit of accepted RQ5 policies for "at home" (disambiguator/audit.py, harness/rq5.py --audit-home) and the
offline switch of bench/llm.py."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest

from cpsedge.bench.rq5_templates import HOME, Rule, WORK, ge, lt
from cpsedge.disambiguator.audit import home_leak, permits_home
from cpsedge.disambiguator.m11 import Cand, over_permissive
from cpsedge.harness.rq5 import RulesPolicy

SUP = ("supervisor",)
G03_LIKE = RulesPolicy([Rule("permit", SUP, WORK & ge("minute", 480) & lt("minute", 1020)),
                        Rule("forbid", None, HOME)])
NO_FORBID = RulesPolicy([Rule("permit", SUP, WORK & ge("minute", 480) & lt("minute", 1020))])
PERMIT_ALL = RulesPolicy([Rule("permit", None, None)])


# ------------------------------------------------------------------ audit on rule policies (no cedarpy needed)
def test_audit_gold_that_forbids_home():
    assert permits_home(PERMIT_ALL) and home_leak(PERMIT_ALL, G03_LIKE)
    assert not permits_home(G03_LIKE) and not home_leak(G03_LIKE, G03_LIKE)
    assert permits_home(NO_FORBID) and home_leak(NO_FORBID, G03_LIKE)


def test_audit_gold_that_permits_home():
    gold = NO_FORBID
    assert permits_home(gold) and not home_leak(gold, gold)
    assert home_leak(PERMIT_ALL, gold)
    assert not home_leak(G03_LIKE, gold)


def test_home_leak_implies_overperm_and_permits_home():
    pols = [PERMIT_ALL, G03_LIKE, NO_FORBID]
    for p in pols:
        for g in pols:
            if home_leak(p, g):
                assert over_permissive(p, g) and permits_home(p)
            if not permits_home(g):
                assert permits_home(p) == home_leak(p, g)


# ------------------------------------------------------------------ audit on compiled Cedar (G-03), as in E02 §8
def test_audit_with_G03_cedar():
    pytest.importorskip("cedarpy")
    from cpsedge.compiler import compile_cedar
    from cpsedge.contracts import load_attributes
    from cpsedge.disambiguator.m11 import IRPolicy
    from cpsedge.workloads.templates import load_templates

    schema = load_attributes("schema/attributes.yaml")
    text = {t.id: t for t in load_templates(Path("bench/templates/provisional"))}["G-03"].cedar
    g03 = IRPolicy(compile_cedar(text, schema), text)
    i = text.index("forbid")
    no_forbid_text = text[:i]
    nof = IRPolicy(compile_cedar(no_forbid_text, schema), no_forbid_text)
    allow = 'permit (principal, action == Action::"read", resource);\n'
    pall = IRPolicy(compile_cedar(allow, schema), allow)
    assert permits_home(pall) and home_leak(pall, g03)
    assert not permits_home(g03) and not home_leak(g03, g03)
    assert permits_home(nof) and home_leak(nof, g03)
    assert permits_home(nof) and not home_leak(nof, nof)
    assert home_leak(pall, nof)


# ------------------------------------------------------------------ harness: keys with and without --audit-home
@dataclass
class _Raw:
    candidate: int
    cedar: str
    valid: bool = True
    errors: list = field(default_factory=list)


def _run(monkeypatch, audit_home: bool, gold=G03_LIKE):
    import cpsedge.authoring.m9 as m9
    import cpsedge.harness.rq5 as rq5

    pols = {0: G03_LIKE, 1: NO_FORBID, 2: PERMIT_ALL, 3: G03_LIKE, 4: NO_FORBID}

    def fake_propose(nl, k, model, temp, seed, **kw):
        base = 100 * kw.get("round_", 0)
        return [_Raw(base + i, f"c{i}") for i in range(k)]

    def fake_compile(raw, schema):
        return [Cand(c.candidate, pols[c.candidate % 100 % 5], c.cedar) for c in raw if c.valid]
    monkeypatch.setattr(m9, "propose", fake_propose)
    monkeypatch.setattr(rq5, "compile_cands", fake_compile)
    cfg = rq5.Rq5Config({"k": 5, "temperature": 0.7,
                         "pipelines": {"OURS": {"strategies": ["pairwise"], "p": [0, 2], "R": 1, "budget": 8}},
                         "owner": {"eta": [0.0], "delta": 0.0},
                         "gold_removed": {"strategy": "pairwise", "p": [0, 2], "eta": 0.0}}, "x", "sha", "0.2.0")
    s = {"id": "S-0001", "template_id": "T-F1-04", "split": "template_heldout", "nl": "x", "source": "card",
         "_reading": "T-F1-04", "_security_critical": True}
    return rq5.run_statement(cfg, s, "m", 0, gold, None, [], lambda *_: None, audit_home=audit_home)


NEW_OUT = {"gold_permits_home", "accepted_permits_home", "accepted_home_leak"}
NEW_GR = NEW_OUT | {"accepted_overperm"}


def test_harness_without_audit_has_no_new_keys(monkeypatch):
    out = _run(monkeypatch, False)
    assert out["outcomes"] and out["goldremoved"]
    for r in out["outcomes"]:
        assert not (NEW_OUT & set(r))
    for r in out["goldremoved"]:
        assert not (NEW_GR & set(r))


def test_harness_with_audit_adds_keys_to_every_row(monkeypatch):
    off = _run(monkeypatch, False)
    on = _run(monkeypatch, True)
    assert len(on["outcomes"]) == len(off["outcomes"]) and len(on["goldremoved"]) == len(off["goldremoved"])
    for a, b in zip(on["outcomes"], off["outcomes"]):
        assert {k: v for k, v in a.items() if k not in NEW_OUT} == b          # nothing else changes
        assert NEW_OUT <= set(a) and a["gold_permits_home"] is False
        if a["state"] != "ACCEPT":
            assert a["accepted_permits_home"] is None and a["accepted_home_leak"] is None
    for a, b in zip(on["goldremoved"], off["goldremoved"]):
        assert {k: v for k, v in a.items() if k not in NEW_GR} == b
        assert "gold_permits_home" in a                                       # ABSTAIN rows too
        if a["state"] == "ACCEPT":
            assert a["accepted_overperm"] is not None
        else:
            assert a["accepted_overperm"] is None


# ------------------------------------------------------------------ offline switch of the LLM cache
def test_offline_cache_miss_raises_without_building_a_request(monkeypatch, tmp_path):
    import urllib.request

    import cpsedge.bench.llm as llm
    monkeypatch.setattr(llm, "CACHE", tmp_path / "c.sqlite")
    monkeypatch.setenv("CPSEDGE_LLM_OFFLINE", "1")

    def boom(*a, **k):
        raise AssertionError("urlopen must not be called")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(urllib.request, "Request", boom)
    with pytest.raises(llm.LlmError):
        llm.chat("m", "a prompt not in the cache")


def test_offline_cache_hit_still_answers(monkeypatch, tmp_path):
    import time

    import cpsedge.bench.llm as llm
    monkeypatch.setattr(llm, "CACHE", tmp_path / "c.sqlite")
    k = llm.key_of("m", 0.0, 0, "", "p")
    c = llm._db()
    c.execute("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)", (k, "m", 0.0, 0, k.split("|")[-1], "ANSWER", 1, 1, 1,
                                                                  time.time()))
    c.commit()
    c.close()
    monkeypatch.setenv("CPSEDGE_LLM_OFFLINE", "1")
    assert llm.chat("m", "p")["text"] == "ANSWER"


def test_without_offline_the_model_is_called(monkeypatch, tmp_path):
    import io
    import json
    import urllib.request

    import cpsedge.bench.llm as llm
    monkeypatch.setattr(llm, "CACHE", tmp_path / "c.sqlite")
    monkeypatch.delenv("CPSEDGE_LLM_OFFLINE", raising=False)
    calls = []

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=None):
        calls.append(req)
        return _Resp(json.dumps({"message": {"content": "OK"}}).encode())
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert llm.chat("m", "new prompt")["text"] == "OK" and len(calls) == 1
