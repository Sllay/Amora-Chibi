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
                            web_research={"sources": [{"text": "evidence " * 4000}]})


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
