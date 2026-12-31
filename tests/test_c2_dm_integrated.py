"""C2 structured Discord DM: inbound event through native outbox and fake ACK."""
import asyncio
import socket

import pytest

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.cognition.realization import genuine_questions
from amora.events import PrivacyScope
from amora.messaging.models import ChannelType, MessagingPlatform
from amora.time import SimulatedClock
from test_platform_messaging_step2 import _bind_bk, _message


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["statement", "embedded", "separate", "trailing", "question_only", "citation", "necessary", "omitted"])
async def test_default_dm_question_contract_reaches_native_outbox(tmp_path, monkeypatch, caplog, shape):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_STORAGE_BACKEND", "sqlite")
    monkeypatch.delenv("AMORA_RESPONSE_SEMANTIC_FILTER_ENABLED", raising=False)

    def no_network(*args, **kwargs):
        pytest.fail("real network call in synthetic DM")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    actor = "111111111111111111"
    _bind_bk(core, actor)
    attempts = []
    quote = 'Ela falou: “Você já jogou?” Foi só uma citação.'
    statement = "Acho jogos de fazenda relaxantes."
    added = "Você já jogou?"
    actual = "Qual trecho você quer que eu corrija?"

    class FakeInferway(InferwayCognitiveProvider):
        async def realize(self, context):
            plan = context.dialogue_plan
            attempts.append(bool(plan["ask_followup"]))
            closing = "statement"
            moves = [(plan["response_moves"][0], statement)]
            if shape == "embedded":
                moves = [(moves[0][0], f"{statement} {added} Eu gosto.")]
            elif shape == "separate":
                moves.append((moves[0][0], added))
            elif shape == "trailing":
                moves = [(moves[0][0], f"{statement} {added}")]
            elif shape == "question_only":
                moves = [(moves[0][0], added)]
            elif shape == "citation":
                moves = [(moves[0][0], quote)]
            elif shape == "necessary":
                moves = [(moves[0][0], "Faltou um detalhe."), ("ask_followup", actual)]
                closing = "question"
            return {"moves": [{"kind": k, "text": t} for k, t in moves], "closing": closing}

    provider = FakeInferway({"INFERWAY_API_KEY": "synthetic"})
    core.cognition.register_provider(provider)
    rank = core.cognition.router.ranked_candidates
    monkeypatch.setattr(core.cognition.router, "ranked_candidates",
                        lambda *a, **kw: tuple(x for x in rank(*a, **kw)
                                               if x.name == provider.descriptor.name))
    needed = shape in {"necessary", "omitted"}
    event = _message(core, actor_id=actor, message_id="c2-case",
                     channel_type=ChannelType.DM, conversation_id="c2",
                     text="Corrige isso pra mim" if needed else "O que você acha de jogos de fazenda?")
    event = event.model_copy(update={"privacy_scope": PrivacyScope.PERSONAL,
                                     "remote_processing_allowed": True})
    app = create_api(core)
    async with app.router.lifespan_context(app):
        assert core.messaging.durable_replies is None
        await core.messaging.receive(event)
        store = core.messaging_store
        oid = core.messaging._outbound_id(event)
        for _ in range(500):
            row = store.get_outbound(oid)
            if row is not None:
                break
            await asyncio.sleep(.002)
        assert row is not None
        assert attempts == [needed]
        if shape in {"statement", "separate", "trailing"}:
            assert row.text == statement
        elif shape == "citation":
            assert row.text == quote
        elif shape == "necessary":
            assert genuine_questions(row.text) == [actual]
        else:
            assert added not in row.text
            assert row.text != statement
            code = "CLOSING_MODE_VIOLATION" if shape == "omitted" else "FOLLOWUP_NOT_AUTHORIZED"
            assert any(code in record.getMessage() for record in caplog.records)
        claimed, = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert claimed.id == oid and store.outbound_memory_send_allowed(oid)
        # Fake transport returns a single ACK; no Discord request is made.
        assert store.ack_outbound(oid, sent=True, external_message_id="999999999999999999")
        assert store.get_outbound(oid).status.value == "sent"
