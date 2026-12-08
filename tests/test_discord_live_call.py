import base64
import json
import logging
from uuid import UUID
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.audio.models import Transcript
from amora.messaging import live_call_routes as live_call
from test_altare_combined import bundle, production
from test_discord_owner_voice import core
from test_discord_voice_ingress import ogg

GUILD = "222222222222222222"
CHANNEL = "333333333333333333"
OWNER = "111111111111111111"
TOKEN = "fixture-messaging-token-for-discord-live"
URL = "/v1/messaging/worker/discord-call-turn"


@pytest.fixture
def live(core, monkeypatch):
    for key, value in {
        "AMORA_MESSAGING_SERVICE_TOKEN": TOKEN,
        "AMORA_DISCORD_VOICE_PILOT_ENABLED": "1",
        "AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED": "1",
        "DISCORD_TEST_GUILD_ID": GUILD,
        "AMORA_DISCORD_VOICE_PILOT_GUILD_ID": GUILD,
        "AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID": CHANNEL,
        "AMORA_DISCORD_VOICE_PILOT_OWNER_ID": OWNER,
    }.items():
        monkeypatch.setenv(key, value)
    with TestClient(create_api(core)) as client:
        yield client, {"Authorization": f"Bearer {TOKEN}"}


def payload(**changes):
    return {
        "actor_id": OWNER, "guild_id": GUILD, "channel_id": CHANNEL,
        "account_scope": "primary", "session_id": "986b4750-f48c-4bf9-917e-324611b94989", "opus_base64": base64.b64encode(ogg()).decode(), **changes,
    }


def test_disabled_wrong_role_scope_owner_or_channel_and_malformed_opus_never_transcribe(live, core, monkeypatch):
    async def fail(*args):
        pytest.fail("Audio not authorized for STT")
    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", fail)
    client, headers = live
    assert client.post(URL, json=payload(), headers={
        "Authorization": "Bearer " + core.secrets.get("LOCAL_API_TOKEN"),
    }).status_code == 403
    for changes in [
        {"account_scope": "other"}, {"guild_id": OWNER}, {"channel_id": OWNER}, {"actor_id": CHANNEL}
    ]:
        assert client.post(URL, json=payload(**changes), headers=headers).status_code == 403
    assert client.post(URL, json=payload(opus_base64=base64.b64encode(ogg(7 * 48000)).decode()),
                       headers=headers).status_code == 400
    monkeypatch.delenv("AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED")
    assert client.post(URL, json=payload(), headers=headers).status_code == 403


def test_altare_bundle_authorized_owner_reaches_pcm(core, monkeypatch):
    # Exercise the hosted child-process split, not a manually populated Core.
    source = production(
        AMORA_MESSAGING_SERVICE_TOKEN=TOKEN,
        AMORA_DISCORD_VOICE_PILOT_ENABLED="1",
        AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED="1",
        DISCORD_TEST_GUILD_ID=GUILD,
        AMORA_DISCORD_VOICE_PILOT_GUILD_ID=GUILD,
        AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID=CHANNEL,
        AMORA_DISCORD_VOICE_PILOT_OWNER_ID=OWNER,
    )
    for key in source:
        monkeypatch.delenv(key, raising=False)
    _, core_env, worker_env = bundle.prepare(source)
    for key, val in core_env.items():
        monkeypatch.setenv(key, val)

    async def transcribe(*args, **kwargs):
        return Transcript(text="Oi.", provider="fixture", model="fixture")

    async def cognition(*args, **kwargs):
        return SimpleNamespace(speech_text="Oi.", display_text="Oi.")

    async def fish(*args, **kwargs):
        yield b"12"

    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", transcribe)
    monkeypatch.setattr(core.cognition, "respond", cognition)
    monkeypatch.setattr(live_call, "fish_pcm", fish)
    headers = {"Authorization": "Bearer " + worker_env["AMORA_MESSAGING_SERVICE_TOKEN"]}
    with TestClient(create_api(core)) as client:
        response = client.post(URL, json=payload(channel_id=GUILD), headers=headers)
        assert response.status_code == 403
        response = client.post(URL, json=payload(), headers=headers)
        assert response.status_code == 200
        assert response.content == b"12"


def test_route_uses_canonical_cognition_and_streams_pcm_without_text_outbox(live, core, monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=live_call.__name__)
    async def transcribe(self, received, *, duration_seconds):
        assert duration_seconds == 1.0
        assert received == ogg()
        return Transcript(text="Oi Amora.", provider="fixture", model="fixture")

    async def cognition(request, *, on_segment):
        assert request.text == "Oi Amora."
        assert request.speaker_id == "PERSON_BK"
        assert request.metadata["interaction_mode"] == "live_call"
        assert on_segment is None
        assert request.session_id.startswith("DISCORD_OWNER_CALL:")
        return SimpleNamespace(speech_text="Cheguei. Tudo bem?", display_text="Cheguei. Tudo bem?")

    async def fish(core, client, text):
        assert text == "Cheguei. Tudo bem?"
        yield b"11"
        yield b"22"

    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", transcribe)
    monkeypatch.setattr(core.cognition, "respond", cognition)
    monkeypatch.setattr(live_call, "fish_pcm", fish)
    client, headers = live
    with client.stream("POST", URL, json=payload(), headers=headers) as response:
        assert response.status_code == 200
        assert response.headers["x-amora-pcm"] == "s16le/44100/1"
        assert response.headers["cache-control"] == "no-store"
        response_trace_id = response.headers["x-amora-call-trace-id"]
        assert b"".join(response.iter_bytes()) == b"1122"

    stage_fields = {
        "discord_live_call_stt_result": "transcription_ms",
        "discord_live_call_response_ready": "response_ms",
        "discord_live_call_first_pcm": "fish_first_pcm_ms",
    }
    records = [r for r in caplog.records if r.name == live_call.__name__]
    assert [r.message for r in records] == list(stage_fields)
    trace_ids = {r.call_trace_id for r in records}
    assert len(trace_ids) == 1
    trace_id = trace_ids.pop()
    assert UUID(hex=trace_id).version == 4
    assert response_trace_id == trace_id
    for record in records:
        assert getattr(record, stage_fields[record.message]) >= 0
        for sensitive in (OWNER, GUILD, CHANNEL, payload()["session_id"],
                          "Oi Amora.", "Cheguei. Tudo bem?", TOKEN, payload()["opus_base64"]):
            assert sensitive not in repr(vars(record))


@pytest.mark.asyncio
async def test_fish_requests_only_free_model_and_current_voice_override(core, monkeypatch):
    monkeypatch.setenv("AMORA_FISH_REFERENCE_ID", "fixture-v2-reference")
    old_get = core.secrets.get
    monkeypatch.setattr(core.secrets, "get",
                        lambda key: {"FISH_API_KEY": "fixture-key", "FISH_REFERENCE_ID": "old-v1"}.get(key) or old_get(key))
    calls = []

    def handler(request):
        calls.append(request)
        req = json.loads(request.content)
        assert request.headers["model"] == "s3-pro-free"
        assert req["reference_id"] == "fixture-v2-reference"
        assert req["format"] == "pcm" and req["sample_rate"] == 44100
        assert req["latency"] == "balanced"
        return httpx.Response(200, content=b"\0\0")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert [c async for c in live_call.fish_pcm(core, client, "Olá.")] == [b"\0\0"]
    assert len(calls) == 1


def test_whole_final_text_is_checked_before_any_fish_request(live, core, monkeypatch):
    monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", '["chave privada"]')
    async def transcribe(*args, **kwargs):
        return Transcript(text="Oi.", provider="fixture", model="fixture")

    async def cognition(*args, **kwargs):
        return SimpleNamespace(speech_text="Isso é uma chave privada.", display_text="Pronto.")

    async def blocked(*args):
        pytest.fail("A protected literal must never be sent to Fish")
        yield b""

    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", transcribe)
    monkeypatch.setattr(core.cognition, "respond", cognition)
    monkeypatch.setattr(live_call, "fish_pcm", blocked)
    client, headers = live
    assert client.post(URL, json=payload(), headers=headers).content == b""

    # Maximum legitimate body size remains under the real middleware cap.
    # This payload is admitted to the route, and invalid media is rejected there.
    large = base64.b64encode(bytes(live_call.CAP)).decode()
    refused = client.post(URL, json=payload(opus_base64=large), headers=headers)
    assert refused.status_code == 400 and refused.json()["detail"] == "DISCORD_LIVE_CALL_AUDIO_INVALID"


def stt_segment(text="Oi.", **change):
    return {"text": text, "start": 0.04, "end": 0.36, "avg_logprob": -0.20,
            "no_speech_prob": 0.05, "compression_ratio": 0.5, **change}


@pytest.mark.asyncio
@pytest.mark.parametrize("text,segments,accepted", [
    ("Oi.", [stt_segment()], "Oi."),
    ("Obrigado.", [stt_segment("Obrigado.")], "Obrigado."),
    ("Obrigado.", [stt_segment("Obrigado.", no_speech_prob=0.38, avg_logprob=-0.4)], ""),
    ("Obrigado.", [stt_segment("Obrigado.", avg_logprob=-0.92)], ""),
    ("Obrigado.", [stt_segment("Obrigado.", end=3.1)], ""),
    ("Obrigado.", [], ""),
    ("Obrigado.", [stt_segment("Obrigado.", no_speech_prob="NaN")], ""),
    ("Oi. Obrigado.", [stt_segment()], ""),
    ("Oi. Obrigado.", [stt_segment(), stt_segment("Obrigado.", start=0.4, end=0.8,
                                                 no_speech_prob=0.41)], ""),
    ("Onde tá a chave?", [stt_segment("Onde tá a chave?", end=0.90)], "Onde tá a chave?"),
])
async def test_live_stt_requires_timed_evidence_without_banning_real_words(text, segments, accepted):
    def groq(request):
        assert b'name="prompt"' not in request.content
        assert b'name="timestamp_granularities[]"' in request.content
        assert b'name="language"\r\n\r\npt' in request.content
        return httpx.Response(200, json={"text": text, "segments": segments})
    secrets = {"GROQ_API_KEY": "test-stt-only"}
    stt = live_call.GroqWhisperSTT(secrets, transport=httpx.MockTransport(groq))
    result = await stt.transcribe_live_discord_opus(ogg(), duration_seconds=1.0)
    assert result.text == accepted


def test_unclear_transcript_never_reaches_conversation(live, core, monkeypatch):
    async def transcribe(*args, **kwargs):
        return Transcript(text="", provider="fixture", model="fixture",
                          provider_metadata={"rejection_reason": "UNCLEAR_SPEECH"})

    async def no_cognition(*args, **kwargs):
        pytest.fail("Rejected STT cannot become a user turn")

    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", transcribe)
    monkeypatch.setattr(core.cognition, "respond", no_cognition)
    client, headers = live
    response = client.post(URL, json=payload(), headers=headers)
    assert response.status_code == 204
    assert "x-amora-call-trace-id" not in response.headers


def test_stt_unavailable_records_category_and_releases_call_turn(live, monkeypatch, caplog):
    from amora.audio.stt import SttRateLimitedError

    async def rate_limited(*args, **kwargs):
        raise SttRateLimitedError("test-only private error", retry_after="100")

    monkeypatch.setattr(live_call.GroqWhisperSTT, "transcribe_live_discord_opus", rate_limited)
    client, headers = live
    response = client.post(URL, json=payload(), headers=headers)
    assert response.status_code == 503
    assert response.json() == {"detail": "DISCORD_LIVE_CALL_STT_UNAVAILABLE"}
    records = [r for r in caplog.records if r.message == "discord_live_call_stt_unavailable"]
    assert len(records) == 1 and records[0].stt_failure == "quota"
    assert records[0].call_trace_id == response.headers["x-amora-call-trace-id"]
    assert "test-only private error" not in caplog.text
