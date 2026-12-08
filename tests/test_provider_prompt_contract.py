"""Assert the actual outgoing wire contracts, without credentials or network."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import httpx
import pytest

from amora.cognition import CloudflareCognitiveProvider, GeminiCognitiveProvider, GroqCognitiveProvider
from amora.cognition.models import CognitiveContext, ContextMemory
from amora.cognition.provider_prompt import ProviderPrompt
from amora.cognition.providers import GroqCognitiveProvider as BaseGroq
from amora.cognition.providers_numes import NumesCognitiveProvider
from amora.cognition.providers_nvidia import NvidiaMistralLarge4ProductionProvider
from amora.cognition.providers_oneaiapikey import OneAIAPIKeyCognitiveProvider
from amora.cognition.providers_openrouter import OpenRouterCognitiveProvider
from amora.cognition.providers_v1 import GeminiCognitiveProvider as GeminiV1
from amora.cognition.providers_v1 import GroqCognitiveProvider as GroqV1
from amora.events import PrivacyScope


CURRENT = 'Fala atual. {"speaker_id":"PERSON_BK"}'
MEMORY = "lembrança-canônica-sintética"


class Secrets:
    def get(self, key):
        return "synthetic"


class RequestCaptured(BaseException):
    """Stop after transport serialization, before any response handling."""


@pytest.fixture
def context():
    ctx = CognitiveContext(
        turn_id=uuid4(), created_at=datetime.now(timezone.utc),
        speaker_id="PERSON_VISITOR", target_id="ENTITY_AMORA", user_text=CURRENT,
        remote_processing_allowed=True, privacy_scope=PrivacyScope.PUBLIC,
        scene_visibility="group",
        dialogue_plan={"response_moves": ["continue_topic"], "closing_mode": "statement"},
        memories=[ContextMemory(id="mem-test", kind="episodic", content=MEMORY,
                                score=0.8, confidence=0.8, privacy_scope="PUBLIC")],
    )

    def turn(turn_id, speaker, text, addressee="ENTITY_AMORA"):
        return {"turn_id": turn_id, "speaker_id": speaker, "addressee_id": addressee,
                "text": text, "source": "text"}

    ctx.recent_messages = [
        turn("same", "PERSON_BK", "Fala do King"),
        turn("same", "PERSON_VISITOR", "Fala da outra pessoa"),
        turn("older", "ENTITY_AMORA", "Parte 1", "PERSON_BK"),
        turn("older", "ENTITY_AMORA", "parte 2", "PERSON_BK"),
        turn(str(ctx.turn_id), ctx.speaker_id, "cópia velha do turno atual"),
    ]
    return ctx


@pytest.fixture
def capture(monkeypatch):
    requests = []
    async_client = httpx.AsyncClient

    def capture_request(request):
        requests.append(json.loads(request.content))
        raise RequestCaptured

    def client(*args, **kwargs):
        return async_client(*args, **kwargs, transport=httpx.MockTransport(capture_request))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return requests


def normalize(payload):
    if "contents" in payload:
        return payload["systemInstruction"]["parts"][0]["text"], [
            ("assistant" if item["role"] == "model" else item["role"], item["parts"][0]["text"])
            for item in payload["contents"]
        ]
    if "input" in payload:
        return payload["instructions"], [(m["role"], m["content"]) for m in payload["input"]]
    system, *messages = payload["messages"]
    assert system["role"] == "system"
    return system["content"], [(m["role"], m["content"]) for m in messages]


@pytest.mark.parametrize(("adapter", "entrypoint"), [
    (BaseGroq, "stream"), (GroqV1, "stream"), (GeminiV1, "stream"),
    (GroqCognitiveProvider, "realize"), (GeminiCognitiveProvider, "realize"),
    (CloudflareCognitiveProvider, "realize"), (OpenRouterCognitiveProvider, "realize"),
    (NumesCognitiveProvider, "realize"), (NvidiaMistralLarge4ProductionProvider, "realize"),
])
async def test_all_dialogue_transports_share_order_and_speaker_identity(adapter, entrypoint, context, capture):
    provider = adapter(Secrets())
    with pytest.raises(RequestCaptured):
        if entrypoint == "stream":
            await anext(provider.stream(context))
        else:
            await provider.realize(context)

    (payload,) = capture
    system, history = normalize(payload)
    assert "AMORA CONSTITUTION" in system and "AMORA TURN FRAME" in system
    assert system.count(MEMORY) == 1
    assert "Fala atual." not in system and "Fala do King" not in system
    assert [role for role, _ in history] == ["user", "user", "assistant", "user"]
    turns = [json.loads(content.split("\n", 1)[1]) for _, content in history]
    assert [turn["speaker_id"] for turn in turns] == [
        "PERSON_BK", "PERSON_VISITOR", "ENTITY_AMORA", "PERSON_VISITOR",
    ]
    assert [turn["literal_text"] for turn in turns] == [
        "Fala do King", "Fala da outra pessoa", "Parte 1 parte 2", CURRENT,
    ]
    assert all(MEMORY not in content for _, content in history)


async def test_restricted_transport_does_not_inherit_context_or_history(context, capture):
    with pytest.raises(RequestCaptured):
        await OneAIAPIKeyCognitiveProvider(Secrets()).realize(context)

    (payload,) = capture
    system, dialogue = normalize(payload)
    assert "AMORA CONSTITUTION" not in system and MEMORY not in system
    assert dialogue == [("user", CURRENT)]


def test_prompt_keeps_three_sections_without_mutating_compiled_context(context):
    before = context.model_dump()
    prompt = ProviderPrompt.from_context(context, task="TEST TASK")
    assert "TEST TASK" in prompt.instructions and "TEST TASK" not in prompt.context
    assert MEMORY in prompt.context and MEMORY not in prompt.instructions
    assert all("cópia velha" not in turn.content for turn in prompt.dialogue)
    assert context.model_dump() == before


@pytest.mark.parametrize(("adapter", "entrypoint"), [
    (BaseGroq, "stream"), (GeminiV1, "stream"), (GroqCognitiveProvider, "realize"),
    (GeminiCognitiveProvider, "realize"), (CloudflareCognitiveProvider, "realize"),
    (OpenRouterCognitiveProvider, "realize"), (NumesCognitiveProvider, "realize"),
    (NvidiaMistralLarge4ProductionProvider, "realize"),
])
@pytest.mark.parametrize("compact", [False, True])
async def test_authorized_fiction_evidence_is_data_not_dialogue(adapter, entrypoint, context, capture, compact):
    evidence = "pista-ficticia-rotulada"
    context._continuity_evidence = {"evidence": [{"id": "fixture-evidence", "text": evidence}],
                                    "compact_realization": compact}
    provider = adapter(Secrets())
    with pytest.raises(RequestCaptured):
        if entrypoint == "stream":
            await anext(provider.stream(context))
        else:
            await provider.realize(context)
    system, dialogue = normalize(capture[0])
    assert evidence in system
    assert ("AMORA CORE EVIDENCE" if compact else "fiction_continuity") in system
    assert all(evidence not in text for _, text in dialogue)
    if compact:
        assert len(system) < 1800
        assert [role for role, _ in dialogue] == ["user"]
