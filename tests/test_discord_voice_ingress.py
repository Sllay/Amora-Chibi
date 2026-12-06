import base64
import struct

import pytest
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.audio.models import Transcript
from amora.messaging.discord_voice import VOICE_REQUEST
from amora.messaging.discord_voice_ingress import NOTE_OK, VOICE_INGEST, opus_duration
from amora.messaging.models import InboundMessage
from test_discord_owner_voice import core, incoming


def ogg(samples=48_000):
    def page(flags, granule, index, body):
        return struct.pack("<4sBBQIIIBB", b"OggS", 0, flags, granule, 72, index, 0, 1, len(body)) + body
    return (page(2, 0, 0, b"OpusHead\x01\x01" + bytes(9))
            + page(0, 0, 1, b"OpusTags" + bytes(8))
            + page(4, samples, 2, b"\xf8\xff\xfe"))


def test_opus_guard():
    good = ogg()
    assert opus_duration(good) == 1
    assert opus_duration(good + good) is None
    assert opus_duration(good[:-1]) is None
    assert opus_duration(ogg(samples=60 * 48_000 + 1)) is None
    assert opus_duration(b"not audio") is None


@pytest.fixture
def pilot(core, monkeypatch):
    from amora.messaging import discord_voice_ingress
    token = "fixture-messaging-token-discord-voice-minimum"
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", token)
    monkeypatch.setenv("AMORA_DISCORD_DM_AUDIO", "1")
    monkeypatch.delenv("AMORA_DISCORD_OWNER_VOICE")
    calls = []

    async def transcribe(_self, audio):
        calls.append(audio)
        return Transcript(text="Me conta uma curiosidade sobre o mar.", provider="fixture", model="fixture")

    monkeypatch.setattr(discord_voice_ingress.GroqWhisperSTT, "transcribe_discord_opus", transcribe)
    with TestClient(create_api(core)) as client:
        yield client, {"Authorization": f"Bearer {token}"}, calls


def voice_payload(core, *, owner=True, message_id="111111111111111112"):
    data = incoming(core, message_id, "placeholder", owner=owner).model_dump(mode="json")
    data.update(text="", conversation_id="111111111111111113", native_message_id=data["message_id"])
    asset = "111111111111111114"
    data["attachments"] = [{"attachment_id": asset, "media_type": "audio/ogg", "size_bytes": len(ogg())}]
    data["incoming_voice_note"] = {
        "attachment_id": asset, "duration_seconds": 1, "content_base64": base64.b64encode(ogg()).decode(),
    }
    return data


def test_native_note_routes_transcript_into_existing_voice_claim(core, pilot, monkeypatch):
    from amora.messaging import discord_voice
    from amora.messaging.models import MessagingPlatform
    from test_cloud_voice import _wav

    client, headers, calls = pilot
    path = "/v1/messaging/worker/inbound"
    data = voice_payload(core)
    assert "incoming_voice_note" not in InboundMessage.model_validate(data).model_dump()
    out = client.post(path, headers=headers, json=data)
    assert out.status_code == 200, out.text
    item = out.json()["outbound"][0]
    assert item["metadata"][VOICE_REQUEST] is True
    assert item["metadata"][VOICE_INGEST] == NOTE_OK
    assert client.post(path, headers=headers, json=data).json()["outbound"][0]["id"] == item["id"]
    assert calls == [ogg()]
    audit = core.messaging_store.get_audit(platform=MessagingPlatform.DISCORD,
        account_scope="primary", conversation_id=data["conversation_id"], message_id=data["message_id"])
    assert audit.text == "Me conta uma curiosidade sobre o mar."
    assert audit.metadata[VOICE_INGEST] == NOTE_OK
    assert "content_base64" not in audit.model_dump_json()
    claimed = core.messaging_store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")[0]
    monkeypatch.setattr(discord_voice, "render_attachment", lambda item, secrets: _wav())
    voice = client.post(f"/v1/messaging/worker/outbound/{claimed.id}/discord-voice", headers=headers,
        json={"account_scope": "primary", "lease": claimed.metadata["discord_voice_lease"]})
    assert voice.status_code == 200 and voice.content[:4] == b"RIFF"


def test_rejects_unauthorized_and_unbound_before_transcribing(core, pilot, monkeypatch):
    client, headers, calls = pilot
    path = "/v1/messaging/worker/inbound"
    data = voice_payload(core)
    assert client.post(path, json=data, headers={
        "Authorization": "Bearer " + core.secrets.get("LOCAL_API_TOKEN")}).status_code == 403
    assert client.post(path, json=voice_payload(core, owner=False), headers=headers).status_code == 403
    assert client.post(path, json={**data, "remote_processing_allowed": False}, headers=headers).status_code == 422
    assert client.post(path, json={**data, "channel_type": "group"}, headers=headers).status_code == 422
    assert client.post(path, json={**data, "attachments": []}, headers=headers).status_code == 422
    monkeypatch.delenv("AMORA_DISCORD_DM_AUDIO")
    assert client.post(path, json=data, headers=headers).status_code == 403
    assert calls == []


def test_invalid_audio_is_not_speech(core, pilot, monkeypatch):
    client, headers, calls = pilot

    async def unexpected(*args, **kwargs):
        pytest.fail("inbound audio failure should not call cognitive generation")

    monkeypatch.setattr(core.cognition, "respond_observed", unexpected)
    data = voice_payload(core)
    data["incoming_voice_note"]["content_base64"] = "bad+"
    out = client.post("/v1/messaging/worker/inbound", headers=headers, json=data).json()["outbound"][0]
    assert calls == []
    assert "Não consegui entender" in out["text"]
    assert VOICE_REQUEST not in out["metadata"]
