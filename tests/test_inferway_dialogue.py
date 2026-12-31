from datetime import datetime, timezone
from uuid import uuid4

import pytest

from amora.cognition.models import CognitiveContext
from amora.cognition.providers import ProviderError
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.events import PrivacyScope
from amora.models import TaskClass


class Secret:
    def get(self, name):
        assert name == "INFERWAY_API_KEY"
        return "fake-test-value"


def context(**overrides):
    return CognitiveContext(**{
        "turn_id": uuid4(), "created_at": datetime.now(timezone.utc),
        "speaker_id": "PERSON_BK", "target_id": "ENTITY_AMORA",
        "user_text": "A Joana me disse: «Você viu meu mapa?»",
        "remote_processing_allowed": True,
        "expression_profile": "amora-v3",
        **overrides,
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("status,model,finish", [
    (200, InferwayCognitiveProvider.MODEL, "stop"),
    (200, "not-the-requested-model", "stop"),
    (200, InferwayCognitiveProvider.MODEL, "length"),
    (429, InferwayCognitiveProvider.MODEL, "stop"),
    (402, InferwayCognitiveProvider.MODEL, "stop"),
])
async def test_inferway_full_prompt_and_pinned_model(monkeypatch, status, model, finish):
    import json
    import httpx
    from amora.cognition.expressive_profile import profile_text

    async def send(client, url, *, headers, json):
        assert url == InferwayCognitiveProvider.API_URL
        assert json["model"] == "qwen/qwen4-35b-a3b-uncensored"
        assert json["reasoning_effort"] == "none"
        assert json["max_tokens"] == 320
        assert headers == {"Authorization": "Bearer fake-test-value"}
        assert not client.follow_redirects
        sent = json["messages"]
        assert sent[0]["role"] == "system" and profile_text("amora-v3") in sent[0]["content"]
        assert "meu mapa" not in sent[0]["content"]
        assert "meu mapa" in sent[-1]["content"] and "fala anterior" in sent[1]["content"]
        assert json["response_format"]["type"] == "json_schema"
        return httpx.Response(status, headers={"retry-after": "42"}, json={
            "model": model, "choices": [{"finish_reason": finish, "message": {
                "content": '{"moves":[{"kind":"answer_question","text":"Era da Joana."}],"closing":"statement"}'
            }}], "usage": {"prompt_tokens": 11000, "completion_tokens": 24},
        })

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    p = InferwayCognitiveProvider(Secret())
    assert p.descriptor.model == "qwen/qwen4-35b-a3b-uncensored"
    ctx = context(recent_messages=[{"speaker_id": "PERSON_BK", "text": "fala anterior"}])
    if status == 200 and model == p.MODEL and finish == "stop":
        result = await p.realize(ctx)
        assert result["moves"][0]["text"] == "Era da Joana."
        assert result["_usage"]["input_tokens"] == 11000
    else:
        with pytest.raises(ProviderError) as error:
            await p.realize(ctx)
        if status == 429:
            assert (error.value.status_code, error.value.retry_after) == (429, "42")
        if status == 402:
            assert error.value.status_code == 402


@pytest.mark.asyncio
@pytest.mark.parametrize("scope,remote", [(PrivacyScope.AUTH, True), (PrivacyScope.SECRET, True),
                                         (PrivacyScope.PRIVATE, True), (PrivacyScope.PERSONAL, False)])
async def test_inferway_refuses_unauthorized_context_before_http(scope, remote):
    with pytest.raises(ProviderError, match="not authorized"):
        await InferwayCognitiveProvider(Secret()).realize(
            context(privacy_scope=scope, remote_processing_allowed=remote))


def test_core_inferway_route_is_social_only(tmp_path, monkeypatch):
    from amora.app import AmoraCore

    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    for name in ("INFERWAY_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "NUMES_API_KEY"):
        monkeypatch.setenv("AMORA_SECRET_" + name, "synthetic")
    core = AmoraCore.bootstrap()
    try:
        route = core.cognition.router
        ranked = lambda **kw: [d.name for d in route.ranked_candidates(TaskClass.SOCIAL_DIALOGUE, **kw)]
        assert ranked(require_structured_output=True) == ["inferway", "groq", "gemini"]
        assert ranked(excluded_names={"inferway"}) == ["groq", "gemini"]
        assert ranked(excluded_names={"inferway", "groq"}) == ["gemini"]
        assert ranked(remote_processing_allowed=False) == []
        assert "inferway" not in [d.name for d in route.ranked_candidates(TaskClass.REASONING)]
    finally:
        core.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail,expected", [
    (set(), ["inferway"]),
    ({"inferway"}, ["inferway", "groq"]),
    ({"inferway", "groq"}, ["inferway", "groq", "gemini"]),
])
async def test_core_tries_the_exact_chain_and_persists_only_final_reply(tmp_path, monkeypatch, fail, expected):
    from amora.app import AmoraCore
    from amora.cognition import CognitiveRequest
    from amora.cognition.providers_identity import GeminiCognitiveProvider, GroqCognitiveProvider

    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    for key in ("INFERWAY_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv("AMORA_SECRET_" + key, "fake-test-value")
    calls = []

    async def realize(self, ctx):
        name = self.descriptor.name
        calls.append(name)
        assert ctx.user_text == "De quem era o mapa?"
        if name in fail:
            raise ProviderError("synthetic quota", status_code=429, retry_after="600")
        return {"moves": [{"kind": ctx.dialogue_plan["response_moves"][0], "text": "Era da Joana."}],
                "closing": "statement"}

    for provider in (InferwayCognitiveProvider, GeminiCognitiveProvider, GroqCognitiveProvider):
        monkeypatch.setattr(provider, "realize", realize)
    core = AmoraCore.bootstrap()
    try:
        req = CognitiveRequest(text="De quem era o mapa?", speaker_id="PERSON_BK",
            target_id="ENTITY_AMORA", privacy_scope=PrivacyScope.PERSONAL,
            remote_processing_allowed=True, metadata={"test_mode": True, "surface": "platform_messaging"})
        plan = await core.cognition.respond(req)
        assert calls == expected
        assert plan.provider == expected[-1]
        assert plan.speech_segments == ["Era da Joana."]
    finally:
        core.close()


@pytest.mark.asyncio
async def test_inferway_reuses_lifespan_client_and_closes_it(monkeypatch):
    import httpx

    clients = []

    async def send(client, url, **kwargs):
        clients.append(client)
        assert client.timeout.connect == 8.0
        assert client.timeout.read == 25.0
        return httpx.Response(200, json={"model": InferwayCognitiveProvider.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    provider = InferwayCognitiveProvider(Secret())
    await provider.start_transport()
    try:
        await provider.realize(context())
        await provider.realize(context())
        assert clients[0] is clients[1]
        assert not clients[0].is_closed
    finally:
        await provider.stop_transport()
    assert clients[0].is_closed


def test_api_lifespan_owns_inferway_transport(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from amora.api import create_api
    from amora.app import AmoraCore

    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "synthetic-offline")
    core = AmoraCore.bootstrap()
    provider = core.cognition._providers["inferway"]
    try:
        with TestClient(create_api(core)):
            client = provider._http_client
            assert client is not None and not client.is_closed
        assert client.is_closed
        assert provider._http_client is None
    finally:
        core.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ask, reflective, expected_closing", [
    (False, False, ["none", "statement"]),
    (True, False, ["none", "statement", "question"]),
    (False, True, ["none", "statement", "question"]),
])
async def test_inferway_schema_does_not_offer_forbidden_question_closing(monkeypatch, ask, reflective, expected_closing):
    import httpx
    async def send(client, url, *, headers, json):
        schema = json["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["closing"]["enum"] == expected_closing
        return httpx.Response(200, json={"model": InferwayCognitiveProvider.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content":
             '{"moves":[{"kind":"answer_question","text":"Paris."}],"closing":"statement"}'}}]})
    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    p = InferwayCognitiveProvider(Secret())
    await p.realize(context(dialogue_plan={"ask_followup": ask, "allow_reflective_question": reflective,
        "act": "answer_question", "closing_mode": "natural", "response_moves": ["answer_question"]}))


@pytest.mark.asyncio
async def test_inferway_long_memory_reply_uses_certified_wire_without_extra_calls(monkeypatch):
    """Fictional 12k-token input; production wire must not omit the C5 parameter."""
    import httpx
    from amora.cognition.context_budget import estimate_payload

    calls = []
    async def send(client, url, *, headers, json):
        calls.append(url)
        assert json["reasoning_effort"] == "none"
        assert json["max_tokens"] == 320
        assert 10000 <= estimate_payload(json) <= 16000
        return httpx.Response(200, json={
            "model": InferwayCognitiveProvider.MODEL,
            "choices": [{"finish_reason": "stop", "message": {
                "content": '{"moves":[{"kind":"answer_question","text":"O mapa era da Joana."}],"closing":"statement"}'
            }}], "usage": {"prompt_tokens": 11897, "completion_tokens": 55},
        })

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    result = await InferwayCognitiveProvider(Secret()).realize(context(
        token_budget=20000,
        recent_messages=[{"speaker_id": "PERSON_BK", "text": "contexto fictício " * 1000}],
        dialogue_plan={"depth": "medium"},
    ))
    assert result["moves"][0]["text"] == "O mapa era da Joana."
    assert len(calls) == 1


@pytest.mark.parametrize("has_inferway", [True, False])
def test_unverified_groq_dialogue_fallback_can_be_blocked_without_revoking_credentials(
        tmp_path, monkeypatch, has_inferway):
    from amora.app import AmoraCore

    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_BLOCK_GROQ_DIALOGUE_FALLBACK", "1")
    monkeypatch.setenv("AMORA_SECRET_GROQ_API_KEY", "synthetic")
    monkeypatch.setenv("AMORA_SECRET_GEMINI_API_KEY", "synthetic")
    if has_inferway:
        monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "synthetic")
    else:
        monkeypatch.delenv("AMORA_SECRET_INFERWAY_API_KEY", raising=False)
    core = AmoraCore.bootstrap()
    try:
        ranked = lambda **kw: [d.name for d in core.cognition.router.ranked_candidates(
            TaskClass.SOCIAL_DIALOGUE, require_structured_output=True, **kw)]
        assert ranked() == (["inferway", "gemini"] if has_inferway else ["gemini"])
        assert ranked(excluded_names={"inferway"}) == ["gemini"]
        assert ranked(excluded_names={"inferway", "gemini"}) == []
        assert core.secrets.get("GROQ_API_KEY") == "synthetic"
        assert core.cognition.router.descriptor("groq") is not None
    finally:
        core.close()
