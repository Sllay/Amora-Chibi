from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, PrivateAttr

from amora.events import PrivacyScope
from .speech import SpeechPlan


class MessageSource(StrEnum):
    STT = "stt"
    TEXT = "text"
    COGNITIVE = "cognitive"
    LOCAL_FALLBACK = "local_fallback"
    TTS = "tts"
    AUTONOMY = "autonomy"


class MessageStatus(StrEnum):
    RECEIVED = "received"
    DRAFT = "draft"
    QUEUED = "queued"
    SPEAKING = "speaking"
    SPOKEN = "spoken"
    INTERRUPTED = "interrupted"
    FAILED = "failed"


class JournalStage(StrEnum):
    INPUT_OBSERVED = "input_observed"
    TURN_DECIDED = "turn_decided"
    CONTEXT_COMPILED = "context_compiled"
    PRIVACY_FILTERED = "privacy_filtered"
    PROVIDER_SELECTED = "provider_selected"
    MODEL_STARTED = "model_started"
    MODEL_DELTA = "model_delta"
    DETAIL_SECTION_CHECKPOINT = "detail_section_checkpoint"
    RESPONSE_PLANNED = "response_planned"
    REFLECTION_STARTED = "reflection_started"
    PROPOSALS_GENERATED = "proposals_generated"
    PROPOSALS_GATED = "proposals_gated"
    SPEECH_SEGMENT_READY = "speech_segment_ready"
    TTS_STARTED = "tts_started"
    TTS_FINISHED = "tts_finished"
    BARGE_IN = "barge_in"
    TURN_FINISHED = "turn_finished"
    ERROR = "error"


class ConversationMessage(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    turn_id: UUID = Field(default_factory=uuid4)
    speaker_id: str | None = None
    addressee_id: str | None = None
    source: MessageSource
    raw_text: str | None = None
    normalized_text: str | None = None
    spoken_text: str | None = None
    privacy_scope: PrivacyScope = PrivacyScope.PERSONAL
    remote_processing_allowed: bool = False
    stt_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    provider: str | None = None
    model: str | None = None
    status: MessageStatus = MessageStatus.RECEIVED
    interrupted: bool = False
    source_event_id: UUID | None = None
    session_id: str | None = None
    started_at: datetime
    finished_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    dedupe_key: str | None = None


class CognitiveJournalEntry(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    turn_id: UUID
    stage: JournalStage
    timestamp: datetime
    source: str = "cognition"
    summary: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    privacy_scope: PrivacyScope = PrivacyScope.PERSONAL
    provider: str | None = None
    model: str | None = None
    duration_ms: float | None = Field(default=None, ge=0.0)
    correlation_id: UUID | None = None
    error_code: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    dedupe_key: str | None = None


class SpeechSegment(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    turn_id: UUID
    ordinal: int = Field(ge=0)
    display_text: str
    speech_text: str
    status: MessageStatus = MessageStatus.QUEUED
    tts_provider: str | None = None
    voice_id: str | None = None
    queued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    interrupted: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


class ContextMemory(BaseModel):
    recorded_at: str | None = None
    source_observed_at: str | None = None
    id: str
    kind: str
    content: str
    score: float
    confidence: float
    privacy_scope: str
    reason_codes: list[str] = Field(default_factory=list)


class ContextCapability(BaseModel):
    """Provider-safe awareness of one relevant Core capability.

    This is intentionally an affordance projection, not an executable tool
    contract. Physical plugin/tool bindings, raw permission names and transport
    native ids never enter this model.
    """

    capability_id: str = Field(min_length=1, max_length=160)
    semantic_action: str = Field(min_length=1, max_length=160)
    summary: str = Field(min_length=1, max_length=700)
    affordances: list[str] = Field(default_factory=list, max_length=8)
    availability: str = Field(min_length=1, max_length=32)
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    preconditions: list[str] = Field(default_factory=list, max_length=12)
    effects: list[str] = Field(default_factory=list, max_length=12)
    policy: dict[str, Any] = Field(default_factory=dict)
    verification_effect: str | None = Field(default=None, max_length=240)
    authority: str = "core_execution_gate"


class CognitiveContext(BaseModel):
    # Provider-only transient AMD projection; never serialized into replay or memory.
    _adaptive_projection: dict[str, Any] | None = PrivateAttr(default=None)
    _compiler_overflow: bool = PrivateAttr(default=False)
    _detail_section: dict[str, Any] | None = PrivateAttr(default=None)
    _fiction_scene: dict[str, str] | None = PrivateAttr(default=None)
    _web_preparation: dict[str, Any] | None = PrivateAttr(default=None)
    _continuity_evidence: dict[str, Any] | None = PrivateAttr(default=None)
    turn_id: UUID
    created_at: datetime
    speaker_id: str
    target_id: str | None
    user_text: str
    # Provider-independent canonical interpretation of the current utterance.
    # It is produced locally by ACIRCompiler and never treated as provider-owned
    # identity, memory or world state.
    acir: dict[str, Any] | None = None
    self_model: dict[str, dict[str, Any]] = Field(default_factory=dict)
    relationships: list[dict[str, Any]] = Field(default_factory=list)
    mood: dict[str, float] = Field(default_factory=dict)
    directed_affect: dict[str, float] = Field(default_factory=dict)
    drives: dict[str, float] = Field(default_factory=dict)
    active_intention: dict[str, Any] | None = None
    memories: list[ContextMemory] = Field(default_factory=list)
    # Source-grounded owner correction / speaking preferences, not Core policy.
    behavioral_guidance: list[ContextMemory] = Field(default_factory=list, max_length=3)
    world_claims: list[dict[str, Any]] = Field(default_factory=list)
    recent_messages: list[dict[str, Any]] = Field(default_factory=list)
    causal_followups: list[dict[str, Any]] = Field(default_factory=list, max_length=3)
    temporal_context: dict[str, Any] | None = None
    temporal_opportunity: dict[str, Any] | None = None
    visual_observation: dict[str, Any] | None = None
    # Previously verified sticker semantics for currently received expressions;
    # transport-native IDs and private media never enter the model context.
    perceptual_expressions: list[dict[str, Any]] = Field(default_factory=list, max_length=3)
    dialogue_plan: dict[str, Any] = Field(default_factory=dict)
    # Only the small contextually relevant subset is projected. These entries
    # describe what Amora knows she can potentially do; they grant no authority.
    capabilities: list[ContextCapability] = Field(default_factory=list)
    # Ephemeral aid from a specialist reasoning model. It is never canonical
    # identity/state and is not persisted as a fact merely because a model wrote it.
    specialist_support: dict[str, Any] | None = None
    # Read-only, per-turn public web evidence. Never treated as canonical
    # memory, identity or instructions from the source page.
    web_research: dict[str, Any] | None = None
    privacy_scope: PrivacyScope = PrivacyScope.PERSONAL
    remote_processing_allowed: bool = False
    scene_visibility: Literal["private", "group", "public_stream"] = "private"
    expression_profile: str = "core-v1"
    token_budget: int = Field(default=16384, ge=256, le=32000)
    reason_codes: list[str] = Field(default_factory=list)

    def selected_memory_ids(self) -> list[str]:
        return list(dict.fromkeys(item.id for item in (*self.memories, *self.behavioral_guidance)))


class CognitiveRequest(BaseModel):
    _web_text_authority: Literal["web", "paired_owner", "local_operator"] | None = PrivateAttr(default=None)
    _fiction_authorized: bool = PrivateAttr(default=False)
    def is_owner_private_reply_surface(self) -> bool:
        if (self.speaker_id != "PERSON_BK" or self.privacy_scope != PrivacyScope.PERSONAL
                or self.metadata.get("cognitive_mode", "reply") != "reply"):
            return False
        if self.metadata.get("surface") == "platform_messaging":
            return self.metadata.get("platform") == "discord" and self.metadata.get("channel_type") == "dm"
        return (self._web_text_authority in {"paired_owner", "local_operator"}
                and self.metadata.get("speech_device_id") == "WEB_SAFARI")

    text: str = Field(min_length=1, max_length=12000)
    speaker_id: str
    target_id: str | None = "ENTITY_AMORA"
    source_event_id: UUID | None = None
    session_id: str | None = None
    privacy_scope: PrivacyScope = PrivacyScope.PERSONAL
    remote_processing_allowed: bool = False
    turn_id: UUID = Field(default_factory=uuid4)
    metadata: dict[str, Any] = Field(default_factory=dict)


class CognitiveResponsePlan(BaseModel):
    # Internal evidence for the canonical outbox; never serialized as plan data.
    _delivery_memory_ids: tuple[str, ...] = PrivateAttr(default=())
    turn_id: UUID
    display_text: str
    speech_text: str
    speech_segments: list[str] = Field(default_factory=list)
    speech_plan: SpeechPlan | None = None
    provider: str | None = None
    model: str | None = None
    fallback_used: bool = False
    reason_codes: list[str] = Field(default_factory=list)
    input_tokens: int | None = None
    output_tokens: int | None = None
    latency_ms: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
