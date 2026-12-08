"""Trusted native quoting, exact asset, group authorization and abstention."""
from __future__ import annotations

import base64
import io
import json
import struct
import zlib
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from amora.app import AmoraCore
from amora.messaging import ChannelType, MessagingPlatform, RoutingAction
from amora.messaging.models import InboundMessage, TransportInvalidation
from amora.messaging.quoted_sticker import NO_VIEW, NO_VIEW_CURRENT, PROMPT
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
                timestamp=core.clock.now(), text="<@100000000000000007> amora veja essa figurinha",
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


def current_packet(core, *, actor=OWNER, reply=False, attested=True, remote=True):
    incoming = packet(core, actor=actor, image=remote, remote=remote)
    asset = incoming.pop("quoted_sticker")
    asset["source_message_id"] = QUESTION
    incoming.update(
        mentions_amora=not reply, reply_to_amora=reply,
        reply_to_message_id=SOURCE if reply else None,
        reply_to_author_identifiers=(
            [{"identifier_type": "discord_user_id", "external_actor_id": "300000000000000001"}] if reply else []
        ),
        expressions=[dict(kind="sticker", native_id=STICKER, format_type=1,
                          guild_or_group_id=GUILD, name="FAKE_LAUGH_LABEL")],
        attachments=[dict(attachment_id=f"sticker:{STICKER}", media_type="application/vnd.discord.sticker",
                          filename="FAKE_LAUGH_LABEL")],
    )
    if attested:
        incoming["current_sticker"] = asset
    return incoming


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,actor,flags,attested,remote,seen", [
    (False, OWNER, ("1", "1"), True, True, True),
    (True, OWNER, ("1", "1"), True, True, True),
    (False, OTHER, ("1", "1"), True, True, False),
    (True, OWNER, ("1", "0"), True, True, False),
    (False, OWNER, ("0", "1"), True, True, False),
    (True, OWNER, ("1", "1"), False, True, False),
    (False, OWNER, ("1", "1"), True, False, False),
])
async def test_current_sticker_uses_explicit_native_attention_and_no_dialogue_or_cache_write(
    core, monkeypatch, reply, actor, flags, attested, remote, seen,
):
    for key, value in zip(("AMORA_DISCORD_QUOTED_STICKER_VISION", "AMORA_DISCORD_CURRENT_STICKER_VISION"), flags):
        monkeypatch.setenv(key, value)
    primary = Primary()
    core.messaging.incoming_vision = primary

    async def not_dialogue(*_args, **_kwargs):
        pytest.fail("visual sticker turn must not enter conversation model")

    monkeypatch.setattr(core.cognition, "respond_observed", not_dialogue)
    payload = current_packet(core, actor=actor, reply=reply, attested=attested, remote=remote)
    inbound = InboundMessage.model_validate(payload)
    result = await core.messaging.receive(inbound)
    assert len(primary.calls) == (1 if seen else 0)
    assert result.decision.action == RoutingAction.RESPOND
    text = result.outbound[0].text
    if seen:
        assert "olhos arregalados" in text and primary.calls[0][1] == PROMPT
    else:
        assert text == NO_VIEW_CURRENT
    assert "FAKE_LAUGH_LABEL" not in result.outbound[0].text
    assert "quoted_sticker_source_id" not in result.outbound[0].metadata
    assert core.messaging.expression_memory.get(
        platform=MessagingPlatform.DISCORD, account_scope="primary", scope_id=GUILD,
        kind="sticker", native_id=STICKER,
    ) is None


@pytest.mark.parametrize("part,field,value", [
    ("current_sticker", "source_message_id", SOURCE),
    ("current_sticker", "source_actor_id", OTHER),
    ("current_sticker", "channel_id", SOURCE),
    ("current_sticker", "guild_id", SOURCE),
    ("expressions", "native_id", SOURCE),
    ("expressions", "format_type", 4),
    ("attachments", "media_type", "image/png"),
])
def test_current_sticker_rejects_wrong_asset_sender_channel_or_message(core, part, field, value):
    incoming = current_packet(core)
    slot = incoming[part]
    if isinstance(slot, list):
        slot = slot[0]
    slot[field] = value
    with pytest.raises(ValidationError):
        InboundMessage.model_validate(incoming)


@pytest.mark.asyncio
async def test_current_sticker_rejects_provider_refusal_without_retry_or_fallback(core, monkeypatch):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", "1")
    monkeypatch.setenv("AMORA_DISCORD_CURRENT_STICKER_VISION", "1")
    from amora.messaging.groq_vision import GroqVisionError

    class RefusingPrimary(Primary):
        async def analyze(self, image, prompt):
            self.calls.append((image, prompt))
            raise GroqVisionError("INCOMING_VISION_REFUSAL", "test refusal")

    primary = RefusingPrimary()
    fallback = Primary()
    core.messaging.incoming_vision = SimpleNamespace(primary=primary, fallback=fallback)
    result = await core.messaging.receive(InboundMessage.model_validate(current_packet(core)))
    assert result.outbound[0].text == NO_VIEW_CURRENT
    assert len(primary.calls) == 1 and not fallback.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["quoted", "current"])
@pytest.mark.parametrize("caption", [None, "Amora ver essa figurinha"], ids=["accented", "infinitive"])
@pytest.mark.parametrize("actor,remote,flag,allowed", [
    (OWNER, True, "1", True),
    (OWNER, False, "1", False),
    (OWNER, True, "0", False),
    (OTHER, True, "1", False),
])
async def test_literal_sticker_address_uses_existing_group_floor_and_authorization(
    core, monkeypatch, kind, caption, actor, remote, flag, allowed,
):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", flag)
    monkeypatch.setenv("AMORA_DISCORD_CURRENT_STICKER_VISION", flag)
    primary = Primary()
    core.messaging.incoming_vision = primary

    async def not_dialogue(*_args, **_kwargs):
        pytest.fail("bound literal sticker evidence must not reach dialogue")

    monkeypatch.setattr(core.cognition, "respond_observed", not_dialogue)
    payload = (current_packet(core, actor=actor, remote=remote) if kind == "current"
               else packet(core, actor=actor, remote=remote, image=remote))
    payload.update(text=caption or ("Amora, o que tu vê nessa figurinha?" if kind == "quoted"
                   else "  Amora, o que você vê nesta figurinha?"), mentions_amora=False)
    result = await core.messaging.receive(InboundMessage.model_validate(payload))
    assert result.decision.action == RoutingAction.RESPOND
    assert "GROUP_EXPLICIT_VOCATIVE_AMORA" in result.decision.reason_codes
    if allowed:
        assert len(primary.calls) == 1 and primary.calls[0][1] == PROMPT
        assert "olhos arregalados" in result.outbound[0].text
        assert result.outbound[0].metadata.get("quoted_sticker_source_id") == (SOURCE if kind == "quoted" else None)
    else:
        assert not primary.calls
        assert result.outbound[0].text == (NO_VIEW_CURRENT if kind == "current" else NO_VIEW)


@pytest.mark.parametrize("builder", [packet, current_packet])
@pytest.mark.parametrize("override", [
    {"text": "Eu perguntei a Amora qual a expressão da figurinha"},
    {"text": "Amorax vê essa figurinha"},
    {"text": "ver essa figurinha"},
    {"mentioned_actor_ids": [OTHER]},
    {"conversation_id": GUILD},
])
def test_literal_address_does_not_bypass_native_binding(core, builder, override):
    payload = builder(core)
    payload.update(text="Amora, vê essa figurinha?", mentions_amora=False)
    payload.update(override)
    with pytest.raises(ValidationError):
        InboundMessage.model_validate(payload)


def dm_packet(core, *, current=True, actor=OWNER, image=True):
    data = packet(core, actor=actor, image=image)
    data.update(channel_type=ChannelType.DM, guild_or_group_id=None, mentions_amora=False,
                text="" if current else "O que tu vê aqui?")
    data["quoted_sticker"]["guild_id"] = None
    if current:
        data["current_sticker"] = data.pop("quoted_sticker")
        data["current_sticker"]["source_message_id"] = QUESTION
        data["reply_to_message_id"] = None
        data["reply_to_author_identifiers"] = []
        data["attachments"] = [{"attachment_id": f"sticker:{STICKER}", "media_type": "application/vnd.discord.sticker"}]
        data["expressions"] = [{"native_id": STICKER, "kind": "sticker", "format_type": 1}]
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("current", [True, False])
async def test_owner_dm_uses_real_sticker_pixels_without_enabling_group(core, monkeypatch, current):
    from amora.messaging.quoted_sticker import DM_PROMPT
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", "0")
    monkeypatch.setenv("AMORA_DISCORD_CURRENT_STICKER_VISION", "0")
    monkeypatch.setenv("AMORA_DISCORD_IMAGE_VISION", "1")
    monkeypatch.setenv("AMORA_DISCORD_DM_STICKER_VISION", "1")
    primary = Primary()
    core.messaging.incoming_vision = SimpleNamespace(primary=primary)

    async def no_dialogue(*args, **kwargs):
        pytest.fail("sticker pixels/one-shot visual result must not go to dialogue")

    monkeypatch.setattr(core.cognition, "respond_observed", no_dialogue)
    result = await core.messaging.receive(InboundMessage.model_validate(dm_packet(core, current=current)))
    assert "olhos arregalados" in result.outbound[0].text
    assert primary.calls[0][0].content_base64 == PNG
    assert primary.calls[0][1] == DM_PROMPT


@pytest.mark.parametrize("current", [True, False])
async def test_dm_sticker_description_follows_pixels_with_same_native_id(core, monkeypatch, current):
    monkeypatch.setenv("AMORA_DISCORD_DM_STICKER_VISION", "1")
    monkeypatch.setenv("AMORA_DISCORD_IMAGE_VISION", "1")

    class PixelPrimary(Primary):
        async def analyze(self, image, prompt):
            result = await super().analyze(image, prompt)
            with Image.open(io.BytesIO(base64.b64decode(image.content_base64))) as decoded:
                color = {(255, 0, 0): "vermelho", (0, 0, 255): "azul"}[decoded.getpixel((0, 0))]
            return result | {"description": f"Um quadrado {color}."}

    primary = PixelPrimary()
    core.messaging.incoming_vision = SimpleNamespace(primary=primary)
    for index, (rgb, color) in enumerate([((255, 0, 0), "vermelho"), ((0, 0, 255), "azul")]):
        pixels = io.BytesIO()
        Image.new("RGB", (8, 8), rgb).save(pixels, format="PNG")
        data = dm_packet(core, current=current)
        data["message_id"] = str(int(QUESTION) + 10 + 2 * index)
        asset = data["current_sticker" if current else "quoted_sticker"]
        if current:
            asset["source_message_id"] = data["message_id"]
        else:
            data["reply_to_message_id"] = str(int(data["message_id"]) - 1)
            asset["source_message_id"] = data["reply_to_message_id"]
        asset["image"]["content_base64"] = base64.b64encode(pixels.getvalue()).decode("ascii")
        result = await core.messaging.receive(InboundMessage.model_validate(data))
        assert f"Um quadrado {color}." in result.outbound[0].text
    assert [image.attachment_id for image, _ in primary.calls] == [STICKER, STICKER]


@pytest.mark.parametrize("current", [True, False])
async def test_dm_lottie_without_render_abstains_without_vision(core, monkeypatch, current):
    monkeypatch.setenv("AMORA_DISCORD_DM_STICKER_VISION", "1")
    primary = Primary()
    core.messaging.incoming_vision = SimpleNamespace(primary=primary)
    data = dm_packet(core, current=current, image=False)
    data["current_sticker" if current else "quoted_sticker"]["format_type"] = 3
    if current:
        data["expressions"][0]["format_type"] = 3
    result = await core.messaging.receive(InboundMessage.model_validate(data))
    assert result.outbound[0].text == (NO_VIEW_CURRENT if current else NO_VIEW)
    assert not primary.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("actor,flag,image", [(OTHER, "1", True), (OWNER, "0", True), (OWNER, "1", False)])
async def test_dm_sticker_unauthorized_disabled_or_no_media_never_sends_pixels(core, monkeypatch, actor, flag, image):
    monkeypatch.setenv("AMORA_DISCORD_DM_STICKER_VISION", flag)
    primary = Primary()
    core.messaging.incoming_vision = SimpleNamespace(primary=primary)
    result = await core.messaging.receive(InboundMessage.model_validate(dm_packet(core, actor=actor, image=image)))
    assert not primary.calls
    assert not result.outbound or all("olhos arregalados" not in item.text for item in result.outbound)


@pytest.mark.parametrize("patch", [
    {"guild_or_group_id": GUILD}, {"account_scope": "secondary"}, {"remote_processing_allowed": False},
    {"conversation_id": GUILD}, {"message_id": SOURCE},
])
def test_dm_sticker_rejects_unbound_and_nonconsenting_payloads(core, patch):
    with pytest.raises(ValidationError):
        InboundMessage.model_validate(dm_packet(core) | patch)
