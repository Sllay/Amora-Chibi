from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from amora.events import PrivacyScope


# Match the leading literal address used by the Discord sticker worker. This
# is not an identity or a native mention and cannot authorize general media.
_LEADING_STICKER_VOCATIVE = re.compile(
    r"^\s*@?amora(?:[ \t]*[,!?:;–—-][ \t]*|[ \t]+)\S", re.I,
)


def has_leading_sticker_vocative(text: str, other_mentions: list[str]) -> bool:
    return not other_mentions and bool(_LEADING_STICKER_VOCATIVE.match(text))


class MessagingPlatform(StrEnum):
    DISCORD = "discord"
    WHATSAPP = "whatsapp"


class ChannelType(StrEnum):
    DM = "dm"
    GROUP = "group"


class RoutingAction(StrEnum):
    BLOCK = "block"
    QUARANTINE = "quarantine"
    CONTEXT_ONLY = "context_only"
    RESPOND = "respond"
    SILENCE = "silence"


class AuditDirection(StrEnum):
    INBOUND = "inbound"
    OUTBOUND = "outbound"


class OutboundStatus(StrEnum):
    QUEUED = "queued"
    CLAIMED = "claimed"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PresenceState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    CHECKING = "checking"
    DISCONNECTING = "disconnecting"
    ERROR = "error"


class PresenceCommand(StrEnum):
    CONNECT = "connect"
    DISCONNECT = "disconnect"
    CHECK = "check"


class ExpressionKind(StrEnum):
    STICKER = "sticker"
    REACTION = "reaction"
    IMAGE = "image"


class ExternalActorRef(BaseModel):
    """One stable platform identifier presented by an adapter.

    A platform identifier is evidence for resolving a canonical PERSON. It is not
    itself a person id and must never be promoted into EntityRegistry implicitly.
    """

    model_config = ConfigDict(extra="forbid")

    identifier_type: str = Field(min_length=1, max_length=64)
    external_actor_id: str = Field(min_length=1, max_length=256)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class AttachmentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1, max_length=256)
    media_type: str | None = Field(default=None, max_length=128)
    filename: str | None = Field(default=None, max_length=256)
    size_bytes: int | None = Field(default=None, ge=0, le=128 * 1024 * 1024)


class InboundImageContent(BaseModel):
    """Ephemeral transport bytes. Never persist or project to a text provider."""

    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1, max_length=256)
    content_mime: str = Field(min_length=6, max_length=64)
    content_base64: str = Field(min_length=4, max_length=3_733_336)
    source_url: str | None = Field(default=None, max_length=2048)


class QuotedDiscordSticker(BaseModel):
    """Trusted worker attestation for one native sticker on an exact source; no URL."""

    model_config = ConfigDict(extra="forbid")
    source_message_id: str = Field(pattern=r"^[0-9]{17,20}$")
    source_actor_id: str = Field(pattern=r"^[0-9]{17,20}$")
    channel_id: str = Field(pattern=r"^[0-9]{17,20}$")
    guild_id: str | None = Field(default=None, pattern=r"^[0-9]{17,20}$")
    sticker_id: str = Field(pattern=r"^[0-9]{17,20}$")
    format_type: int = Field(ge=1, le=4)
    image: InboundImageContent | None = None
    native_content_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    sampled_frames: int | None = Field(default=None, ge=2, le=4)

    @model_validator(mode="after")
    def validate_image(self):
        temporal = self.native_content_sha256 is not None or self.sampled_frames is not None
        if self.image is None:
            if temporal:
                raise ValueError("storyboard attestation requires image")
        elif (
            self.format_type not in {1, 2, 4} or self.image.source_url is not None
            or self.image.content_mime != "image/png"
            or self.image.attachment_id != self.sticker_id
            or len(self.image.content_base64) > 1_398_104
            or (self.format_type == 1 and temporal)
            or (self.format_type in {2, 4}
                and (self.native_content_sha256 is None or self.sampled_frames is None))
        ):
            raise ValueError("quoted sticker media must bind a bounded PNG or animated storyboard to the exact asset")
        return self


def _verified_discord_cdn_url(url: str, channel: str, attachment_id: str) -> bool:
    """Accept only the signed, same-channel attachment URL, not arbitrary URLs.

    This URL may be given to the *visual* provider after owner DM approval,
    never the conversation model. Hostname, channel and attachment ID cannot
    be selected by user text. No URL contents are logged or persisted.
    """
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https"
                or parsed.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}
                or parsed.netloc != parsed.hostname
                or parsed.fragment or len(url) > 2048
                or not url.isascii() or any(ord(c) < 33 or ord(c) == 127 for c in url)):
            return False
        chunks = parsed.path.split("/")
        if (len(chunks) < 5 or chunks[1] != "attachments"
                or chunks[2] != channel or chunks[3] != attachment_id
                or not all(part not in {"", ".", ".."} for part in chunks[4:])):
            return False
        # Only standard Discord CDN signed query parameters; no credentials,
        # arbitrary metadata, redirects or attacker-selected content.
        params = parse_qsl(parsed.query, strict_parsing=True, keep_blank_values=False)
        if (len(params) > 3
                or len({k for k, _ in params}) != len(params)
                or any(k not in {"ex", "is", "hm"}
                       or not v or len(v) > 256 for k, v in params)):
            return False
        return True
    except (ValueError, UnicodeError):
        return False


class ExpressionSemanticProfile(BaseModel):
    """Local perceptual/social meaning attached to a transport expression.

    ``short_description`` is the compact living semantic tag requested by the
    canon: dense enough to distinguish near-duplicate expressions, but bounded so
    it remains cheap to persist/retrieve. Native transport ids intentionally live
    outside this profile and never define meaning.
    """

    model_config = ConfigDict(extra="forbid")

    short_description: str | None = Field(default=None, max_length=250)
    visual_concepts: list[str] = Field(default_factory=list, max_length=24)
    affect_tags: list[str] = Field(default_factory=list, max_length=16)
    social_roles: list[str] = Field(default_factory=list, max_length=16)
    possible_interpretations: list[str] = Field(default_factory=list, max_length=16)
    register: str = Field(default="casual", max_length=48)
    intensity: float = Field(default=0.5, ge=0.0, le=1.0)
    valence: float = Field(default=0.0, ge=-1.0, le=1.0)
    arousal: float = Field(default=0.5, ge=0.0, le=1.0)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source: str = Field(default="transport_metadata", max_length=64)


class ExpressionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: ExpressionKind
    native_id: str = Field(min_length=1, max_length=256)
    name: str | None = Field(default=None, max_length=160)
    description: str | None = Field(default=None, max_length=512)
    tags: list[str] = Field(default_factory=list, max_length=32)
    format_type: int | None = Field(default=None, ge=0, le=64)
    guild_or_group_id: str | None = Field(default=None, max_length=512)
    semantic_profile: ExpressionSemanticProfile | None = None
    known_to_amora: bool = False
    memory_key: str | None = Field(default=None, max_length=768)
    semantic_revision: int = Field(default=0, ge=0)
    needs_visual_enrichment: bool = False
    fingerprint: str | None = Field(default=None, max_length=128)
    fingerprint_source: str | None = Field(default=None, max_length=64)


class InboundImageItem(BaseModel):
    """One attempted native attachment; no synthetic observations from worker."""
    model_config = ConfigDict(extra="forbid")
    attachment_id: str = Field(min_length=1, max_length=256)
    image: InboundImageContent | None = None
    ingest_status: str | None = Field(default=None, max_length=96)

    @model_validator(mode="after")
    def check_item(self):
        if self.image is not None:
            if self.image.attachment_id != self.attachment_id or self.ingest_status:
                raise ValueError("image item identity or status mismatch")
        elif not self.ingest_status or not self.ingest_status.startswith("IMAGE_"):
            raise ValueError("missing image ingest status")
        return self


VOICE_NOTE_MAX_BYTES = 1024 * 1024
VOICE_NOTE_MAX_SECONDS = 60
VOICE_NOTE_AUDIO_TYPES = frozenset({"audio/ogg", "audio/opus"})


class InboundDiscordVoiceNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(pattern=r"^[1-9][0-9]{16,19}$")
    duration_seconds: float | None = Field(default=None, gt=0, le=VOICE_NOTE_MAX_SECONDS)
    content_base64: str | None = Field(default=None, min_length=1,
                                       max_length=4 * ((VOICE_NOTE_MAX_BYTES + 2) // 3))

    @model_validator(mode="after")
    def audio_requires_duration(self):
        if self.content_base64 is not None and self.duration_seconds is None:
            raise ValueError("native audio requires duration")
        return self


class InboundMessage(BaseModel):
    """Provider/platform-independent inbound envelope.

    `message_id` is the immutable delivery/dedupe id presented to Core. A platform
    adapter may use a synthetic revision id for edits while preserving the actual
    platform object in `native_message_id`. Core never derives identity from either.
    """

    model_config = ConfigDict(extra="forbid")

    platform: MessagingPlatform
    account_scope: str = Field(default="primary", min_length=1, max_length=96)
    conversation_id: str = Field(min_length=1, max_length=512)
    message_id: str = Field(min_length=1, max_length=512)
    native_message_id: str | None = Field(default=None, max_length=512)
    transport_revision: int = Field(default=1, ge=1, le=1_000_000)
    channel_type: ChannelType
    sender_identifiers: list[ExternalActorRef] = Field(min_length=1, max_length=6)
    sender_display_name: str | None = Field(default=None, max_length=160)
    sender_username: str | None = Field(default=None, max_length=160)
    text: str = Field(default="", max_length=12000)
    mentioned_actor_ids: list[str] = Field(default_factory=list, max_length=64)
    mentions_amora: bool = False
    reply_to_message_id: str | None = Field(default=None, max_length=512)
    reply_to_amora: bool = False
    reply_to_author_identifiers: list[ExternalActorRef] = Field(default_factory=list, max_length=6)
    attachments: list[AttachmentRef] = Field(default_factory=list, max_length=16)
    incoming_image: InboundImageContent | None = None
    incoming_voice_note: InboundDiscordVoiceNote | None = Field(default=None, exclude=True, repr=False)
    _discord_voice_ingest: str | None = PrivateAttr(default=None)
    _discord_voice_tag: bool = PrivateAttr(default=False)
    incoming_image_status: str | None = Field(default=None, max_length=96)
    incoming_images: list[InboundImageItem] = Field(default_factory=list, max_length=3)
    quoted_sticker: QuotedDiscordSticker | None = None
    current_sticker: QuotedDiscordSticker | None = None
    expressions: list[ExpressionRef] = Field(default_factory=list, max_length=8)
    available_expressions: list[ExpressionRef] = Field(default_factory=list, max_length=64)
    timestamp: datetime
    privacy_scope: PrivacyScope = PrivacyScope.PERSONAL
    remote_processing_allowed: bool = False
    native_thread_id: str | None = Field(default=None, max_length=512)
    guild_or_group_id: str | None = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def require_content(self) -> "InboundMessage":
        voice = self.incoming_voice_note
        if voice is not None and (
            self.platform != MessagingPlatform.DISCORD or self.channel_type != ChannelType.DM
            or self.privacy_scope != PrivacyScope.PERSONAL or not self.remote_processing_allowed
            or self.transport_revision != 1 or self.message_id != self.native_source_message_id
            or self.text or self.guild_or_group_id or self.native_thread_id
            or self.incoming_image or self.incoming_images or self.incoming_image_status
            or self.expressions or self.available_expressions or self.current_sticker or self.quoted_sticker
            or len(self.sender_identifiers) != 1 or self.sender_identifiers[0].identifier_type != "discord_user_id"
            or len(self.attachments) != 1 or self.attachments[0].attachment_id != voice.attachment_id
            or self.attachments[0].media_type not in VOICE_NOTE_AUDIO_TYPES
        ):
            raise ValueError("native audio must bind to one attachment in an authorized Discord DM")
        literal_sticker_address = (
            not self.mentions_amora
            and (self.quoted_sticker is not None or self.current_sticker is not None)
            and has_leading_sticker_vocative(self.text, self.mentioned_actor_ids)
        )
        dm_sticker = self.channel_type == ChannelType.DM
        group_sticker = self.channel_type == ChannelType.GROUP
        if (self.quoted_sticker or self.current_sticker) and (
            not (dm_sticker or group_sticker) or
            (dm_sticker and (self.account_scope != "primary" or self.guild_or_group_id is not None
                            or self.privacy_scope != PrivacyScope.PERSONAL or not self.remote_processing_allowed
                            or self.incoming_image is not None or self.incoming_images))
            or (group_sticker and self.guild_or_group_id is None)
        ):
            raise ValueError("sticker attestation requires its original Discord group or authorized owner DM")
        quoted = self.quoted_sticker
        if quoted is not None and (
            self.platform != MessagingPlatform.DISCORD
            or (group_sticker and not (self.mentions_amora or literal_sticker_address))
            or self.reply_to_amora or not self.text.strip()
            or self.conversation_id != quoted.channel_id or self.guild_or_group_id != quoted.guild_id
            or self.reply_to_message_id != quoted.source_message_id
            or self.native_source_message_id == quoted.source_message_id
            or len(self.sender_identifiers) != 1 or len(self.reply_to_author_identifiers) != 1
            or self.sender_identifiers[0].identifier_type != "discord_user_id"
            or self.reply_to_author_identifiers[0].identifier_type != "discord_user_id"
            or self.sender_identifiers[0].external_actor_id != quoted.source_actor_id
            or self.reply_to_author_identifiers[0].external_actor_id != quoted.source_actor_id
            or (quoted.image is not None and not self.remote_processing_allowed)
        ):
            raise ValueError("quoted sticker must bind to a same-author native reply in its Discord group")
        current = self.current_sticker
        if current is not None and (
            quoted is not None
            or self.platform != MessagingPlatform.DISCORD
            or (group_sticker and (not self.text.strip()
                or not (self.mentions_amora or self.reply_to_amora or literal_sticker_address)))
            or (self.reply_to_message_id is not None and not self.reply_to_amora)
            or (self.reply_to_amora and (not self.reply_to_message_id
                or self.reply_to_message_id == self.native_source_message_id
                or len(self.reply_to_author_identifiers) != 1
                or self.reply_to_author_identifiers[0].identifier_type != "discord_user_id"
                or self.reply_to_author_identifiers[0].external_actor_id == current.source_actor_id))
            or self.conversation_id != current.channel_id or self.guild_or_group_id != current.guild_id
            or self.native_source_message_id != current.source_message_id
            or len(self.sender_identifiers) != 1 or self.sender_identifiers[0].identifier_type != "discord_user_id"
            or self.sender_identifiers[0].external_actor_id != current.source_actor_id
            or len(self.expressions) != 1 or self.expressions[0].kind != ExpressionKind.STICKER
            or self.expressions[0].native_id != current.sticker_id
            or self.expressions[0].format_type != current.format_type
            or self.expressions[0].guild_or_group_id != current.guild_id
            or len(self.attachments) != 1
            or self.attachments[0].attachment_id != f"sticker:{current.sticker_id}"
            or self.attachments[0].media_type != "application/vnd.discord.sticker"
            or (current.image is not None and not self.remote_processing_allowed)
        ):
            raise ValueError("current sticker must bind to exactly one sticker in the directly addressed native message")
        if self.incoming_images:
            if (self.incoming_image is not None or self.incoming_image_status
                    or self.platform != MessagingPlatform.DISCORD
                    or self.channel_type != ChannelType.DM
                    or not self.remote_processing_allowed
                    or self.privacy_scope != PrivacyScope.PERSONAL):
                raise ValueError("image batch requires exclusively authorized DM transport")
            ids = [item.attachment_id for item in self.incoming_images]
            native = [a.attachment_id for a in self.attachments]
            if (len(set(ids)) != len(ids) or any(native.count(i) != 1 for i in ids)
                    or ids != sorted(ids, key=native.index)):
                raise ValueError("image batch order or attachment identity mismatch")
            if sum(len(item.image.content_base64) for item in self.incoming_images
                   if item.image is not None) > 3_733_336:
                raise ValueError("image batch aggregate payload exceeds limit")
        images = ([self.incoming_image] if self.incoming_image is not None else
                  [item.image for item in self.incoming_images if item.image is not None])
        for image in images:
            image_mimes = {
                "image/png", "image/jpeg", "image/webp",
                # Native iPhone/modern browser formats are converted to WebP
                # by the trusted worker; raw HEIC/AVIF never reaches Qwen.
                "image/heic", "image/heif", "image/avif",
            }
            provider_mimes = {"image/png", "image/jpeg", "image/webp"}
            # The trusted Discord worker may optimize an original PNG/JPEG to
            # WebP. The native attachment ID and original raster MIME remain
            # mandatory; Core independently checks the converted byte signature.
            if (self.platform != MessagingPlatform.DISCORD or self.channel_type != ChannelType.DM
                    or image.content_mime not in provider_mimes
                    or not any(a.attachment_id == image.attachment_id
                               and a.media_type
                               and a.media_type.lower().split(";", 1)[0] in image_mimes
                               for a in self.attachments)):
                raise ValueError("incoming image must match a native Discord DM raster attachment")
            if image.source_url and (
                not self.remote_processing_allowed
                or self.privacy_scope != PrivacyScope.PERSONAL
                or not _verified_discord_cdn_url(
                    image.source_url,
                    self.conversation_id,
                    image.attachment_id,
                )
            ):
                raise ValueError("incoming image URL must be a verified same-channel Discord attachment")
        if not self.text.strip() and not self.attachments and not self.expressions:
            raise ValueError("inbound message requires text, attachment metadata, or expression metadata")
        return self

    @property
    def native_source_message_id(self) -> str:
        return self.native_message_id or self.message_id


class TransportInvalidation(BaseModel):
    """A native platform object changed while Core may be generating a reply."""

    model_config = ConfigDict(extra="forbid")

    platform: MessagingPlatform
    account_scope: str = Field(default="primary", min_length=1, max_length=96)
    conversation_id: str = Field(min_length=1, max_length=512)
    native_message_id: str = Field(min_length=1, max_length=512)
    reason: str = Field(min_length=1, max_length=120)
    transport_revision: int | None = Field(default=None, ge=1, le=1_000_000)


class TransportInvalidationItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    native_message_id: str = Field(min_length=1, max_length=512)
    transport_revision: int | None = Field(default=None, ge=1, le=1_000_000)


class TransportInvalidationBatch(BaseModel):
    """One bounded transport event; identity and scope cannot vary per item."""

    model_config = ConfigDict(extra="forbid")

    platform: MessagingPlatform
    account_scope: str = Field(default="primary", min_length=1, max_length=96)
    conversation_id: str = Field(min_length=1, max_length=512)
    reason: str = Field(min_length=1, max_length=120)
    items: list[TransportInvalidationItem] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def distinct_messages(self):
        if len({item.native_message_id for item in self.items}) != len(self.items):
            raise ValueError("duplicate native message")
        return self


class AttentionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: RoutingAction
    score: float = Field(default=0.0, ge=0.0, le=1.0)
    speaker_entity_id: str | None = None
    speaker_actor_ref: str
    addressee_id: str | None = None
    reason_codes: list[str] = Field(default_factory=list, max_length=32)
    floor_generation: int = Field(default=0, ge=0)
    reply_lease_until: datetime | None = None


class OutboundMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    platform: MessagingPlatform
    account_scope: str = Field(default="primary", min_length=1, max_length=96)
    conversation_id: str = Field(min_length=1, max_length=512)
    target_entity_id: str | None = None
    text: str = Field(default="", max_length=12000)
    expressions: list[ExpressionRef] = Field(default_factory=list, max_length=4)
    reply_to_message_id: str | None = Field(default=None, max_length=512)
    mention_actor_ids: list[str] = Field(default_factory=list, max_length=32)
    source_message_id: str | None = Field(default=None, max_length=512)
    created_at: datetime
    status: OutboundStatus = OutboundStatus.QUEUED
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_payload(self) -> "OutboundMessage":
        if not self.text.strip() and not self.expressions and not self.metadata.get("transport_expressions"):
            raise ValueError("outbound message requires text or expression payload")
        return self


class MessagingAuditRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    platform: MessagingPlatform
    account_scope: str
    conversation_id: str
    message_id: str
    direction: AuditDirection
    channel_type: ChannelType
    sender_external_id: str | None = None
    speaker_entity_id: str | None = None
    text: str = ""
    reply_to_message_id: str | None = None
    reply_to_author_entity_id: str | None = None
    mentions: list[str] = Field(default_factory=list)
    routing_action: RoutingAction | None = None
    reason_codes: list[str] = Field(default_factory=list)
    responded: bool = False
    timestamp: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class PresenceSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: MessagingPlatform
    account_scope: str = "primary"
    state: PresenceState = PresenceState.DISCONNECTED
    desired_connected: bool = False
    check_requested: bool = False
    generation: int = Field(default=0, ge=0)
    updated_at: datetime
    last_connected_at: datetime | None = None
    last_disconnected_at: datetime | None = None
    last_error_code: str | None = Field(default=None, max_length=120)


class InboundResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: AttentionDecision
    duplicate: bool = False
    outbound: list[OutboundMessage] = Field(default_factory=list)
