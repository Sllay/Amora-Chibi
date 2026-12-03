import pytest

from amora.app import AmoraCore, GroqCognitiveProvider
from amora.cognition.fiction_scene import RENDERED_REASON, SCENE_KEY, scene_intent
from amora.cognition.providers_structured import _dialogue_token_budget
from amora.cognition.realization import realization_instruction
from amora.messaging.models import MessagingPlatform
from test_platform_messaging_step2 import _bind_bk
from test_reply_jobs_candidate import _dm

BEACH = "mim descreve uma cena de eu e voce indo a praia bem detalhado do ponto que chegamos a praia ate sairmos dela"
PHASES = [
    "Quando a gente chega à praia, eu tiro as sandálias e a areia quente me pega de surpresa. Seguro minha bolsa contra o vento e vou procurando um lugar longe das caixas de som. O mar deixa uma linha prateada bem onde a sombra das barracas acaba.",
    "Eu estendo a toalha e prendo as pontas com os chinelos antes que ela saia voando. Quando a espuma alcança meus tornozelos, a água fria me arranca uma risada. Volto pelo raso e fico olhando a sombra da cadeira crescer sobre a areia.",
    "Antes de sair, eu sacudo a toalha, fecho a bolsa e volto para buscar minha garrafa. O barulho das ondas vai ficando baixo conforme caminho pela passarela. Perto da saída, eu paro à sombra do quiosque para tirar a areia da sandália.",
]


@pytest.mark.parametrize("text, mode", [
    (BEACH, "start"), ("Amora, pode criar uma cena na praia?", "start"),
    ("Continua.", "continue"), ("prossiga de onde parou", "continue"),
    ("Continua a correção do código", None), ("Meu amigo disse cria uma cena", None),
    ("Qual a previsão de hoje?", None),
])
def test_scene_intent_is_explicit(text, mode):
    assert scene_intent(text) == mode


@pytest.mark.asyncio
async def test_verified_dm_scene_continues_sent_beat_and_normal_chat_stays_short(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "groq")
    monkeypatch.setenv("AMORA_SECRET_GROQ_API_KEY", "fake")
    contexts = []

    async def realize(self, ctx):
        contexts.append(ctx)
        if ctx._fiction_scene:
            return {"moves": [{"kind": "narrate_scene", "text": text} for text in PHASES],
                    "closing": "statement"}
        return {"moves": [{"kind": ctx.dialogue_plan["response_moves"][0], "text": "Tô bem."}],
                "closing": "statement"}

    monkeypatch.setattr(GroqCognitiveProvider, "realize", realize)
    core = AmoraCore.bootstrap()
    try:
        _bind_bk(core)
        memory_count = core.memory.store.count()
        first = (await core.messaging.receive(_dm(core, "scene-1", text=BEACH))).outbound[0]
        assert PHASES[0] in first.text and PHASES[-1] in first.text
        assert first.text.count("\n\n") == 2
        assert RENDERED_REASON in first.metadata["cognitive_reason_codes"]
        assert contexts[0]._fiction_scene["mode"] == "start"
        assert _dialogue_token_budget(contexts[0]) >= 2000
        assert "da chegada à saída" in realization_instruction(contexts[0])

        claimed = core.messaging.store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert claimed[0].id == first.id
        assert core.messaging.store.ack_outbound(first.id, sent=True, external_message_id="test-discord-receipt")

        await core.messaging.receive(_dm(core, "scene-2", text="continua"))
        assert contexts[1]._fiction_scene["mode"] == "continue"
        assert contexts[1]._fiction_scene["premise"] == BEACH
        assert PHASES[-1] in contexts[1]._fiction_scene["last_beat"]
        assert "sem reiniciar" in realization_instruction(contexts[1])
        assert core.memory.store.count() == memory_count
        record = core.cognition.store.get_message_by_dedupe("cognitive-input:" + first.metadata["cognitive_turn_id"])
        assert record.metadata[SCENE_KEY]["mode"] == "start"
        assert record.metadata["memory_consolidation"] is False
        assert record.metadata["reflection_enqueue_requested"] is False

        final = (await core.messaging.receive(_dm(core, "scene-3", text="Como você está hoje?"))).outbound[0]
        assert final.text == "Tô bem."
        assert contexts[-1]._fiction_scene is None
        assert _dialogue_token_budget(contexts[-1]) <= 600
        assert not any("areia" in m["text"] for m in contexts[-1].recent_messages)
    finally:
        core.close()


@pytest.mark.asyncio
async def test_scene_is_not_reused_from_queued_reply_or_another_dm(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "groq")
    monkeypatch.setenv("AMORA_SECRET_GROQ_API_KEY", "fake")
    modes = []

    async def realize(self, ctx):
        modes.append(ctx._fiction_scene)
        moves = ([{"kind": "narrate_scene", "text": t} for t in PHASES] if ctx._fiction_scene
                 else [{"kind": ctx.dialogue_plan["response_moves"][0], "text": "Tô aqui."}])
        return {"moves": moves, "closing": "statement"}

    monkeypatch.setattr(GroqCognitiveProvider, "realize", realize)
    core = AmoraCore.bootstrap()
    try:
        _bind_bk(core)
        first = (await core.messaging.receive(_dm(core, "a1", text=BEACH))).outbound[0]
        await core.messaging.receive(_dm(core, "b1", text="continua").model_copy(
            update={"conversation_id": "another-dm"}))
        # Even if the scene was generated, no Discord delivery was acknowledged.
        await core.messaging.receive(_dm(core, "a2", text="continua"))
        assert first.metadata["provider"] == "groq"
        assert [mode["mode"] if mode else None for mode in modes] == ["start", None, None]
    finally:
        core.close()


def test_scene_metadata_cannot_authorize_direct_request():
    from amora.cognition import CognitiveRequest
    from amora.cognition.fiction_scene import scene_payload

    request = CognitiveRequest(text=BEACH, speaker_id="PERSON_BK", session_id="fake",
        remote_processing_allowed=True, metadata={"platform": "discord", "surface": "platform_messaging",
            "channel_type": "dm", SCENE_KEY: {"mode": "start", "premise": BEACH}})
    assert scene_payload(request) is None


@pytest.mark.asyncio
async def test_durable_scene_retains_mode_through_hydration(tmp_path, monkeypatch):
    from test_reply_jobs_candidate import _start_runtime, _stop_runtime
    from amora.storage.reply_job_schema import REPLY_JOB_CANDIDATE_SQL

    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "groq")
    monkeypatch.setenv("AMORA_SECRET_GROQ_API_KEY", "fake")
    modes = []

    async def realize(self, ctx):
        modes.append(ctx._fiction_scene)
        return {"moves": [{"kind": "narrate_scene", "text": t} for t in PHASES],
                "closing": "statement"}

    monkeypatch.setattr(GroqCognitiveProvider, "realize", realize)
    core = AmoraCore.bootstrap()
    core.database._conn.executescript(REPLY_JOB_CANDIDATE_SQL)
    runtime = await _start_runtime(core)
    try:
        event = _dm(core, "durable-fiction-1", text=BEACH)
        assert not (await core.messaging.receive(event)).outbound
        assert await runtime.run_once()
        first = core.messaging_store.claim_outbound(
            platform=MessagingPlatform.DISCORD, account_scope="primary")[0]
        assert RENDERED_REASON in first.metadata["cognitive_reason_codes"]
        assert core.messaging_store.ack_outbound(first.id, sent=True, external_message_id="fiction-ack")
        next_turn = _dm(core, "durable-fiction-2", text="continua")
        assert not (await core.messaging.receive(next_turn)).outbound
        assert await runtime.run_once()
        assert [e["mode"] for e in modes] == ["start", "continue"]
        assert PHASES[-1] in modes[-1]["last_beat"]
    finally:
        await _stop_runtime(core)
        core.close()
