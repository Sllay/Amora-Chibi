"""Provider speech recovery: fictional examples, no live requests."""
from __future__ import annotations

import asyncio
import socket

import pytest

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.cognition.providers_identity import GeminiCognitiveProvider
from amora.cognition.realization import RealizationError, RealizationValidator, genuine_questions
from amora.events import PrivacyScope
from amora.messaging.models import ChannelType, MessagingPlatform
from amora.time import SimulatedClock
from test_c2_dialogue_delivery import _answer_context
from test_platform_messaging_step2 import _bind_bk, _message


@pytest.mark.parametrize("text", [
    "Você me contou como o mapa funcionava.",
    "Você explicou onde ficava a passagem e descreveu os inimigos.",
    "Tu me disseste quando o projeto começou.",
])
def test_past_declarative_evidence_is_not_a_question(text):
    plan, ctx = _answer_context()
    assert genuine_questions(text) == []
    assert RealizationValidator.parse_and_validate(ctx, {
        "moves": [{"kind": plan.response_moves[0], "text": text}], "closing": "statement",
    }, enforce_dialogue_plan=False, enforce_questions=True).text == text


@pytest.mark.parametrize("text", [
    "Você me contou como o mapa funcionava?",
    "Você me contou o quê",
    "Você me contou como foi lá",
    "Você quer me contar como o mapa funciona",
    "Me conta como foi.",
    "E você, achou o quê",
])
def test_real_followups_remain_questions(text):
    assert genuine_questions(text)


@pytest.mark.parametrize("moves,closing", [
    ([{"kind": "answer_question", "text": "Não lembro desse detalhe. Você lembra? Era de noite?"}], "question"),
    ([{"kind": "answer_question", "text": "Não lembro desse detalhe."},
      {"kind": "ask_followup", "text": "Você lembra?"},
      {"kind": "ask_followup", "text": "Me conta como era."}], "question"),
    ([{"kind": "answer_question", "text": "Não lembro desse detalhe."}], "question"),
])
def test_recover_only_existing_answer(moves, closing):
    _, ctx = _answer_context()
    raw = {"moves": moves, "closing": closing}
    with pytest.raises(RealizationError):
        RealizationValidator.parse_and_validate(ctx, raw, enforce_dialogue_plan=False, enforce_questions=True)
    result = RealizationValidator.recover_trailing_followup(ctx, raw)
    assert result is not None and result.text == "Não lembro desse detalhe."
    assert genuine_questions(result.text) == []


@pytest.mark.parametrize("text", [
    "Você lembra? Era de noite?",
    "Não lembro. Você lembra? O mapa era verde. E você?",
    "Não lembro, você lembra?",
    "Eu acho. Você lembra? Pode ser qualquer coisa.",
])
def test_never_recover_mid_sentence_or_question_only(text):
    _, ctx = _answer_context()
    raw = {"moves": [{"kind": "answer_question", "text": text}], "closing": "question"}
    assert RealizationValidator.recover_trailing_followup(ctx, raw) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("shape,expected", [
    ("primary_complete", ["inferway"]),
    ("fallback_complete", ["inferway", "inferway", "gemini"]),
    ("fallback_rewrite", ["inferway", "inferway", "gemini", "gemini"]),
    ("all_invalid", ["inferway", "inferway", "gemini", "gemini"]),
])
async def test_dm_recovers_real_provider_answer_without_extra_outbound(tmp_path, monkeypatch, shape, expected):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("AMORA_MODE", "local")
    monkeypatch.setenv("AMORA_C5_INFERWAY_RETRY", "1")
    monkeypatch.setenv("AMORA_BLOCK_GROQ_DIALOGUE_FALLBACK", "1")
    monkeypatch.delenv("AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED", raising=False)
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda *_: pytest.fail("real socket"))
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    actor = "111111111111111111"
    _bind_bk(core, actor)
    calls = []
    answer = "Você me contou como o mapa funcionava. Não lembro o desenho do inimigo."
    def raw(text):
        return {"moves": [{"kind": "answer_question", "text": text}], "closing": "question"}
    class FakeInferway(InferwayCognitiveProvider):
        async def realize(self, context):
            calls.append("inferway")
            if shape == "primary_complete":
                return raw(answer + " Você lembra? Era de noite?")
            return raw("Você lembra? Como ele era?")
    class FakeGemini(GeminiCognitiveProvider):
        async def propose(self, context):
            return {}
        async def realize(self, context):
            calls.append("gemini")
            if shape == "fallback_complete" or (shape == "fallback_rewrite" and calls.count("gemini") == 2):
                return raw(answer + " Você lembra? Era de noite?")
            return raw("Você lembra? Como ele era?")
    core.cognition.register_provider(FakeInferway({"INFERWAY_API_KEY": "synthetic"}))
    core.cognition.register_provider(FakeGemini({"GEMINI_API_KEY": "synthetic"}))
    rank = core.cognition.router.ranked_candidates
    monkeypatch.setattr(core.cognition.router, "ranked_candidates",
                        lambda *a, **kw: tuple(x for x in rank(*a, **kw)
                                               if x.name in {"inferway", "gemini"}))
    event = _message(core, actor_id=actor, message_id="provider-answer-recovery",
                     channel_type=ChannelType.DM, conversation_id="provider-answer-recovery",
                     text="Você recorda qual era o monstro do Projeto Neblina?")
    event = event.model_copy(update={"privacy_scope": PrivacyScope.PERSONAL,
                                     "remote_processing_allowed": True})
    app = create_api(core)
    async with app.router.lifespan_context(app):
        await core.messaging.receive(event)
        store = core.messaging_store
        oid = core.messaging._outbound_id(event)
        row = None
        for _ in range(500):
            row = store.get_outbound(oid)
            if row is not None:
                break
            await asyncio.sleep(.002)
        assert row is not None
        assert calls == expected
        if shape == "all_invalid":
            assert "[AMORA:E_PROVIDER]" in row.text and "Você lembra?" not in row.text
        else:
            assert row.text == answer and "[AMORA:E_" not in row.text
            assert genuine_questions(row.text) == []
        claimed, = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert claimed.id == oid and store.outbound_memory_send_allowed(oid)
        assert store.ack_outbound(oid, sent=True, external_message_id="999999999999999999")
        assert not store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
