from datetime import datetime, timezone
from uuid import uuid4

import pytest

from amora.cognition.context_budget import (
    ContextBudgetExceeded, fit_adaptive_dialogue,
)
from amora.cognition.models import CognitiveContext


def context():
    return CognitiveContext(turn_id=uuid4(), created_at=datetime.now(timezone.utc),
                            speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
                            user_text="Explique a pesquisa",
                            web_research={"sources": [{"text": "evidence " * 2000}]})


def payload(ctx):
    return {"user": ctx.user_text, "research": ctx.web_research}


@pytest.mark.parametrize("provider", ["numes", "groq"])
def test_soft_target_preserves_evidence(monkeypatch, provider):
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_INPUT_LIMIT", raising=False)
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_BODY_LIMIT", raising=False)
    ctx = context()
    ctx.token_budget = 30000
    before = ctx.model_copy(deep=True)
    _, result = fit_adaptive_dialogue(ctx, payload, descriptor=None, provider=provider)
    assert result == payload(before)
    assert ctx == before


@pytest.mark.parametrize("provider", ["numes", "groq"])
def test_hard_body_limit_rejects_without_losing_evidence(monkeypatch, provider):
    monkeypatch.setenv("AMORA_CPGI_" + provider.upper() + "_BODY_LIMIT", "100")
    ctx = context()
    before = ctx.model_copy(deep=True)
    with pytest.raises(ContextBudgetExceeded):
        fit_adaptive_dialogue(ctx, payload, descriptor=None, provider=provider)
    assert ctx == before


def test_optional_projection_measurably_reduces_payload(monkeypatch):
    from amora.cognition.context_budget import estimate_payload
    ctx = context()
    ctx.web_research = None
    ctx.specialist_support = {"text": "optional " * 3000}
    ctx.token_budget = 12000
    def build(c):
        return {"user": c.user_text, "support": c.specialist_support}
    before = ctx.model_copy(deep=True)
    _, result = fit_adaptive_dialogue(ctx, build, descriptor=None, provider="numes")
    assert estimate_payload(result) < estimate_payload(build(before))
    assert result["user"] == before.user_text
    assert ctx == before


@pytest.mark.parametrize("provider", ["numes", "groq", "gemini"])
def test_fitting_envelope_renders_once(provider, monkeypatch):
    from amora.latency_trace import bind_latency_trace
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_INPUT_LIMIT", raising=False)
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_BODY_LIMIT", raising=False)
    ctx = context()
    ctx.web_research = None
    ctx.user_text = "Olá, coração 🌿"
    before = ctx.model_copy(deep=True)
    calls = []
    def build(c):
        calls.append(c)
        return {"user": c.user_text}
    with bind_latency_trace() as trace:
        _, result = fit_adaptive_dialogue(ctx, build, descriptor=None, provider=provider)
    assert result == {"user": before.user_text}
    assert ctx == before
    assert len(calls) == 1
    assert trace["provider_envelope_measurements"] == 1
    assert trace["adaptive_dialogue_baseline_reused"] == 1
    assert trace["adaptive_dialogue_budget_cpu_ms"] >= 0


def test_envelope_single_serialization_preserves_unicode_measurements():
    import json
    from amora.cognition.context_budget import measure_envelope, estimate_payload
    ctx = context()
    raw = {"text": "ação 🌿", "max_tokens": 300}
    measured = measure_envelope(ctx, raw)
    assert measured.estimated_input_tokens == estimate_payload(raw)
    assert measured.body_bytes == len(json.dumps(raw, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8"))
    assert measured.output_reserve_tokens == 300
