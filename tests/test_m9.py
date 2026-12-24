"""M9: prompt, extraction, candidates, cache (no model needed: the LLM call is replaced)."""
from __future__ import annotations

import pytest

from cpsedge.authoring import m9


def test_prompt_uses_train_examples_only():
    from cpsedge.bench.rq5_templates import all_templates

    p = m9.build_prompt("My boss may see my location on working days.")
    train_cards = {t.card_en for t in all_templates() if t.split == "train"}
    other_cards = {t.card_en for t in all_templates() if t.split != "train"}
    assert any(c in p for c in train_cards) and not any(c in p for c in other_cards)
    assert "context.accessMinute" in p and "time of viewing" in p and p.rstrip().endswith("Cedar:")


def test_extract():
    t = "Here it is:\n```cedar\npermit (principal, action == Action::\"read\", resource);\n```\nDone."
    assert m9.extract_cedar(t) == 'permit (principal, action == Action::"read", resource);'
    assert m9.extract_cedar("<think>hmm</think>Sure. forbid (principal, action, resource);").startswith("forbid")
    assert m9.extract_cedar("no policy") == "no policy"


def test_propose_with_fake_model(monkeypatch):
    import cpsedge.bench.llm as llm

    calls = []

    def fake(model, prompt, *, system="", temperature=0.0, seed=0, json_mode=False, url=None):
        calls.append(seed)
        return {"text": f"```cedar\npermit (principal in Role::\"supervisor\", action == Action::\"read\", resource)"
                        f" when {{ context.minute >= {480 + seed % 1000} }};\n```", "latency_ms": 5, "tokens_in": 10,
                "tokens_out": 20, "cached": False}
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(m9, "validate", lambda c, s=None: (c.startswith("permit"), []))
    cs = m9.propose("x", 3, "m", 0.7, 2, statement_id="S-1", template_id="T-F1-01")
    assert [c.call_seed for c in cs] == [2000, 2001, 2002] == calls
    assert all(c.valid for c in cs) and "481" in cs[1].cedar


def test_validate_rejects_unsupported():
    pytest.importorskip("cedarpy")
    ok, _ = m9.validate('permit (principal in Role::"supervisor", action == Action::"read", resource) '
                        'when { context.minute >= 480 && context.minute < 1020 };')
    assert ok
    bad, errs = m9.validate('permit (principal, action, resource) when { context has minute };')
    assert not bad and errs
    assert m9.validate("")[0] is False


def test_safe_model_name():
    assert m9.safe("qwen2.5:32b") == "qwen2.5_32b"


def test_regenerate_prompt_has_constraints():
    w = {"role": "supervisor", "dayType": "work", "minute": 1020, "onCall": False, "atHome": False,
         "accessMinute": 600}
    p = m9.build_prompt("x", labelled=[{"situation": w, "answer": "no"}])
    assert "minute 1020" in p and "DENY" in p and p.rstrip().endswith("Cedar:")

