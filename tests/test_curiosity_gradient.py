"""C5 follow-up: graded curiosity, independent comprehension, fake delivery only."""
from __future__ import annotations

import asyncio
import socket

import pytest

from amora.api import create_api
from amora.app import AmoraCore
from amora.autonomy.models import DriveType
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.cognition.realization import (RealizationError, RealizationValidator,
    optional_curiosity_question, realization_instruction, genuine_questions)
from amora.events import PrivacyScope
from amora.messaging.models import ChannelType, MessagingPlatform
from amora.time import SimulatedClock
from test_c2_dialogue_delivery import _context, _planned
from test_platform_messaging_step2 import _bind_bk, _message


@pytest.mark.parametrize("score,level,allows", [
    (0, "none", False), (0.2, "low", False), (0.349, "low", False),
    (0.35, "medium", False), (0.719, "medium", False),
    (0.72, "high", True), (0.95, "high", True),
])
def test_gradation_is_not_a_required_question(score, level, allows):
    plan, ctx = _planned(_context("Hoje foi uma correria danada", drives={"curiosity": score}))
    assert plan.curiosity_level == level
    assert plan.ask_followup is allows
    assert plan.optional_followup is allows
    assert plan.closing_mode == ("natural" if allows else "statement")
    assert optional_curiosity_question(ctx.dialogue_plan) is allows
    result = RealizationValidator.parse_and_validate(ctx, {
        "moves": [{"kind": "react", "text": "Imagino a correria."}], "closing": "statement",
    }, enforce_dialogue_plan=True)
    assert result.text == "Imagino a correria."


@pytest.mark.parametrize("text", ["Kkk", "KKKK!!!", "haha", "Beleza.", "Entendi", "uhum"])
@pytest.mark.parametrize("profile", ["core-v1", "amora-v3"])
def test_bare_reaction_does_not_promote_even_high_curiosity(text, profile):
    plan, ctx = _planned(_context(text, drives={"curiosity": .99, "play": .9})
                         .model_copy(update={"expression_profile": profile}))
    assert ctx.drives["curiosity"] == .99
    assert plan.curiosity_level == "low"
    assert plan.response_moves == ["react"]
    assert not plan.ask_followup and not plan.optional_followup
    assert "BARE_REACTION_NO_NEW_TOPIC" in plan.reason_codes


@pytest.mark.parametrize("score", [0., .12, .50, .99])
@pytest.mark.parametrize("text,reason", [
    ("O que é isso?", "INCOMPREHENSION_GAP"),
    ("?", "INCOMPREHENSION_GAP"),
    ("Manda aquilo pra ele", "MISSING_INFORMATION"),
])
def test_real_missing_information_independent_of_curiosity(text, reason, score):
    plan, ctx = _planned(_context(text, drives={"curiosity": score}))
    assert plan.ask_followup and plan.closing_mode == "question"
    assert not plan.optional_followup
    assert "CLARIFICATION_REQUIRED" in plan.reason_codes and reason in plan.reason_codes
    with pytest.raises(RealizationError):
        RealizationValidator.parse_and_validate(ctx, {
            "moves": [{"kind": "name_gap_or_risk", "text": "Não entendi."}], "closing": "statement",
        })
    result = RealizationValidator.parse_and_validate(ctx, {
        "moves": [{"kind": "ask_followup", "text": "A que você está se referindo?"}], "closing": "question",
    })
    assert len(genuine_questions(result.text)) == 1


def test_followup_question_with_antecedent_remains_answerable():
    plan, _ = _planned(_context("O que é isso?", drives={"curiosity": .95},
                                recent=[{"speaker_id": "ENTITY_AMORA", "text": "É um mapa de navegação."}]))
    assert "CLARIFICATION_REQUIRED" not in plan.reason_codes


@pytest.mark.parametrize("text,closing,accepted", [
    ("Foi uma correria mesmo.", "statement", True),
    ("E como foi o trabalho?", "question", True),
    ("E como foi o trabalho? E depois?", "question", False),
    ("E como foi o trabalho?", "statement", False),
    ("Foi uma correria mesmo.", "question", False),
])
@pytest.mark.parametrize("full", [True, False])
def test_optional_high_validates_zero_or_one_only(text, closing, accepted, full):
    _, ctx = _planned(_context("Hoje foi uma correria danada", drives={"curiosity": .95}))
    assert "permite, mas não exige" in realization_instruction(ctx)
    raw = {"moves": [{"kind": "react", "text": text}], "closing": closing}
    if accepted:
        assert RealizationValidator.parse_and_validate(ctx, raw, enforce_dialogue_plan=full,
                                                       enforce_questions=True).text == text
    else:
        with pytest.raises(RealizationError):
            RealizationValidator.parse_and_validate(ctx, raw, enforce_dialogue_plan=full,
                                                     enforce_questions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["laugh_statement", "laugh_bad_draft", "high_statement",
                                   "high_single", "high_bad_draft", "high_bad_twice"])
async def test_curiosity_dm_pipeline_at_most_one_rewrite(tmp_path, monkeypatch, shape):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("AMORA_MODE", "local")
    monkeypatch.setenv("AMORA_C5_INFERWAY_RETRY", "1")
    monkeypatch.delenv("AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED", raising=False)
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda *_: pytest.fail("real socket"))

    core = AmoraCore.bootstrap(clock=SimulatedClock())
    actor = "111111111111111111"
    _bind_bk(core, actor)
    state = core.autonomy.store.get_drive(DriveType.CURIOSITY)
    core.autonomy.store.put_drive(state.model_copy(update={"need": .99, "updated_at": core.clock.now()}))
    calls = []
    laugh = shape.startswith("laugh")
    is_bad = shape.endswith("bad_draft") or shape == "high_bad_twice"
    statement = "Essa foi boa." if laugh else "Imagino a correria."
    question = "E como foi o trabalho?"

    class FakeInferway(InferwayCognitiveProvider):
        async def realize(self, context):
            plan = context.dialogue_plan
            calls.append(dict(plan))
            if (len(calls) == 1 and is_bad) or shape == "high_bad_twice":
                text, closing = (question if laugh else question + " E depois?", "question")
            elif shape == "high_single":
                text, closing = question, "question"
            else:
                text, closing = statement, "statement"
            return {"moves": [{"kind": "react", "text": text}], "closing": closing}

    provider = FakeInferway({"INFERWAY_API_KEY": "synthetic"})
    core.cognition.register_provider(provider)
    rank = core.cognition.router.ranked_candidates
    monkeypatch.setattr(core.cognition.router, "ranked_candidates",
                        lambda *a, **kw: tuple(x for x in rank(*a, **kw)
                                               if x.name == provider.descriptor.name))
    event = _message(core, actor_id=actor, message_id="curiosity-case",
                     channel_type=ChannelType.DM, conversation_id="curiosity",
                     text="Kkk" if laugh else "Hoje foi uma correria danada")
    event = event.model_copy(update={"privacy_scope": PrivacyScope.PERSONAL,
                                     "remote_processing_allowed": True})
    app = create_api(core)
    async with app.router.lifespan_context(app):
        await core.messaging.receive(event)
        store = core.messaging_store
        oid = core.messaging._outbound_id(event)
        for _ in range(500):
            row = store.get_outbound(oid)
            if row is not None:
                break
            await asyncio.sleep(.002)
        assert row is not None
        assert len(calls) == (2 if is_bad else 1)
        assert calls[0]["optional_followup"] is (not laugh)
        if is_bad:
            assert calls[1]["closing_mode"] == "statement"
            assert calls[1]["ask_followup"] is False
        if shape == "high_bad_twice":
            assert question not in row.text and "[AMORA:E_" in row.text
        else:
            assert row.text == (question if shape == "high_single" else statement)
        claimed, = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert claimed.id == oid and store.outbound_memory_send_allowed(oid)
        assert store.ack_outbound(oid, sent=True, external_message_id="999999999999999999")
        assert not store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
