from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.models import CognitiveResponsePlan
from amora.messaging import ChannelType, MessagingPlatform
from amora.messaging.discord_voice import VOICE_REQUEST, request_topic
from amora.time import SimulatedClock
from amora.voice.cloud import FishGeminiVoiceBackend
from amora.voice.local_amora import LocalVoiceUnavailable

from test_cloud_voice import FakeGemini, _utterance, _wav
from test_platform_messaging_step2 import _bind_bk, _message


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_DISCORD_OWNER_VOICE", "true")
    result = AmoraCore.bootstrap(clock=SimulatedClock())
    _bind_bk(result)

    async def fake_response(request, **kwargs):
        return CognitiveResponsePlan(turn_id=request.turn_id, display_text="O mar guarda histórias.",
                                     speech_text="O mar guarda histórias.", provider="fixture")

    async def ignore_event(*args):
        pass

    monkeypatch.setattr(result.cognition, "respond_observed", fake_response)
    monkeypatch.setattr(result.cognition, "emit_event", ignore_event)
    try:
        yield result
    finally:
        result.close()


def incoming(core, name, text, *, owner=True, dm=True, remote=True):
    return _message(
        core, message_id=name, actor_id="111111111111111111" if owner else "999999999999999999",
        channel_type=ChannelType.DM if dm else ChannelType.GROUP, mention=not dm, text=text,
    ).model_copy(update={"remote_processing_allowed": remote})


def test_explicit_parser_requires_the_current_command():
    assert request_topic("Fala em áudio!") == ""
    assert request_topic("manda o áudio") == ""
    assert request_topic("Responde em áudio: fale do mar.") == "fale do mar."
    assert request_topic('Eu disse "fala em áudio"') is None
    assert request_topic("não responde em áudio: fale do mar") is None


@pytest.mark.asyncio
async def test_only_explicit_verified_owner_dm_mints_voice_metadata(core, monkeypatch):
    text = "responde em áudio: conte uma curiosidade do mar"
    result = await core.messaging.receive(incoming(core, "yes", text))
    assert result.outbound[0].metadata[VOICE_REQUEST] is True
    duplicates = await core.messaging.receive(incoming(core, "yes", text))
    assert duplicates.outbound[0].id == result.outbound[0].id
    for name, kwargs in (("no-consent", {"remote": False}), ("room", {"dm": False}),
                         ("stranger", {"owner": False})):
        refused = await core.messaging.receive(incoming(core, name, text, **kwargs))
        assert all(VOICE_REQUEST not in item.metadata for item in refused.outbound)
    ordinary = await core.messaging.receive(incoming(core, "ordinary", "conte algo do mar"))
    assert VOICE_REQUEST not in ordinary.outbound[0].metadata
    bare = await core.messaging.receive(incoming(core, "bare", "manda o áudio"))
    assert bare.outbound[0].metadata[VOICE_REQUEST] is True
    assert bare.outbound[0].text == "Oi! Tô aqui. Tudo bem por aí?"
    monkeypatch.delenv("AMORA_DISCORD_OWNER_VOICE")
    off = await core.messaging.receive(incoming(core, "off", text))
    assert VOICE_REQUEST not in off.outbound[0].metadata


@pytest.mark.parametrize("phrase", ["responde em áudio: fala sobre o mar", "Amora mim mande um audio"])
def test_audio_route_role_claim_binary_retry_and_expiry(core, monkeypatch, phrase):
    token = "fixture-messaging-token-discord-voice-minimum"
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", token)
    headers = {"Authorization": f"Bearer {token}"}
    fixture = _wav()
    from amora.messaging import discord_voice
    calls = []

    def render(item, _):
        calls.append(item.id)
        return fixture

    monkeypatch.setattr(discord_voice, "render_attachment", render)
    with TestClient(create_api(core)) as client:
        command = incoming(core, "yes", phrase)
        out = client.post("/v1/messaging/worker/inbound", headers=headers,
                          json=command.model_dump(mode="json")).json()["outbound"][0]
        assert out["metadata"][VOICE_REQUEST] is True
        if phrase == "Amora mim mande um audio":
            assert out["text"] == "Oi! Tô aqui. Tudo bem por aí?"
        path = f'/v1/messaging/worker/outbound/{out["id"]}/discord-voice'
        data = {"account_scope": "primary", "lease": core.clock.now().isoformat()}
        assert client.post(path, json=data, headers=headers).status_code == 410
        item = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")[0]
        data["lease"] = item.metadata["discord_voice_lease"]
        assert client.post(path, json=data).status_code == 401
        admin = {"Authorization": f'Bearer {core.secrets.get("LOCAL_API_TOKEN")}'}
        assert client.post(path, json=data, headers=admin).status_code == 403
        assert client.post(path, json={**data, "account_scope": "wrong"}, headers=headers).status_code == 410
        binary = client.post(path, json=data, headers=headers)
        assert binary.status_code == 200 and binary.content == fixture
        assert binary.headers["content-type"] == "audio/wav"
        assert binary.headers["cache-control"] == "no-store"
        assert client.post(path, json=data, headers=headers).status_code == 409
        assert len(calls) == 1
        core.clock.advance(timedelta(seconds=31))
        assert client.post(path, json=data, headers=headers).status_code == 410
        assert not core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert core.messaging_store.get_outbound(item.id).status.value == "failed"


def test_discord_fish_only_cannot_use_gemini_or_return_provider_error(core):
    core.secrets.set("FISH_API_KEY", "fish-test")
    gemini = FakeGemini()

    def render(request):
        assert request.headers["model"] == "s2.1-pro-free"
        assert b'"reference_id":"existing-clone"' in request.content
        assert b'"format":"wav"' in request.content
        return httpx.Response(402, text="PRIVATE_RESPONSE_BODY")

    backend = FishGeminiVoiceBackend(core.secrets, reference_id="existing-clone",
                                    gemini=gemini, transport=httpx.MockTransport(render))
    try:
        with pytest.raises(LocalVoiceUnavailable, match="^FISH_TTS_UNAVAILABLE$"):
            backend.render_fish_only(_utterance(core))
        assert not gemini.calls
    finally:
        backend.close()


def test_audio_discarded_if_source_invalidated_during_synthesis(core, monkeypatch):
    token = "fixture-messaging-token-discord-voice-minimum"
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", token)
    from amora.messaging import discord_voice

    def render(item, _):
        core.messaging_store.cancel_outbound_by_source(
            platform=item.platform, account_scope=item.account_scope, conversation_id=item.conversation_id,
            source_message_id=item.source_message_id, reason="DISCORD_MESSAGE_DELETED",
        )
        return _wav()

    monkeypatch.setattr(discord_voice, "render_attachment", render)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_api(core)) as client:
        command = incoming(core, "to-delete", "fala em áudio: fale de um livro")
        client.post("/v1/messaging/worker/inbound", headers=headers, json=command.model_dump(mode="json"))
        item, = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        result = client.post(f"/v1/messaging/worker/outbound/{item.id}/discord-voice", headers=headers,
                             json={"account_scope": "primary", "lease": item.metadata["discord_voice_lease"]})
        assert result.status_code == 410
        assert "audio" not in result.headers["content-type"]
        assert core.messaging_store.get_outbound(item.id).status.value == "cancelled"


def test_ordinary_portuguese_address_can_ask_for_audio_without_being_a_topic():
    from amora.messaging.discord_voice import request_topic
    assert request_topic("Amora, manda o áudio aí") == ""
    assert request_topic("Fala em áudio") == ""
    assert request_topic("Amora mim mande um audio") == ""
    assert request_topic("Amora, pode me mandar um áudio?") == ""
    assert request_topic("Não me mande um áudio") is None
    assert request_topic("Ele pediu: me mande um áudio") is None
    assert request_topic("Amora, responde em áudio: me conta uma curiosidade") == "me conta uma curiosidade"
    assert request_topic("Ele falou: Amora, manda o áudio aí") is None


def test_fish_streaming_pcm_wav_is_finalized_without_relaxing_corrupt_audio_checks():
    import io
    import struct
    import wave
    from amora.messaging.discord_voice import finalize_fish_streaming_wav

    frame_count = 123
    pcm = b"\x00\x00" * frame_count
    header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 0xFFFFFF24,
        b"WAVE", b"fmt ", 16, 1, 1, 44100, 88200, 2, 16, b"data", 0xFFFFFF00)
    unfinished = header + pcm
    fixed = finalize_fish_streaming_wav(unfinished)
    with wave.open(io.BytesIO(fixed), "rb") as saved:
        assert saved.getnframes() == frame_count
        assert saved.getframerate() == 44100
        assert saved.readframes(frame_count) == pcm
    assert finalize_fish_streaming_wav(fixed) == fixed
    with pytest.raises(ValueError, match="DISCORD_VOICE_WAV_INCOMPLETE"):
        finalize_fish_streaming_wav(unfinished[:-1])
    with pytest.raises(ValueError, match="DISCORD_VOICE_WAV_INCOMPLETE"):
        finalize_fish_streaming_wav(unfinished[:40] + b"\xFF" * 4 + pcm)


def test_s3_free_only_for_opted_in_dm_audio_and_no_paid_fallback(core, monkeypatch):
    from types import SimpleNamespace
    import json
    from amora.messaging import discord_voice
    from amora.messaging.discord_voice_ingress import NOTE_OK, VOICE_INGEST

    core.secrets.set("FISH_API_KEY", "fish-test")
    gemini = FakeGemini()
    calls = []
    fail = False

    def fish(request):
        payload = json.loads(request.content)
        calls.append((request.headers["model"], payload["reference_id"], payload["latency"]))
        return httpx.Response(429 if fail else 200, content=b"" if fail else _wav())

    def backend(secrets, **kwargs):
        return FishGeminiVoiceBackend(secrets, reference_id="same-clone-v2", gemini=gemini,
                                     transport=httpx.MockTransport(fish), **kwargs)

    monkeypatch.setattr(discord_voice, "FishGeminiVoiceBackend", backend)
    note = SimpleNamespace(text="Oi, tudo bem?", created_at=core.clock.now(), metadata={VOICE_INGEST: NOTE_OK})
    command = SimpleNamespace(text=note.text, created_at=note.created_at)
    monkeypatch.setenv("AMORA_DISCORD_DM_AUDIO", "1")
    monkeypatch.delenv("AMORA_DISCORD_DM_FISH_S3_PILOT", raising=False)
    assert discord_voice.render_attachment(note, core.secrets) == _wav()
    monkeypatch.setenv("AMORA_DISCORD_DM_FISH_S3_PILOT", "1")
    assert discord_voice.render_attachment(command, core.secrets) == _wav()
    assert discord_voice.render_attachment(note, core.secrets) == _wav()
    tag = SimpleNamespace(text=note.text, created_at=note.created_at, metadata={discord_voice.VOICE_TAG: True})
    assert discord_voice.render_attachment(tag, core.secrets) == _wav()
    fail = True
    with pytest.raises(LocalVoiceUnavailable, match="^FISH_TTS_UNAVAILABLE$"):
        discord_voice.render_attachment(note, core.secrets)
    assert calls == [(model, "same-clone-v2", "balanced") for model in
                     ("s2.1-pro-free", "s2.1-pro-free", "s3-pro-free", "s3-pro-free", "s3-pro-free")]
    assert not gemini.calls


@pytest.mark.parametrize("content, expected", [
    ("Conta do mar [*audio*]  ", "Conta do mar"),
    ("Conta do mar\n[*audio*]", "Conta do mar"),
    ("Que tal?[*audio*]", "Que tal?"),
    ("[*audio*]", None),
    ("Explica [*audio*] pra mim", None),
    ('Mostra "[*audio*]"', None),
    (r"Mostra \[*audio*]", None),
])
def test_typed_audio_tag_parser(content, expected):
    from amora.messaging.discord_voice import tagged_text

    assert tagged_text(content) == expected


@pytest.mark.parametrize("dm_audio_enabled", [True, False])
def test_typed_audio_tag_goes_through_normal_reply_and_verified_claim(core, monkeypatch, dm_audio_enabled):
    from amora.messaging import discord_voice
    from amora.messaging.discord_voice_ingress import VOICE_INGEST

    token = "fixture-messaging-token-discord-voice-minimum"
    headers = {"Authorization": f"Bearer {token}"}
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", token)
    monkeypatch.setenv("AMORA_DISCORD_DM_AUDIO", "1" if dm_audio_enabled else "0")
    monkeypatch.delenv("AMORA_DISCORD_OWNER_VOICE")
    monkeypatch.setattr(discord_voice, "render_attachment", lambda *_: _wav())
    prompt = "Conta uma curiosidade sobre o mar?"
    seen = []

    async def observe(req, **kw):
        seen.append(req.text)
        return CognitiveResponsePlan(turn_id=req.turn_id, display_text="A maré subiu.", speech_text="A maré subiu.", provider="fixture")

    monkeypatch.setattr(core.cognition, "respond_observed", observe)
    path = "/v1/messaging/worker/inbound"
    with TestClient(create_api(core)) as client:
        for i, scope in enumerate(({}, {"owner": False}, {"dm": False}, {"remote": False})):
            msg = incoming(core, f"tag-{i}", prompt + " [*audio*]", **scope)
            res = client.post(path, headers=headers, json=msg.model_dump(mode="json"))
            assert res.status_code == 200, res.text
            out = res.json()["outbound"]
            selected = dm_audio_enabled and i == 0
            assert any(o["metadata"].get(VOICE_REQUEST) for o in out) == selected
            if selected:
                item = out[0]
                assert item["text"] == "A maré subiu."
                assert item["metadata"][discord_voice.VOICE_TAG] is True
                assert VOICE_INGEST not in item["metadata"]
                again = client.post(path, headers=headers, json=msg.model_dump(mode="json")).json()
                assert again["outbound"][0]["id"] == item["id"]
                claimed, = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
                binary = client.post(f"/v1/messaging/worker/outbound/{claimed.id}/discord-voice", headers=headers,
                    json={"account_scope": "primary", "lease": claimed.metadata["discord_voice_lease"]})
                assert binary.status_code == 200 and binary.content == _wav()
            if i == 0:
                assert seen == [prompt if selected else prompt + " [*audio*]"]
