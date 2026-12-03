from datetime import datetime, timezone
import json
from uuid import uuid4

import httpx
import pytest

from amora.app import AmoraCore
from amora.cognition.models import CognitiveContext
from amora.cognition.providers import ProviderError
from amora.cognition.providers_oneaiapikey import OneAIAPIKeyCognitiveProvider
from amora.cognition.provider_resilience import wrap_resilient_provider
from amora.events import PrivacyScope
from amora.models import TaskClass


def _context(scope=PrivacyScope.PUBLIC, *, allow=True):
    return CognitiveContext(
        turn_id=uuid4(), created_at=datetime.now(timezone.utc),
        speaker_id="synthetic-speaker", target_id="ENTITY_AMORA",
        user_text="Qual é a capital do Brasil?", privacy_scope=scope,
        remote_processing_allowed=allow, recent_messages=[{"text": "PRIVATE_HISTORY_SENTINEL"}],
        self_model={"current_state": {"secret": "CANON_SENTINEL"}},
        dialogue_plan={"act": "answer_question", "response_moves": ["answer_question"],
                       "objective": "PLAN_SENTINEL"},
    )


def _mock(monkeypatch, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw:
                        client(transport=httpx.MockTransport(handler), **kw))


def _response(*, model=OneAIAPIKeyCognitiveProvider.MODEL, headers=None):
    return httpx.Response(200, headers=headers, json={
        "model": model, "choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps({
                "moves": [{"kind": "answer_question", "text": "Brasília."}],
                "closing": "statement",
            })},
        }],
    })


@pytest.mark.asyncio
async def test_public_projection_does_not_forward_private_material(monkeypatch):
    def respond(req):
        assert str(req.url) == OneAIAPIKeyCognitiveProvider.API_URL
        assert req.headers["X-No-Log"] == "true"
        assert "X-Fallback-Models" not in req.headers
        body = json.loads(req.content)
        assert body["model"] == OneAIAPIKeyCognitiveProvider.MODEL
        assert body["response_format"] == {"type": "json_object"}
        assert body["stream"] is False
        assert body["messages"][-1]["content"] == "Qual é a capital do Brasil?"
        assert "SENTINEL" not in req.content.decode()
        assert "synthetic-speaker" not in req.content.decode()
        return _response(headers={"X-Daily-Remaining": "57"})

    _mock(monkeypatch, respond)
    result = await OneAIAPIKeyCognitiveProvider({"ONEAIAPIKEY_API_KEY": "test"}).realize(_context())
    assert result["moves"][0]["text"] == "Brasília."
    assert result["_usage"]["remaining_requests"] == 57


@pytest.mark.asyncio
@pytest.mark.parametrize(("scope", "allow"), [
    (PrivacyScope.PERSONAL, True), (PrivacyScope.SECRET, True),
    (PrivacyScope.AUTH, True), (PrivacyScope.PUBLIC, False),
])
async def test_private_or_nonconsenting_turn_never_reaches_network(monkeypatch, scope, allow):
    def forbidden(_):
        pytest.fail("must never send data")

    _mock(monkeypatch, forbidden)
    with pytest.raises(ProviderError, match="public text"):
        await OneAIAPIKeyCognitiveProvider({"ONEAIAPIKEY_API_KEY": "test"}).realize(_context(scope, allow=allow))


@pytest.mark.asyncio
@pytest.mark.parametrize("response", [
    _response(model="substitute-model"),
    _response(headers={"X-Fallback-From": "some-model"}),
    httpx.Response(429, headers={"Retry-After": "60"}),
    httpx.Response(503),
    httpx.Response(302, headers={"Location": "https://example.org"}),
])
async def test_no_local_retry_or_silent_substitution(monkeypatch, response):
    calls = []

    def respond(req):
        calls.append(req)
        return response

    _mock(monkeypatch, respond)
    wrapped = wrap_resilient_provider(OneAIAPIKeyCognitiveProvider({"ONEAIAPIKEY_API_KEY": "test"}))
    with pytest.raises(ProviderError):
        await wrapped.realize(_context())
    assert len(calls) == 1


@pytest.mark.parametrize(("enabled", "key", "expected"), [
    ("0", "test", False), ("1", "", False), ("1", "test", True),
])
def test_bootstrap_order_and_personal_isolation(tmp_path, monkeypatch, enabled, key, expected):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    monkeypatch.setenv("AMORA_ONEAIAPIKEY_PUBLIC_DIALOGUE", enabled)
    for name, value in {"NUMES": "test", "GROQ": "test", "ONEAIAPIKEY": key}.items():
        monkeypatch.setenv(f"AMORA_SECRET_{name}_API_KEY", value)
    core = AmoraCore.bootstrap()
    try:
        candidates = lambda scope: [p.name for p in core.models.ranked_candidates(
            TaskClass.SOCIAL_DIALOGUE, privacy_scope=scope, require_structured_output=True
        )]
        assert candidates(PrivacyScope.PUBLIC)[:3 if expected else 2] == (
            ["numes", "oneaiapikey", "groq"] if expected else ["numes", "groq"])
        assert candidates(PrivacyScope.PERSONAL)[:2] == ["numes", "groq"]
        assert "oneaiapikey" not in candidates(PrivacyScope.PERSONAL)
    finally:
        core.close()


@pytest.mark.asyncio
async def test_core_public_first_person_question_fails_over_from_numes_to_nvidia_deepseek(
    tmp_path, monkeypatch
):
    from amora.cognition import CognitiveRequest
    from amora.cognition.providers_numes import NumesCognitiveProvider

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    monkeypatch.setenv("AMORA_ONEAIAPIKEY_PUBLIC_DIALOGUE", "1")
    for name in ("NUMES", "GROQ", "ONEAIAPIKEY"):
        monkeypatch.setenv(f"AMORA_SECRET_{name}_API_KEY", "test")
    calls = []

    async def primary_unavailable(self, context):
        calls.append("numes")
        raise ProviderError("synthetic provider unavailable", status_code=503)

    monkeypatch.setattr(NumesCognitiveProvider, "realize", primary_unavailable)
    question = "Quantos anos eu tinha quando mudei de cidade?"

    def respond(req):
        assert str(req.url) == OneAIAPIKeyCognitiveProvider.API_URL
        calls.append("oneaiapikey")
        body = json.loads(req.content)
        assert body["messages"][-1]["content"] == question
        return httpx.Response(200, json={
            "model": OneAIAPIKeyCognitiveProvider.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "moves": [{"kind": "answer_question", "text": "Não sei a sua idade nessa época."}],
                "closing": "statement",
            })}}],
        })

    _mock(monkeypatch, respond)
    core = AmoraCore.bootstrap()
    try:
        plan = await core.cognition.respond(CognitiveRequest(
            text=question, speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
            privacy_scope=PrivacyScope.PUBLIC, remote_processing_allowed=True,
        ))
        assert calls == ["numes", "oneaiapikey"]
        assert plan.provider == "oneaiapikey"
        assert plan.speech_segments == ["Não sei a sua idade nessa época."]
    finally:
        core.close()


@pytest.mark.asyncio
async def test_verified_dm_sends_current_masked_turn_and_not_the_history(tmp_path, monkeypatch):
    from amora.cognition.providers_numes import NumesCognitiveProvider
    from test_platform_messaging_step2 import _bind_bk
    from test_reply_jobs_candidate import _dm

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    monkeypatch.setenv("AMORA_ONEAIAPIKEY_OWNER_DM", "1")
    for name in ("NUMES", "GROQ", "ONEAIAPIKEY"):
        monkeypatch.setenv(f"AMORA_SECRET_{name}_API_KEY", "test")
    calls = []

    async def fail_numes(self, context):
        calls.append("numes")
        raise ProviderError("synthetic unavailable", status_code=503)

    monkeypatch.setattr(NumesCognitiveProvider, "realize", fail_numes)

    def respond(req):
        assert str(req.url) == OneAIAPIKeyCognitiveProvider.API_URL
        calls.append("oneai")
        body = json.loads(req.content)
        assert body["messages"][-1]["content"] == "Qual sua opinião sobre meu e-mail [e-mail oculto]?"
        assert "teste@example.org" not in req.content.decode()
        assert "PERSON_BK" not in req.content.decode()
        kinds = body["messages"][0]["content"].split("Atos permitidos: ")[1].split(".")[0].split(", ")
        return httpx.Response(200, json={
            "model": OneAIAPIKeyCognitiveProvider.MODEL, "choices": [{
                "finish_reason": "stop", "message": {"content": json.dumps({
                    "moves": [{"kind": kinds[0], "text": "Uma resposta sintética."}],
                    "closing": "statement",
                })},
            }],
        })

    _mock(monkeypatch, respond)
    core = AmoraCore.bootstrap()
    _bind_bk(core)
    try:
        result = await core.messaging.receive(_dm(
            core, text="Qual sua opinião sobre meu e-mail teste@example.org?"
        ))
        assert calls == ["numes", "oneai"]
        assert result.outbound[0].metadata["provider"] == "oneaiapikey"
    finally:
        core.close()


@pytest.mark.asyncio
async def test_owner_dm_grant_does_not_trust_provider_caller_or_reuse_and_blocks_secrets(monkeypatch):
    from amora.cognition.providers_oneaiapikey import grant_verified_owner_dm

    _mock(monkeypatch, lambda _: pytest.fail("protected input must not reach network"))
    p = OneAIAPIKeyCognitiveProvider({"ONEAIAPIKEY_API_KEY": "test"}, allow_owner_dm=True)
    context = _context(PrivacyScope.PERSONAL)

    async def valid():
        return True

    async def revoked():
        return False

    with pytest.raises(ProviderError, match="verified owner"):
        await p.realize(context)
    with grant_verified_owner_dm(uuid4(), context.user_text, valid):
        with pytest.raises(ProviderError, match="verified owner"):
            await p.realize(context)
    with grant_verified_owner_dm(context.turn_id, context.user_text, revoked):
        with pytest.raises(ProviderError, match="revoked"):
            await p.realize(context)
    secret = context.model_copy(update={"user_text": "Minha senha: valor-ficticio"})
    with grant_verified_owner_dm(secret.turn_id, secret.user_text, valid):
        with pytest.raises(ProviderError, match="protected input"):
            await p.realize(secret)


@pytest.mark.asyncio
async def test_direct_cognition_api_metadata_cannot_enroll_oneai_dm(tmp_path, monkeypatch):
    from amora.cognition import CognitiveRequest
    from amora.cognition.providers_numes import NumesCognitiveProvider
    from test_messaging_lifecycle_stability import CountingStructuredProvider

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    monkeypatch.setenv("AMORA_ONEAIAPIKEY_OWNER_DM", "1")
    monkeypatch.setenv("AMORA_SECRET_NUMES_API_KEY", "test")
    monkeypatch.setenv("AMORA_SECRET_ONEAIAPIKEY_API_KEY", "test")
    monkeypatch.delenv("AMORA_SECRET_GROQ_API_KEY", raising=False)

    async def fail_numes(self, context):
        raise ProviderError("synthetic unavailable", status_code=503)

    monkeypatch.setattr(NumesCognitiveProvider, "realize", fail_numes)
    _mock(monkeypatch, lambda _: pytest.fail("caller-supplied metadata must not authorize OneAIAPIKey"))
    core = AmoraCore.bootstrap()
    core.cognition.register_provider(CountingStructuredProvider(name="safe_test_fallback"))
    try:
        result = await core.cognition.respond(CognitiveRequest(
            speaker_id="PERSON_BK", text="Quantos anos eu tinha quando mudei de cidade?",
            target_id="ENTITY_AMORA", privacy_scope=PrivacyScope.PERSONAL,
            remote_processing_allowed=True,
            metadata={"surface": "platform_messaging", "platform": "discord", "channel_type": "dm",
                      "oneai_owner_dm": True, "web_owner_verified": True},
        ))
        assert result.provider == "safe_test_fallback"
    finally:
        core.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "De zero a dez, quanto você me ama?",
    "Como você me vê e o que sente por mim?",
    "Você se considera obsessiva comigo?",
    "Como é sua personalidade quando fala comigo?",
    "Você lembra dos nossos momentos juntos?",
    "Qual foi a última coisa que você me respondeu na DM?",
])
async def test_context_dependent_owner_dm_does_not_use_stateless_vendor(text, monkeypatch):
    from amora.cognition.providers_oneaiapikey import grant_verified_owner_dm, oneai_owner_dm_candidate

    _mock(monkeypatch, lambda _: pytest.fail("context-dependent private text must not go to OneAI"))
    provider = OneAIAPIKeyCognitiveProvider({"ONEAIAPIKEY_API_KEY": "test"}, allow_owner_dm=True)
    context = _context(PrivacyScope.PERSONAL).model_copy(update={"user_text": text})

    async def valid():
        return True

    with grant_verified_owner_dm(context.turn_id, text, valid):
        assert not oneai_owner_dm_candidate(context.turn_id, text, context)
        with pytest.raises(ProviderError, match="private conversational context"):
            await provider.realize(context)


@pytest.mark.asyncio
async def test_discord_relational_dm_uses_contextful_fallback_when_numes_errors(tmp_path, monkeypatch):
    from amora.app import GroqCognitiveProvider
    from amora.cognition.providers_numes import NumesCognitiveProvider
    from test_platform_messaging_step2 import _bind_bk
    from test_reply_jobs_candidate import _dm

    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.setenv("AMORA_SOCIAL_PRIMARY", "numes")
    monkeypatch.setenv("AMORA_ONEAIAPIKEY_OWNER_DM", "1")
    for name in ("NUMES", "GROQ", "ONEAIAPIKEY"):
        monkeypatch.setenv(f"AMORA_SECRET_{name}_API_KEY", "test")
    calls = []

    async def fail_numes(self, context):
        calls.append("numes")
        raise ProviderError("synthetic unavailable", status_code=503)

    async def respond_groq(self, context):
        calls.append("groq")
        assert "OWNER_DISCORD_DM_STYLE" in context.reason_codes
        assert context.scene_visibility == "private"
        move = context.dialogue_plan["response_moves"][0]
        return {"moves": [{"kind": move, "text": "Aqui está uma reação curta e sintética."}],
                "closing": "statement"}

    monkeypatch.setattr(NumesCognitiveProvider, "realize", fail_numes)
    monkeypatch.setattr(GroqCognitiveProvider, "realize", respond_groq)
    _mock(monkeypatch, lambda _: pytest.fail("OneAI should not receive this DM"))
    core = AmoraCore.bootstrap()
    try:
        _bind_bk(core)
        result = await core.messaging.receive(_dm(core, text="De zero a dez, quanto você me ama?"))
        assert calls == ["numes", "groq"]
        assert result.outbound[0].metadata["provider"] == "groq"
    finally:
        core.close()
