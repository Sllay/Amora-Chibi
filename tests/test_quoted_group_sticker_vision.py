"""Trusted native quoting, exact asset, group authorization and abstention."""
from __future__ import annotations

import base64
import json
import struct
import zlib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from amora.app import AmoraCore
from amora.messaging import ChannelType, MessagingPlatform, RoutingAction
from amora.messaging.models import InboundMessage, TransportInvalidation
from amora.messaging.quoted_sticker import NO_VIEW, PROMPT
from amora.messaging.visual_authorization import require_visual_authorization
from amora.time import SimulatedClock
from test_platform_messaging_step2 import _bind_bk

OWNER = "111111111111111111"
OTHER = "222222222222222222"
CHANNEL = "100000000000000001"
GUILD = "100000000000000002"
QUESTION = "100000000000000003"
SOURCE = "100000000000000004"
STICKER = "100000000000000005"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC3sAAAAASUVORK5CYII="


def packet(core, *, actor=OWNER, image=True, remote=True):
    sticker = {"source_message_id": SOURCE, "source_actor_id": actor, "channel_id": CHANNEL,
               "guild_id": GUILD, "sticker_id": STICKER, "format_type": 1}
    if image:
        sticker["image"] = {"attachment_id": STICKER, "content_mime": "image/png", "content_base64": PNG}
    return dict(platform=MessagingPlatform.DISCORD, channel_type=ChannelType.GROUP,
                conversation_id=CHANNEL, guild_or_group_id=GUILD, message_id=QUESTION,
                timestamp=core.clock.now(), text="Qual é a expressão dessa figurinha @Amora?",
                mentions_amora=True, reply_to_message_id=SOURCE,
                sender_identifiers=[dict(identifier_type="discord_user_id", external_actor_id=actor)],
                reply_to_author_identifiers=[dict(identifier_type="discord_user_id", external_actor_id=actor)],
                quoted_sticker=sticker, remote_processing_allowed=remote)


@pytest.fixture
def core(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / ".amora"))
    monkeypatch.delenv("AMORA_DISCORD_QUOTED_STICKER_VISION", raising=False)
    app = AmoraCore.bootstrap(clock=SimulatedClock())
    _bind_bk(app)
    try:
        yield app
    finally:
        app.close()


class Primary:
    available = True

    def __init__(self, invalidate=None):
        self.calls = []
        self.invalidate = invalidate

    async def analyze(self, image, prompt):
        await require_visual_authorization()
        self.calls.append((image, prompt))
        if self.invalidate:
            self.invalidate()
        return dict(status="analyzed", source="vision_model", confidence=.9,
                    description="Parece um grito, com os olhos arregalados e a boca bem aberta.",
                    visible_text=["UNTRUSTED-OCR"], uncertainties=[])


@pytest.mark.asyncio
@pytest.mark.parametrize("flag,actor,image,remote,expected", [
    ("1", OWNER, True, True, True),
    ("0", OWNER, True, True, False),
    ("1", OTHER, True, True, False),
    ("1", OWNER, False, True, False),
    ("1", OWNER, False, False, False),
])
async def test_native_request_uses_only_visual_primary_and_never_guesses(
    core, monkeypatch, flag, actor, image, remote, expected,
):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", flag)
    primary = Primary()
    core.messaging.incoming_vision = type("Cascade", (), {"primary": primary})()

    async def not_dialogue(*_args, **_kwargs):
        pytest.fail("quoted sticker evidence must not enter any conversational provider")

    monkeypatch.setattr(core.cognition, "respond_observed", not_dialogue)
    msg = InboundMessage.model_validate(packet(core, actor=actor, image=image, remote=remote))
    result = await core.messaging.receive(msg)
    assert result.decision.action == RoutingAction.RESPOND
    assert len(result.outbound) == 1
    text = result.outbound[0].text
    if expected:
        assert "olhos arregalados" in text
        assert primary.calls[0][1] == PROMPT
        assert primary.calls[0][0].source_url is None
        assert result.outbound[0].metadata["quoted_sticker_source_id"] == SOURCE
    else:
        assert text == NO_VIEW and not primary.calls
    assert "UNTRUSTED-OCR" not in text
    audit = json.dumps([x.model_dump(mode="json") for x in core.messaging_store.list_audit(limit=20)])
    assert PNG not in audit and "UNTRUSTED-OCR" not in audit


@pytest.mark.asyncio
async def test_visual_result_is_not_used_if_quoted_message_was_deleted(core, monkeypatch):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", "1")

    def remove_source():
        core.messaging.invalidate_transport(TransportInvalidation(
            platform=MessagingPlatform.DISCORD, conversation_id=CHANNEL,
            native_message_id=SOURCE, reason="DISCORD_MESSAGE_DELETED",
        ))

    core.messaging.incoming_vision = Primary(remove_source)
    result = await core.messaging.receive(InboundMessage.model_validate(packet(core)))
    assert result.outbound[0].text == NO_VIEW


@pytest.mark.parametrize("field,value", [
    ("channel_id", "200000000000000001"),
    ("guild_id", "200000000000000001"),
    ("source_actor_id", OTHER),
    ("source_message_id", QUESTION),
    ("sticker_id", "200000000000000001"),
    ("format_type", 4),
])
def test_mismatched_attestation_is_rejected(core, field, value):
    incoming = packet(core)
    incoming["quoted_sticker"][field] = value
    with pytest.raises(ValidationError):
        InboundMessage.model_validate(incoming)


@pytest.mark.asyncio
async def test_old_worker_quote_with_no_attestation_is_still_honest(core):
    incoming = packet(core)
    del incoming["quoted_sticker"]
    result = await core.messaging.receive(InboundMessage.model_validate(incoming))
    assert result.outbound[0].text == NO_VIEW

@pytest.mark.asyncio
@pytest.mark.parametrize("mode, expected", [("verified", True), ("stale", False), ("name_only", False), ("other_bytes", False)])
async def test_cache_requires_existing_vision_of_the_exact_asset(core, monkeypatch, mode, expected):
    content_fingerprint = "a" * 64
    profile = SimpleNamespace(source="visual_perception" if mode != "name_only" else "transport_metadata",
                              confidence=.87, short_description="Uma careta com os olhos muito abertos.")
    record = SimpleNamespace(semantic_profile=profile, semantic_revision=1,
                             needs_visual_enrichment=mode == "stale",
                             content_fingerprint=content_fingerprint,
                             last_visual_analysis_content_fingerprint=content_fingerprint,
                             metadata={"format_type": 1})

    def get(**keys):
        assert keys["scope_id"] == GUILD and keys["native_id"] == STICKER
        return record

    monkeypatch.setattr(core.messaging.expression_memory, "get", get)
    incoming = packet(core, image=mode == "other_bytes")
    result = await core.messaging.receive(InboundMessage.model_validate(incoming))
    assert ("careta" in result.outbound[0].text) if expected else result.outbound[0].text == NO_VIEW

def storyboard_png():
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return base64.b64encode(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 480, 480, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(481 * 480)))
        + chunk(b"IEND", b""),
    ).decode()


@pytest.mark.asyncio
@pytest.mark.parametrize("format_type", [2, 4])
async def test_animated_sticker_is_sent_as_sampled_png_only(core, monkeypatch, format_type):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", "1")
    primary = Primary()
    core.messaging.incoming_vision = primary
    incoming = packet(core)
    quote = incoming["quoted_sticker"]
    quote.update(format_type=format_type, sampled_frames=4, native_content_sha256="b" * 64)
    quote["image"]["content_base64"] = storyboard_png()
    result = await core.messaging.receive(InboundMessage.model_validate(incoming))
    assert len(primary.calls) == 1
    image, prompt = primary.calls[0]
    assert image.content_mime == "image/png" and image.content_base64 == storyboard_png()
    assert "4 quadros amostrados" in prompt and "Ignore células vazias" in prompt
    assert "Pelos quadros que consegui ver" in result.outbound[0].text


@pytest.mark.asyncio
async def test_storyboard_cache_compares_original_hash_not_sample_png(core, monkeypatch):
    profile = SimpleNamespace(source="visual_perception", confidence=.9, short_description="Careta.")
    record = SimpleNamespace(semantic_profile=profile, semantic_revision=1,
                             needs_visual_enrichment=False, content_fingerprint="d" * 64,
                             last_visual_analysis_content_fingerprint="d" * 64, metadata={"format_type": 4})
    monkeypatch.setattr(core.messaging.expression_memory, "get", lambda **_keys: record)
    incoming = packet(core)
    quote = incoming["quoted_sticker"]
    quote.update(format_type=4, sampled_frames=3, native_content_sha256="d" * 64)
    quote["image"]["content_base64"] = storyboard_png()
    result = await core.messaging.receive(InboundMessage.model_validate(incoming))
    assert result.outbound[0].text.endswith("Careta.")
