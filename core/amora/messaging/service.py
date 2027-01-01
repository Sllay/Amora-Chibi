from __future__ import annotations

from amora.latency_trace import trace_stage, trace_messaging_turn, span, set_ms, set_value, elapsed_ms

import asyncio
import hashlib
import logging
import os
from contextvars import ContextVar
from time import perf_counter
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from amora.cognition import CognitiveRequest
from amora.memory.recall_intent import parse_recall_intent
from amora.memory.temporal_recall import parse_temporal_recall
from .memory_disclosure import parse_disclosure_intent, disclosure_excerpt
from .session_identity import messaging_session_ref
from .memory_expression import render_memory_reply

from .attention import SocialAttentionRouter
from .disclosure import public_text_allowed, audience_text_allowed
from .models import (
    AttentionDecision,
    AuditDirection,
    ChannelType,
    InboundMessage,
    InboundResult,
    MessagingAuditRecord,
    OutboundMessage,
    RoutingAction,
    TransportInvalidation,
    TransportInvalidationBatch,
)
from .reflection_queue import ReflectionQueue
from .explicit_memory import (
    OWNER_ENTITY_ID, PROVENANCE_SOURCE, is_verified_owner, parse_explicit_memory,
)
from .generation_lifecycle import InboundGeneration, InboundGenerationBusy, InboundGenerationLost
from .presence import PlatformPresenceController
from .presence_control import PlatformPresenceControlService, PresenceControlOutcome
from .store import MessagingStore
from . import discord_voice, discord_voice_ingress


_LOG = logging.getLogger("amora.messaging")
_GENERATION_LEASE: ContextVar[tuple[str, str] | None] = ContextVar("amora_generation_lease", default=None)
# Discord uses a synchronous inbound request until durable background generation lands.
# Give the social model >=60s while leaving room for failover, context and delivery.
# Ladder: provider attempt < provider total < cognition < worker HTTP < Core HTTP.
_MESSAGING_PROVIDER_TOTAL_BUDGET_SECONDS = 90.0
_MESSAGING_PROVIDER_ATTEMPT_BUDGET_SECONDS = 75.0
_MESSAGING_COGNITION_TIMEOUT_SECONDS = 105.0
_TERMINAL_DUPLICATE_REASONS = frozenset(
    {
        "REPLY_LEASE_INVALIDATED",
        "EMPTY_REALIZATION_SUPPRESSED",
        "CONFIDENTIAL_OUTPUT_SUPPRESSED",
    }
)


class PlatformMessagingService:
    """Common messaging pipeline between platform workers and Cognitive Core.

    Platform workers normalize transport facts. Core owns identity resolution,
    DM authorization, group attention, cognition, presence-control authority and
    outbound intent. A logical platform message owns one deterministic cognitive
    turn and one deterministic outbound reply, so request retry/redeploy cannot
    create a second logical answer.
    """

    def __init__(
        self,
        *,
        store: MessagingStore,
        attention: SocialAttentionRouter,
        cognition,
        conversation,
        clock,
        presence_control: PlatformPresenceControlService | None = None,
        cognition_timeout_seconds: float = _MESSAGING_COGNITION_TIMEOUT_SECONDS,
        provider_total_budget_seconds: float = _MESSAGING_PROVIDER_TOTAL_BUDGET_SECONDS,
        provider_attempt_budget_seconds: float = _MESSAGING_PROVIDER_ATTEMPT_BUDGET_SECONDS,
    ) -> None:
        self.store = store
        self.attention = attention
        self.cognition = cognition
        self.conversation = conversation
        self.clock = clock
        self.cognition_timeout_seconds = max(1.0, float(cognition_timeout_seconds))
        self.provider_total_budget_seconds = max(0.1, float(provider_total_budget_seconds))
        self.provider_attempt_budget_seconds = max(0.1, float(provider_attempt_budget_seconds))
        if self.provider_total_budget_seconds >= self.cognition_timeout_seconds:
            raise ValueError("provider total budget must be below messaging cognition timeout")
        self.presence_control = presence_control or PlatformPresenceControlService(
            profiles=attention.profiles,
            presence=PlatformPresenceController(store, clock, reset_transient=False),
        )
        self._inflight: dict[str, asyncio.Task[InboundResult]] = {}
        # Ephemeral, content-free status; only owned, authorized Discord DMs.
        self._active_dm_progress: set[str] = set()
        self.reflections = ReflectionQueue(store.database, cognition, clock)
        self.generations = InboundGeneration(store.database, clock)
        self.storage_lane = None
        self.durable_replies = None
        self.realtime_bridge = None

    def configure_durable_replies(self):
        """Explicit opt-in after candidate schema/registry installation.

        No automatic production migration or environment activation.
        """
        if self.durable_replies is None:
            from .durable_reply_runtime import DurableReplyRuntime
            self.durable_replies = DurableReplyRuntime(self)
        return self.durable_replies

    async def start_durable_replies(self):
        from amora.storage.reply_job_rollout import durable_reply_mode,realtime_enabled
        mode = durable_reply_mode()
        realtime_enabled()
        if mode != "off":
            runtime = self.configure_durable_replies()
            if mode == "drain":
                runtime.stop_admissions()
        if self.durable_replies is not None:
            await self.durable_replies.start()

    async def receive(self, message: InboundMessage) -> InboundResult:
        """Process one logical inbound exactly once per Core process.

        HTTP client cancellation must not cancel the logical turn. A retry in the
        same process joins the same shielded task; a retry after process replacement
        is recovered from deterministic audit/turn/outbound identifiers.
        """
        if self.durable_replies is not None:
            receipt = await self.durable_replies.existing_ack(message)
            if receipt is not None:
                return receipt
            await self.durable_replies.admission_guard(message)
        key = self._inbound_key(message)
        task = self._inflight.get(key)
        if task is None or task.done():
            task = asyncio.create_task(
                self._receive_owned(message),
                name=f"amora-messaging-{self._hash(key)}",
            )
            self._inflight[key] = task
            task.add_done_callback(lambda done, key=key: self._drop_inflight(key, done))
        return await asyncio.shield(task)

    def start_storage_lane(self):
        if self.store.database.backend.capabilities.remote and self.storage_lane is None:
            from .storage_lane import MessagingStorageLane
            self.storage_lane = MessagingStorageLane(self.store.database, self.clock)

    async def stop_storage_lane(self):
        lane = self.storage_lane
        if lane is not None:
            try:
                await lane.close()
            finally:
                self.storage_lane = None

    def _use_storage_lane(self, message):
        from amora.events import PrivacyScope
        return (self.storage_lane is not None
                and message.channel_type == ChannelType.DM
                and message.remote_processing_allowed
                and message.privacy_scope not in {PrivacyScope.AUTH, PrivacyScope.SECRET})

    async def _generation_call(self, message, method, *args, **kwargs):
        if self._use_storage_lane(message):
            return await self.storage_lane.call(method, *args, **kwargs)
        return getattr(self.generations, method)(*args, **kwargs)

    async def _audit_call(self, message, method, *args, **kwargs):
        if self._use_storage_lane(message):
            return await self.storage_lane.call(method, *args, **kwargs)
        return getattr(self.store, method)(*args, **kwargs)

    async def stop_inflight(self):
        # ASGI shutdown can outlive shielded inbound HTTP waiters. Join the
        # owned tasks before closing their dedicated storage/HTTP lanes.
        if self.durable_replies is not None:
            await self.durable_replies.stop()
        tasks = tuple(task for task in self._inflight.values() if not task.done())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def progress_active(self, turn_id: UUID | str) -> bool:
        return str(turn_id) in self._active_dm_progress

    @trace_stage("source_invalidation")
    def _source_invalidated(self, message):
        return self.reflections.source_invalidated(
            self._session_ref(message), self._hash(message.native_source_message_id),
            message.transport_revision,
        )

    @trace_messaging_turn
    async def _receive_owned(self, message: InboundMessage) -> InboundResult:
        from amora.events import PrivacyScope
        if message.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}:
            return await self._receive_once(message)
        turn_id = str(self._turn_id(message))
        set_value("_critical_phase", "ingress")
        token = str(uuid4())
        deadline = asyncio.get_running_loop().time() + min(110, self.cognition_timeout_seconds + 5)
        with span("generation_lease_wait"):
            try:
                while not await self._generation_call(
                    message, "claim", turn_id, self._session_ref(message),
                    self._hash(message.native_source_message_id), message.transport_revision, token,
                ):
                    if asyncio.get_running_loop().time() >= deadline:
                        raise InboundGenerationBusy("INBOUND_GENERATION_BUSY")
                    await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                # The worker joins a started claim before propagating cancellation.
                # Release only our token; this is safe even if no lease was acquired.
                if self._use_storage_lane(message):
                    await self._generation_call(message, "release", turn_id, token, completed=False)
                raise
        context_token = _GENERATION_LEASE.set((turn_id, token))
        completed = False
        try:
            result = await self._receive_once(message)
            completed = True
            return result
        except InboundGenerationLost:
            if self._source_invalidated(message):
                completed = True
                return self._invalidated_result(message)
            raise InboundGenerationBusy("INBOUND_GENERATION_LEASE_LOST") from None
        finally:
            self._active_dm_progress.discard(turn_id)
            _GENERATION_LEASE.reset(context_token)
            await self._generation_call(message, "release", turn_id, token, completed=completed)
            if self.durable_replies is not None:
                self.durable_replies.notify()

    def _invalidated_result(self, message):
        audit = self.store.get_audit(platform=message.platform, account_scope=message.account_scope,
                                     conversation_id=message.conversation_id, message_id=message.message_id)
        if audit is not None:
            self.store.add_inbound_reason(platform=message.platform, account_scope=message.account_scope,
                                          conversation_id=message.conversation_id, message_id=message.message_id,
                                          reason="REPLY_LEASE_INVALIDATED")
        speaker, actor_ref = self.attention.resolve_speaker(message)
        return InboundResult(decision=AttentionDecision(
            action=RoutingAction.SILENCE, speaker_entity_id=speaker, speaker_actor_ref=actor_ref,
            reason_codes=["REPLY_LEASE_INVALIDATED"]), duplicate=audit is not None)

    def _drop_inflight(self, key: str, task: asyncio.Task[InboundResult]) -> None:
        if self._inflight.get(key) is task:
            self._inflight.pop(key, None)

    @trace_stage("inbound")
    async def _receive_once(self, message: InboundMessage) -> InboundResult:
        ingress_started = perf_counter()
        from amora.events import PrivacyScope
        if message.privacy_scope in {PrivacyScope.AUTH, PrivacyScope.SECRET}:
            return InboundResult(decision=AttentionDecision(
                action=RoutingAction.BLOCK, speaker_actor_ref="protected",
                reason_codes=["PRIVACY_SCOPE_BLOCKED"]))
        if self._source_invalidated(message):
            return self._invalidated_result(message)
        lease = _GENERATION_LEASE.get()
        prepared = await self._generation_call(message, "prepared", *lease) if lease is not None else None
        if prepared is not None:
            if self._use_storage_lane(message) and self._source_invalidated(message):
                return self._invalidated_result(message)
            outbound, decision, reasons = prepared
            if outbound.metadata.get("memory_disclosure") and not self._disclosure_replay_allowed(message, decision, outbound):
                self.generations.invalidate_prepared(
                    self._session_ref(message), self._hash(message.native_source_message_id), message.transport_revision)
                return self._invalidated_result(message)
            cited = outbound.metadata.get("quoted_sticker_source_id")
            if cited and (
                not is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)
                or self.reflections.source_invalidated(self._session_ref(message), self._hash(cited), 1)
            ):
                self.generations.invalidate_prepared(
                    self._session_ref(message), self._hash(message.native_source_message_id), message.transport_revision)
                return self._invalidated_result(message)
            if message.channel_type == ChannelType.GROUP and (
                not self.attention.floor.validate_reply(message, decision)
                or not public_text_allowed(outbound.text)
                or not audience_text_allowed(outbound.text, audience_id=self._session_ref(message))
            ):
                return self._invalidated_result(message)
            outbound = self._persist_prepared_outbound(message, decision, outbound, reasons)
            return InboundResult(decision=decision, duplicate=True, outbound=[outbound])
        voice_ingest = message._discord_voice_ingest
        tag_text = discord_voice.tagged_text(message.text) if not voice_ingest else None
        voice_tag = bool(
            tag_text is not None and discord_voice_ingress.enabled()
            and message.platform.value == "discord" and message.channel_type == ChannelType.DM
            and message.privacy_scope == PrivacyScope.PERSONAL and message.remote_processing_allowed
            and len(message.sender_identifiers) == 1
            and message.sender_identifiers[0].identifier_type == "discord_user_id"
            and not (message.attachments or message.incoming_image or message.incoming_images
                     or message.incoming_image_status or message.expressions
                     or message.current_sticker or message.quoted_sticker)
            and is_verified_owner(self.attention.profiles, message, "PERSON_BK")
        )
        if voice_tag:
            message = message.model_copy(update={"text": tag_text})
            message._discord_voice_tag = True
        local_intents_allowed = not (voice_ingest or voice_tag)
        existing_audit = await self._audit_call(message, "get_audit",
            platform=message.platform,
            account_scope=message.account_scope,
            conversation_id=message.conversation_id,
            message_id=message.message_id,
        )
        durable_audit = existing_audit
        if existing_audit is not None:
            if self._use_storage_lane(message) and self._source_invalidated(message):
                return self._invalidated_result(message)
            duplicate_result = self._completed_duplicate_result(message, existing_audit)
            if duplicate_result is not None:
                self._log_result(duplicate_result)
                return duplicate_result
            if existing_audit.routing_action == RoutingAction.CONTEXT_ONLY:
                _, actor_ref = self.attention.resolve_speaker(message)
                decision = AttentionDecision(
                    action=RoutingAction.CONTEXT_ONLY, speaker_entity_id=existing_audit.speaker_entity_id,
                    speaker_actor_ref=actor_ref, reason_codes=["DUPLICATE_RECOVERY_RESUME", "MESSAGING_CONTEXT_ONLY"],
                )
            else:
                routed = self.attention.route(message)
                decision = routed.model_copy(
                    update={"reason_codes": [*routed.reason_codes, "DUPLICATE_RECOVERY_RESUME"]}
                )
            duplicate_recovery = True
        else:
            decision = self.attention.route(message)
            duplicate_recovery = False
            first_external = message.sender_identifiers[0].external_actor_id
            inbound_audit = MessagingAuditRecord(
                platform=message.platform,
                account_scope=message.account_scope,
                conversation_id=message.conversation_id,
                message_id=message.message_id,
                direction=AuditDirection.INBOUND,
                channel_type=message.channel_type,
                sender_external_id=first_external,
                speaker_entity_id=decision.speaker_entity_id,
                text=message.text,
                reply_to_message_id=message.reply_to_message_id,
                mentions=list(message.mentioned_actor_ids),
                routing_action=decision.action,
                reason_codes=list(decision.reason_codes),
                responded=False,
                timestamp=message.timestamp,
                metadata={
                    "sender_display_name": message.sender_display_name,
                    "sender_username": message.sender_username,
                    "mentions_amora": message.mentions_amora,
                    "reply_to_amora": message.reply_to_amora,
                    "attachment_count": len(message.attachments),
                    **({discord_voice_ingress.VOICE_INGEST: voice_ingest} if voice_ingest else {}),
                    **({discord_voice.VOICE_TAG: True} if voice_tag else {}),
                    "floor_generation": decision.floor_generation,
                    "native_message_id_hash": self._hash(message.native_source_message_id),
                    "transport_revision": message.transport_revision,
                    "deterministic_turn_id": str(self._turn_id(message)),
                    "deterministic_outbound_id": str(self._outbound_id(message)),
                    **(self.durable_replies.transport_metadata(message, decision)
                       if self.durable_replies is not None else {}),
                },
            )
            durable_audit = inbound_audit
            if not await self._audit_call(message, "append_audit", inbound_audit):
                raced = await self._audit_call(message, "get_audit",
                    platform=message.platform,
                    account_scope=message.account_scope,
                    conversation_id=message.conversation_id,
                    message_id=message.message_id,
                )
                if raced is not None:
                    durable_audit = raced
                    if self._use_storage_lane(message) and self._source_invalidated(message):
                        return self._invalidated_result(message)
                    duplicate_result = self._completed_duplicate_result(message, raced)
                    if duplicate_result is not None:
                        self._log_result(duplicate_result)
                        return duplicate_result
                decision = decision.model_copy(
                    update={"reason_codes": [*decision.reason_codes, "AUDIT_DEDUPE_RACE_RECOVERY"]}
                )
                duplicate_recovery = True

        if self._use_storage_lane(message) and self._source_invalidated(message):
            return self._invalidated_result(message)

        actor_id = decision.speaker_entity_id or decision.speaker_actor_ref
        cognitive_text = self._cognitive_text(message)

        if decision.action in {RoutingAction.BLOCK, RoutingAction.QUARANTINE, RoutingAction.SILENCE}:
            result = InboundResult(decision=decision, duplicate=duplicate_recovery)
            self._log_result(result)
            return result

        if voice_ingest == discord_voice_ingress.NOTE_UNAVAILABLE:
            if decision.action != RoutingAction.RESPOND or self._source_invalidated(message):
                return self._invalidated_result(message)
            outbound = await self._queue_generated_outbound(
                message, decision, "Não consegui entender esse áudio. Manda de novo ou me conta por texto?",
                metadata={"provider": "local_discord_voice_notice",
                          "transport_revision": message.transport_revision,
                          "delivery_message_id": message.message_id},
                reason_codes=["DISCORD_VOICE_NOTE_UNAVAILABLE"],
            )
            result = InboundResult(decision=decision, duplicate=duplicate_recovery, outbound=[outbound])
            self._log_result(result, provider="local_discord_voice_notice", fallback_used=False)
            return result

        # Treat imperfect transcripts as dialogue, not authority for local commands.
        explicit_memory = (parse_explicit_memory(message.text)
                           if local_intents_allowed and decision.action == RoutingAction.RESPOND else None)
        disclosure_intent = (parse_disclosure_intent(message.text)
                             if local_intents_allowed and decision.action == RoutingAction.RESPOND and explicit_memory is None else None)
        recall_intent = (parse_recall_intent(message.text)
                         if local_intents_allowed and decision.action == RoutingAction.RESPOND and explicit_memory is None
                         and disclosure_intent is None else None)
        if recall_intent is not None and not is_verified_owner(
                self.attention.profiles, message, decision.speaker_entity_id):
            recall_intent = None
        temporal_candidate = (parse_temporal_recall(message.text, self.clock.now())
                              if local_intents_allowed and decision.action == RoutingAction.RESPOND and explicit_memory is None
                              and disclosure_intent is None and message.platform.value == "discord"
                              else None)
        # Critical path: don't make an extra identity SQL round-trip for
        # ordinary chat. The local parser costs no storage/provider calls.
        temporal_recall = (
            temporal_candidate if temporal_candidate is not None
            and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)
            else None
        )
        if (local_intents_allowed and decision.action == RoutingAction.RESPOND and explicit_memory is None
                and recall_intent is None and disclosure_intent is None):
            control = self.presence_control.handle(
                message.text,
                speaker_entity_id=decision.speaker_entity_id,
                account_scope=message.account_scope,
            )
            if control is not None:
                result = self._presence_control_result(message, decision, control)
                result = result.model_copy(update={"duplicate": duplicate_recovery})
                self._log_result(result, provider="local_control", fallback_used=False)
                return result

        if explicit_memory is None and recall_intent is None and disclosure_intent is None:
            quoted = await self._quoted_sticker_observation(message, decision)
            if quoted is not None:
                text, reason, cited_source = quoted
                session = self._session_ref(message)
                if (self._source_invalidated(message)
                        or (cited_source and self.reflections.source_invalidated(
                            session, self._hash(cited_source), 1))
                        or not self.attention.floor.validate_reply(message, decision)):
                    return self._invalidated_result(message)
                if not public_text_allowed(text) or not audience_text_allowed(text, audience_id=session):
                    return InboundResult(decision=decision.model_copy(update={
                        "action": RoutingAction.SILENCE,
                        "reason_codes": [*decision.reason_codes, "CONFIDENTIAL_OUTPUT_SUPPRESSED"],
                    }))
                metadata = {
                    "provider": "local_sticker_vision",
                    "transport_revision": message.transport_revision,
                    "delivery_message_id": message.message_id,
                }
                if cited_source:
                    metadata["quoted_sticker_source_id"] = cited_source
                # Reply from the exact one-shot evidence only. Do not feed the
                # specialist turn back into the ordinary asynchronous expression
                # learning or sticker response selection path.
                delivery = message.model_copy(update={
                    "current_sticker": None, "quoted_sticker": None,
                    "expressions": [], "available_expressions": [],
                })
                outbound = await self._queue_generated_outbound(
                    delivery, decision, text, metadata=metadata, reason_codes=[reason],
                )
                result = InboundResult(decision=decision, outbound=[outbound])
                self._log_result(result, provider="local_sticker_vision", fallback_used=False)
                return result

        # Specialist visual perception is explicitly authorized by attention,
        # identity, privacy and consent; never send an unverified/group image to Groq.
        visual_observation = await self._incoming_visual_observation(message, decision)
        if (visual_observation is not None or message.incoming_image is not None
                or message.incoming_images) and self._source_invalidated(message):
            return self._invalidated_result(message)
        if visual_observation is not None and not message.text.strip():
            if visual_observation.get("observation_version") == 3:
                cognitive_text = "[Usuário enviou múltiplas imagens; consulte o estado de cada observação visual.]"
            elif visual_observation.get("status") == "analyzed":
                cognitive_text = "[Usuário enviou uma imagem]"
            else:
                # This is a Core-generated transport note, not claimed OCR or
                # user text. Make image-only failures explicit to the model.
                cognitive_text = (
                    "[Usuário enviou uma imagem, porém a percepção visual não "
                    "conseguiu acessá-la. Não descreva conteúdo não observado.]"
                )
        # Only the verified owner in their private Discord DM may ask the
        # Core to retrieve live public-web evidence. Transport message content
        # cannot grant this capability to another actor or a public channel.
        from amora.web_tools import parse_web_intent
        web_owner_verified = bool(
            local_intents_allowed and decision.action == RoutingAction.RESPOND
            and message.platform.value == "discord"
            and message.channel_type == ChannelType.DM
            and message.remote_processing_allowed
            and message.privacy_scope.value == "PERSONAL"
            and parse_web_intent(message.text) is not None
            and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)
        )
        voice_topic = None
        if (local_intents_allowed and discord_voice.enabled() and decision.action == RoutingAction.RESPOND
                and message.platform.value == "discord" and message.channel_type == ChannelType.DM
                and message.remote_processing_allowed and message.privacy_scope.value == "PERSONAL"
                and len(message.sender_identifiers) == 1
                and message.sender_identifiers[0].identifier_type == "discord_user_id"
                and not message.attachments and not message.incoming_image and not message.incoming_images
                and not message.incoming_image_status and not message.expressions
                and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)):
            voice_topic = discord_voice.request_topic(message.text)
        if voice_topic == "":
            if self._source_invalidated(message) or not self.attention.floor.validate_reply(message, decision):
                return self._invalidated_result(message)
            # A bare audio request plays a short sample. Never turn nearby
            # private messages into speech or ask the dialogue model to improvise.
            outbound = await self._queue_generated_outbound(
                message, decision, discord_voice.VOICE_SAMPLE_TEXT,
                metadata={
                    "provider": "local_discord_voice_sample",
                    "transport_revision": message.transport_revision,
                    "delivery_message_id": message.message_id,
                    "remote_processing_allowed": True,
                    discord_voice.VOICE_REQUEST: True,
                },
                reason_codes=["DISCORD_VOICE_SAMPLE_REQUESTED"],
            )
            result = InboundResult(decision=decision, duplicate=duplicate_recovery, outbound=[outbound])
            self._log_result(result, provider="local_discord_voice_sample", fallback_used=False)
            return result

        request = CognitiveRequest(
            text=cognitive_text,
            speaker_id=actor_id,
            target_id=("ENTITY_AMORA" if decision.action == RoutingAction.RESPOND else None),
            source_event_id=None,
            session_id=self._session_ref(message),
            privacy_scope=message.privacy_scope,
            remote_processing_allowed=message.remote_processing_allowed,
            turn_id=self._turn_id(message),
            metadata={
                "surface": "platform_messaging",
                "web_owner_verified": web_owner_verified,
                "platform": message.platform.value,
                "channel_type": message.channel_type.value,
                "conversation_ref": self._conversation_ref(message),
                "platform_message_id_hash": self._hash(message.message_id),
                "platform_sent_at": message.timestamp.isoformat(),
                "native_message_id_hash": self._hash(message.native_source_message_id),
                "transport_revision": message.transport_revision,
                "social_attention_score": decision.score,
                "social_attention_reasons": list(decision.reason_codes),
                "floor_generation": decision.floor_generation,
                "memory_consolidation": message.remote_processing_allowed and not voice_ingest,
                **({"input_modality": "discord_voice_transcript"} if voice_ingest else {}),
                "observed_only": decision.action == RoutingAction.CONTEXT_ONLY,
                "relationship_learning": False,
                "messaging_audit": True,
                "visual_observation": visual_observation,
                "provider_total_budget_seconds": self.provider_total_budget_seconds,
                "provider_attempt_budget_seconds": self.provider_attempt_budget_seconds,
            },
        )
        if (local_intents_allowed and decision.action == RoutingAction.RESPOND
                and message.channel_type == ChannelType.DM
                and message.platform.value == "discord"
                and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)):
            from amora.agenda.intent import parse_agenda_text
            agenda_intent = parse_agenda_text(message.text, self.clock.now())
            if agenda_intent is not None:
                request.metadata["agenda_owner_command"] = True
                request.metadata["reflection_enqueue_requested"] = False
                request.metadata["memory_consolidation"] = False
                await self.cognition.observe_input_async(request)
                result = self._agenda_result(message, decision, request, agenda_intent)
                result = result.model_copy(update={"duplicate": duplicate_recovery})
                self._log_result(result, provider="local_agenda", fallback_used=False)
                return result

        if explicit_memory is not None:
            # The direct request owns its own receipt, so neither the provider
            # nor the automatic reflection queue can claim/duplicate its write.
            request.metadata["explicit_memory_request"] = True
            request.metadata["reflection_enqueue_requested"] = False
            request.metadata["memory_consolidation"] = False
            await self.cognition.observe_input_async(request)
            result = self._explicit_memory_result(message, decision, request, explicit_memory)
            result = result.model_copy(update={"duplicate": duplicate_recovery})
            self._log_result(result, provider="local_control", fallback_used=False,
                             cognitive_reason_codes=list(result.outbound[0].metadata.get("cognitive_reason_codes", []))
                             if result.outbound else [],
                             remote_processing_allowed=message.remote_processing_allowed)
            return result

        if disclosure_intent is not None:
            request.metadata["memory_disclosure_request"] = True
            request.metadata["reflection_enqueue_requested"] = False
            request.metadata["memory_consolidation"] = False
            await self.cognition.observe_input_async(request)
            result = self._memory_disclosure_result(message, decision, request, disclosure_intent)
            result = result.model_copy(update={"duplicate": duplicate_recovery})
            self._log_result(result, provider="local_control", fallback_used=False,
                             cognitive_reason_codes=list(result.outbound[0].metadata.get("cognitive_reason_codes", []))
                             if result.outbound else [],
                             remote_processing_allowed=message.remote_processing_allowed)
            return result

        if temporal_recall is not None:
            request.metadata["explicit_memory_recall"] = True
            request.metadata["temporal_memory_recall"] = True
            request.metadata["reflection_enqueue_requested"] = False
            request.metadata["memory_consolidation"] = False
            await self.cognition.observe_input_async(request)
            result = self._temporal_recall_result(message, decision, request, temporal_recall)
            result = result.model_copy(update={"duplicate": duplicate_recovery})
            self._log_result(result, provider="local_control", fallback_used=False,
                             cognitive_reason_codes=list(result.outbound[0].metadata.get("cognitive_reason_codes", []))
                             if result.outbound else [],
                             remote_processing_allowed=message.remote_processing_allowed)
            return result

        if recall_intent is not None:
            request.metadata["explicit_memory_recall"] = True
            request.metadata["reflection_enqueue_requested"] = False
            request.metadata["memory_consolidation"] = False
            await self.cognition.observe_input_async(request)
            result = self._explicit_recall_result(message, decision, request, recall_intent)
            result = result.model_copy(update={"duplicate": duplicate_recovery})
            self._log_result(result, provider="local_control", fallback_used=False,
                             cognitive_reason_codes=list(result.outbound[0].metadata.get("cognitive_reason_codes", []))
                             if result.outbound else [],
                             remote_processing_allowed=message.remote_processing_allowed)
            return result

        from amora.cognition.fiction_scene import SCENE_KEY, scene_intent
        scene_mode = scene_intent(message.text) if (
            decision.action == RoutingAction.RESPOND and not web_owner_verified
            and message.platform.value == "discord" and message.channel_type == ChannelType.DM
            and message.privacy_scope == PrivacyScope.PERSONAL and message.remote_processing_allowed
            and not message.attachments and not message.incoming_image and not message.incoming_images
        ) else None
        if scene_mode and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id):
            scene = ({"mode": "start", "premise": message.text.strip()[:700]}
                     if scene_mode == "start" else await self._previous_fiction_scene(message, request))
            if scene:
                request._fiction_authorized = True
                request.metadata[SCENE_KEY] = {**scene, "outbound_id": str(self._outbound_id(message))}
                request.metadata["memory_consolidation"] = False
                request.metadata["emotion_persistence"] = False
                request.metadata["fictional_output"] = True

        enqueue_reflection = not voice_ingest and SCENE_KEY not in request.metadata and message.remote_processing_allowed and (
            decision.action == RoutingAction.RESPOND or (
                decision.action == RoutingAction.CONTEXT_ONLY
                and decision.speaker_entity_id is not None
                and os.getenv("AMORA_REFLECTION_OBSERVED", "0") == "1"
            )
        )
        # Persist the intent with the input. The queue reconciles the crash
        # window between these separate writes, without importing old history.
        request.metadata["reflection_enqueue_requested"] = enqueue_reflection
        # Only source-grounded named assertions in a verified, consented owner
        # DM may use the local versioned-memory reflection path. General
        # narrative, suggestions, and ambiguous pronouns stay on the ordinary
        # inference path and never supersede a named fact automatically.
        if (enqueue_reflection and decision.action == RoutingAction.RESPOND
                and message.platform.value=="discord" and message.channel_type==ChannelType.DM
                and message.privacy_scope==PrivacyScope.PERSONAL
                and not message.attachments and not message.incoming_images and not message.incoming_image
                and not request.metadata.get("test_mode")):
            from amora.memory.versioned_fact import owner_fact_units
            if owner_fact_units(message.text) and is_verified_owner(
                    self.attention.profiles,message,decision.speaker_entity_id):
                request.metadata["owner_fact_assertion"]=True
        durable = bool(
            voice_topic is None and self.durable_replies is not None and durable_audit is not None
            and durable_audit.metadata.get("durable_reply_transport")
            and self.durable_replies.eligible(message, decision)
        )
        if durable:
            # The existing audit owns the original exact text and the
            # allowlisted reconstruction data. Cognitive metadata carries
            # only its reference, not native transport IDs or attachment bytes.
            request.text = message.text
            request.metadata.update({
                "reply_enqueue_requested": True,
                "reply_audit_id": str(durable_audit.id),
                "reply_outbound_id": str(self._outbound_id(message)),
            })
        if durable:
            return await self.durable_replies.accept(
                message, decision, request, duplicate=duplicate_recovery)
        await self.cognition.observe_input_async(request)
        if enqueue_reflection:
            self.reflections.enqueue(request)

        if decision.action == RoutingAction.CONTEXT_ONLY:
            await self.cognition.record_turn_decision_async(
                request,
                "LISTEN",
                [*decision.reason_codes, "MESSAGING_CONTEXT_ONLY"],
                decision.score,
            )
            result = InboundResult(decision=decision, duplicate=duplicate_recovery)
            self._log_result(result, remote_processing_allowed=message.remote_processing_allowed)
            return result

        if decision.action != RoutingAction.RESPOND:
            result = InboundResult(decision=decision, duplicate=duplicate_recovery)
            self._log_result(result, remote_processing_allowed=message.remote_processing_allowed)
            return result

        await self.cognition.record_turn_decision_async(
            request,
            "TAKE_TURN",
            [*decision.reason_codes, "MESSAGING_REPLY_AUTHORIZED"],
            decision.score,
        )

        if (message.platform.value == "discord" and message.channel_type == ChannelType.DM
                and decision.speaker_entity_id is not None and _GENERATION_LEASE.get() is not None):
            self._active_dm_progress.add(str(request.turn_id))

        appraise = getattr(self.conversation, "_appraise_interaction", None)
        if SCENE_KEY not in request.metadata and callable(appraise):
            with span("interaction_appraisal"):
                await appraise(
                    cognitive_text,
                    speaker_id=actor_id,
                    addressee_id="ENTITY_AMORA",
                    source_event_id=request.turn_id,
                    privacy_scope=message.privacy_scope,
                    metadata=request.metadata,
                )

        # Remote generation failures must not masquerade as a social acknowledgement.
        # Local-only conversation retains its legitimate local composition.
        fallback = (
            self.conversation.composer.operational_provider_fallback()
            if message.remote_processing_allowed
            else self.conversation.composer.fallback_dialogue(cognitive_text, speaker_id=actor_id)
        )
        provider: str | None = None
        model: str | None = None
        fallback_used = False
        cognitive_reasons: list[str] = []
        cognitive_turn_id = str(request.turn_id)
        generation_started = self.clock.monotonic()
        web_capture_source: str | None = None
        web_capture_requested = False
        web_capture_id = hashlib.sha256(str(self._outbound_id(message)).encode()).hexdigest()[:24]
        plan = None
        set_ms("messaging_pre_cognition_ms", elapsed_ms(ingress_started))
        set_value("_critical_phase", "cognition")
        cognition_started = perf_counter()
        from amora.cognition.surface_performance import SYNC_REALIZATION_RETRY
        lease = _GENERATION_LEASE.get()
        # Allow one smaller request only in the verified private owner route.
        # No additional identity or storage call unless a provider rejects size.
        async def retry_guard():
            if (lease is None or not message.remote_processing_allowed
                    or message.privacy_scope != PrivacyScope.PERSONAL
                    or not is_verified_owner(self.attention.profiles,message,decision.speaker_entity_id)):
                return False
            if self._source_invalidated(message):
                return False
            return bool(await self._generation_call(message,"renew",*lease))
        retry_eligible = (
            lease is not None and message.platform.value == "discord"
            and message.channel_type == ChannelType.DM
            and message.privacy_scope == PrivacyScope.PERSONAL
            and message.remote_processing_allowed
            and decision.speaker_entity_id == "PERSON_BK"
            and visual_observation is None and not message.attachments
        )
        retry_token = SYNC_REALIZATION_RETRY.set(
            (str(request.turn_id),retry_guard) if retry_eligible else None)
        # Observability only: no candidate content crosses the worker boundary.
        # Keep the verified owner and source lease gates, opt in explicitly.
        from .realtime_projection import CandidateAudit, shadow_enabled
        from amora.cognition.realtime_candidates import CANDIDATE_SINK
        shadow = (CandidateAudit() if shadow_enabled() and retry_eligible
                  and is_verified_owner(self.attention.profiles,message,decision.speaker_entity_id)
                  else None)
        shadow_token = CANDIDATE_SINK.set(shadow) if shadow is not None else None
        from contextlib import nullcontext
        from amora.cognition.providers_oneaiapikey import grant_verified_owner_dm, oneai_owner_dm_enabled
        limited_dm = (
            oneai_owner_dm_enabled() and retry_eligible
            and request.text == message.text and not web_owner_verified
            and not message.incoming_image and not message.incoming_images
            and not message.expressions and not message.incoming_image_status
            and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)
        )
        try:
            with grant_verified_owner_dm(request.turn_id, message.text, retry_guard) if limited_dm else nullcontext():
                plan = await asyncio.wait_for(
                    self.cognition.respond_observed(request, on_segment=None, fallback_text=fallback),
                    timeout=self.cognition_timeout_seconds,
                )
            if self._source_invalidated(message):
                return self._invalidated_result(message)
            if isinstance(visual_observation,dict) and visual_observation.get("observation_version")==4:
                for field in ("historical_manifest","latest_manifest"):
                    source=visual_observation.get(field)
                    if source is not None:
                        try:
                            still_current=await self._visual_checkpoint_call(message,"source_current",
                                request.session_id,source["message_hash"],source["revision"])
                        except Exception:
                            still_current=False
                        if not still_current or not is_verified_owner(self.attention.profiles,message,decision.speaker_entity_id):
                            return self._invalidated_result(message)
            provider = plan.provider
            model = plan.model
            fallback_used = bool(plan.fallback_used)
            cognitive_reasons = list(plan.reason_codes)
            cognitive_turn_id = str(plan.turn_id)
            text = (plan.display_text or plan.speech_text or fallback).strip()
            if "CONFIDENTIAL_OUTPUT_SUPPRESSED" in cognitive_reasons:
                text = ""
            elif message.channel_type != ChannelType.GROUP or (
                public_text_allowed(text) and public_text_allowed(plan.speech_text or "")
                and audience_text_allowed(text, audience_id=request.session_id)
                and audience_text_allowed(plan.speech_text or "", audience_id=request.session_id)
            ):
                await self.cognition.emit_event(plan)
            else:
                text = ""
                cognitive_reasons.append("CONFIDENTIAL_OUTPUT_SUPPRESSED")
        except TimeoutError:
            fallback_used = True
            cognitive_reasons = [
                "MESSAGING_COGNITION_HARD_TIMEOUT",
                "LOCAL_FALLBACK",
                "OPERATIONAL_TIMEOUT_FALLBACK",
            ]
            text = self.conversation.composer.operational_timeout_fallback().strip()
            self.store.add_inbound_reason(
                platform=message.platform,
                account_scope=message.account_scope,
                conversation_id=message.conversation_id,
                message_id=message.message_id,
                reason="MESSAGING_COGNITION_HARD_TIMEOUT",
            )
            _LOG.warning(
                "messaging_cognition_timeout timeout_seconds=%.1f remote_processing_allowed=%s",
                self.cognition_timeout_seconds,
                message.remote_processing_allowed,
            )
        finally:
            SYNC_REALIZATION_RETRY.reset(retry_token)
            if shadow_token is not None:
                CANDIDATE_SINK.reset(shadow_token)
                _LOG.info("realtime_shadow", extra={"turn_id":str(request.turn_id), **shadow.finish()})

        # Even a *hard* provider timeout can occur AFTER web results arrived.
        # Compose public links outside the generation try/except so a failed
        # conversational model cannot hide sources the Core already found.
        if web_owner_verified and text and "CONFIDENTIAL_OUTPUT_SUPPRESSED" not in cognitive_reasons:
            from amora.messaging.web_delivery import (
                compose_web_delivery, requested_screenshot_source,
                screenshot_requested, neutralize_screenshot_claims,
            )
            core_nav = getattr(self.cognition, "_owner_web_navigator", None)
            core_delivery = (
                core_nav.current_delivery(request.session_id)
                if core_nav is not None else {"sources": [], "references": []}
            )
            intent = parse_web_intent(message.text)
            capture_retry = bool(intent is not None and intent.action == "capture_retry")
            web_capture_requested = screenshot_requested(message.text) or capture_retry
            retry_source = (core_nav.current_capture_target(request.session_id)
                            if capture_retry and core_nav is not None else None)
            plan_meta = plan.metadata if plan is not None else {}
            sources = (plan_meta.get("web_sources") or core_delivery["sources"])[:5]
            references = (
                core_delivery["references"]
                if intent is not None and intent.action in {"saved_links", "web_history", "pin_results"}
                else (plan_meta.get("web_references") or [])
                if intent is not None and intent.action in {"describe_link", "pin_detail"}
                else (plan_meta.get("web_references") or core_delivery["references"])
            )
            text, _ = compose_web_delivery(
                text, intent=intent, sources=sources, references=references,
                session_references=core_delivery["references"],
                owner_verified=True,
            )
            web_capture_source = requested_screenshot_source(
                message.text, intent, sources=sources, references=references,
                session_references=core_delivery["references"], owner_verified=True,
                authorized_retry_url=retry_source,
            )
            if web_capture_source and core_nav is not None:
                # Register only an explicitly authorized public URL, never a
                # model-made link or arbitrary unrelated image from chat.
                core_nav.remember_capture_request(request.session_id, web_capture_source)
            _LOG.info(
                "web_capture_request capture_id=%s turn_id=%s outbound_id=%s target_hash=%s kind=%s requested=%s authorized=%s",
                web_capture_id, request.turn_id, self._outbound_id(message),
                hashlib.sha256(web_capture_source.encode()).hexdigest()[:24] if web_capture_source else "-",
                intent.action if intent is not None else "none",
                web_capture_requested, bool(web_capture_source),
            )
            if web_capture_requested:
                if intent is not None and intent.action in {"capture", "capture_retry"}:
                    # Screenshot-only command: the language model has no
                    # authority to claim capture/upload success. Discord is
                    # the sole transport receipt.
                    text = (
                        "Vou solicitar o envio do print desta página. "
                        "Só considere entregue se o arquivo aparecer como "
                        "anexo nesta mensagem."
                        if web_capture_source else
                        "Não tenho uma captura web recente autorizada para "
                        "enviar. Abra a página e peça o print novamente."
                    )
                else:
                    text = neutralize_screenshot_claims(text)

        set_ms("messaging_cognition_ms", elapsed_ms(cognition_started))
        set_value("_critical_phase", "delivery")
        if message.channel_type == ChannelType.GROUP and not self.attention.floor.validate_reply(message, decision):
            self.store.add_inbound_reason(
                platform=message.platform,
                account_scope=message.account_scope,
                conversation_id=message.conversation_id,
                message_id=message.message_id,
                reason="REPLY_LEASE_INVALIDATED",
            )
            result = InboundResult(
                decision=decision.model_copy(
                    update={
                        "action": RoutingAction.SILENCE,
                        "reason_codes": [*decision.reason_codes, "REPLY_LEASE_INVALIDATED"],
                    }
                ),
                duplicate=duplicate_recovery,
            )
            self._log_result(
                result,
                provider=provider,
                fallback_used=fallback_used,
                cognitive_reason_codes=cognitive_reasons,
                remote_processing_allowed=message.remote_processing_allowed,
            )
            return result

        if message.channel_type == ChannelType.GROUP and not (public_text_allowed(text) and audience_text_allowed(text, audience_id=request.session_id)):
            text = ""
            cognitive_reasons.append("CONFIDENTIAL_OUTPUT_SUPPRESSED")

        if not text:
            suppression_reason = ("CONFIDENTIAL_OUTPUT_SUPPRESSED"
                                  if "CONFIDENTIAL_OUTPUT_SUPPRESSED" in cognitive_reasons
                                  else "EMPTY_REALIZATION_SUPPRESSED")
            self.store.add_inbound_reason(
                platform=message.platform,
                account_scope=message.account_scope,
                conversation_id=message.conversation_id,
                message_id=message.message_id,
                reason=suppression_reason,
            )
            result = InboundResult(
                decision=decision.model_copy(
                    update={
                        "reason_codes": [*decision.reason_codes, suppression_reason],
                    }
                ),
                duplicate=duplicate_recovery,
            )
            self._log_result(
                result,
                provider=provider,
                fallback_used=fallback_used,
                cognitive_reason_codes=cognitive_reasons,
                remote_processing_allowed=message.remote_processing_allowed,
            )
            return result

        outbound = await self._queue_generated_outbound(
            message,
            decision,
            text,
            metadata={
                "cognitive_turn_id": cognitive_turn_id,
                "generation_latency_ms": max(0, round((self.clock.monotonic() - generation_started) * 1000)),
                "generation_stage": ("local" if not message.remote_processing_allowed else "fallback" if fallback_used else "realization"),
                "generation_error_code": cognitive_reasons[0] if message.remote_processing_allowed and fallback_used and cognitive_reasons else None,
                "provider": provider,
                "model": model,
                "fallback_used": fallback_used,
                "cognitive_reason_codes": cognitive_reasons,
                "remote_processing_allowed": message.remote_processing_allowed,
                "floor_generation": decision.floor_generation,
                "attention_score": decision.score,
                "transport_revision": message.transport_revision,
                "delivery_message_id": message.message_id,
                **({"selected_memory_ids": list(plan._delivery_memory_ids)}
                   if (plan is not None and plan._delivery_memory_ids
                       and message.platform.value == "discord"
                       and message.channel_type == ChannelType.DM) else {}),
                **({discord_voice.VOICE_REQUEST: True}
                   if (voice_tag or voice_topic is not None or voice_ingest == discord_voice_ingress.NOTE_OK)
                   and not web_capture_requested and not fallback_used else {}),
                **({discord_voice_ingress.VOICE_INGEST: voice_ingest} if voice_ingest else {}),
                **({discord_voice.VOICE_TAG: True} if voice_tag else {}),
                **({"web_capture_requested": True, "web_capture_id": web_capture_id,
                    "web_capture_turn_id": str(request.turn_id)} if web_capture_requested else {}),
                **({"web_capture_source": web_capture_source,
                    "web_capture_owner_verified": True} if web_capture_source and web_owner_verified else {}),
            },
            reason_codes=["CORE_OUTBOUND_ENQUEUED", *cognitive_reasons],
        )
        result = InboundResult(decision=decision, duplicate=duplicate_recovery, outbound=[outbound])
        self._log_result(
            result,
            provider=provider,
            fallback_used=fallback_used,
            cognitive_reason_codes=cognitive_reasons,
            remote_processing_allowed=message.remote_processing_allowed,
        )
        return result

    async def _previous_fiction_scene(self, message, request):
        from amora.cognition.fiction_scene import SCENE_KEY, RENDERED_REASON
        from amora.events import PrivacyScope
        store = self.cognition.store
        options = dict(limit=5, session_id=request.session_id, speaker_id=request.speaker_id,
                       exclude_invalidated=True)
        lane = getattr(store, "async_lane", None)
        rows = await lane.call("list_messages", **options) if lane else store.list_messages(**options)
        previous = next((row for row in reversed(rows) if row.turn_id != request.turn_id
                         and row.metadata.get("surface") == "platform_messaging"
                         and not row.metadata.get("observed_only")), None)
        if (previous is None or previous.privacy_scope != PrivacyScope.PERSONAL
                or not previous.remote_processing_allowed or previous.metadata.get("test_mode")):
            return None
        scene = previous.metadata.get(SCENE_KEY)
        if (not isinstance(scene, dict) or not isinstance(scene.get("outbound_id"), str)
                or not isinstance(scene.get("premise"), str)):
            return None
        outbound = await self._audit_call(message, "get_outbound", scene["outbound_id"])
        if (outbound is None or outbound.status.value != "sent"
                or outbound.platform != message.platform or outbound.account_scope != message.account_scope
                or outbound.conversation_id != message.conversation_id
                or outbound.target_entity_id != request.speaker_id
                or outbound.metadata.get("cognitive_turn_id") != str(previous.turn_id)
                or RENDERED_REASON not in outbound.metadata.get("cognitive_reason_codes", [])):
            return None
        return {"mode": "continue", "premise": scene["premise"], "last_beat": outbound.text[-1100:]}

    def _completed_duplicate_result(
        self,
        message: InboundMessage,
        audit: MessagingAuditRecord,
    ) -> InboundResult | None:
        outbound = self.store.get_outbound(self._outbound_id(message))
        _, actor_ref = self.attention.resolve_speaker(message)
        reasons = list(audit.reason_codes)
        if outbound is not None:
            decision = AttentionDecision(
                action=RoutingAction.RESPOND,
                score=1.0,
                speaker_entity_id=audit.speaker_entity_id,
                speaker_actor_ref=actor_ref,
                addressee_id="ENTITY_AMORA",
                reason_codes=[*reasons, "DUPLICATE_OUTBOUND_REUSED"],
            )
            if outbound.metadata.get("memory_disclosure") and not self._disclosure_replay_allowed(message, decision, outbound):
                self.store.cancel_outbound(outbound.id, reason="MEMORY_DISCLOSURE_STALE")
                return self._invalidated_result(message)
            return InboundResult(decision=decision, duplicate=True, outbound=[outbound])

        terminal_reason = next((reason for reason in reasons if reason in _TERMINAL_DUPLICATE_REASONS), None)
        action = RoutingAction.SILENCE if terminal_reason is not None else audit.routing_action
        if action == RoutingAction.CONTEXT_ONLY and self.cognition.store.get_message_by_dedupe(
                f"cognitive-input:{self._turn_id(message)}") is None:
            return None
        if action is not None and action != RoutingAction.RESPOND:
            return InboundResult(
                decision=AttentionDecision(
                    action=action,
                    score=0.0,
                    speaker_entity_id=audit.speaker_entity_id,
                    speaker_actor_ref=actor_ref,
                    reason_codes=[*reasons, "DUPLICATE_TERMINAL_REUSED"],
                ),
                duplicate=True,
            )
        if audit.responded:
            return InboundResult(
                decision=AttentionDecision(
                    action=RoutingAction.SILENCE,
                    score=0.0,
                    speaker_entity_id=audit.speaker_entity_id,
                    speaker_actor_ref=actor_ref,
                    reason_codes=[*reasons, "DUPLICATE_RESPONDED_WITHOUT_OUTBOUND"],
                ),
                duplicate=True,
            )
        return None

    def _agenda_result(self, message, decision, request, intent) -> InboundResult:
        """Only a verified private owner request can create or cancel an agenda."""
        from zoneinfo import ZoneInfo
        from amora.agenda import AgendaCreate, AgendaService

        service = AgendaService(self.store.database, self.clock, self.store)
        reason = "AGENDA_OWNER_COMMAND"
        if intent.kind == "create":
            try:
                created = service.create(
                    AgendaCreate(request_id=request.turn_id, text=intent.content,
                                 due_at=intent.due_at, interval_minutes=intent.interval_minutes,
                                 until_at=intent.until_at),
                    target={"account_scope": message.account_scope,
                            "conversation_id": message.conversation_id,
                            "external_actor_id": message.sender_identifiers[0].external_actor_id},
                )
                at = created.due_at.astimezone(ZoneInfo(created.timezone)).strftime("%d/%m/%Y às %H:%M")
                if created.interval_minutes:
                    text = f"Anotei: a cada {created.interval_minutes} minutos a partir de {at}, até o horário final definido."
                else:
                    text = f"Tá agendado para {at}. Vou te avisar no Discord."
                reason = "AGENDA_CREATED"
            except ValueError as exc:
                reason = str(exc)
                text = "Não consegui salvar esse horário. Confira a data e se seu Discord privado está vinculado."
        elif intent.kind in {"cancel_search", "list"}:
            items = service.list(year=intent.year, include_cancelled=False)
            if intent.content and intent.kind == "cancel_search":
                items = [item for item in items if intent.content.casefold() in item.text.casefold()]
            if intent.kind == "list" or len(items) != 1:
                shown = items[:8]
                text = ("Tenho essas agendas:\n" + "\n".join(
                    f"• {item.due_at.astimezone(ZoneInfo(item.timezone)):%d/%m/%Y %H:%M} — {item.text[:70]} (ID {str(item.id)[:8]})"
                    for item in shown
                ) if shown else "Não encontrei uma agenda ativa com essa descrição.")
                if len(items) > 8:
                    text += f"\nE mais {len(items)-8} agendas. Veja a lista na Web."
                if intent.kind == "cancel_search" and len(items) > 1:
                    text += "\nQual dessas você quer cancelar? Pode abrir a Agenda na Web."
                reason = "AGENDA_SEARCH"
            else:
                service.cancel(items[0].id)
                text = "Cancelei aquela agenda. Não vou enviar os próximos avisos dela."
                reason = "AGENDA_CANCELLED"
        else:
            reason = "AGENDA_NEEDS_DETAIL"
            text = {
                "need_time": "Qual horário e minuto você quer que eu use? Ex.: 11/11/2030 às 15:30.",
                "need_content": "O que exatamente você quer que eu te diga?",
                "need_end": "Até quando devo repetir isso? Pode falar 'o dia todo'.",
                "invalid_interval": "Para repetir mensagens, o intervalo mínimo é de 10 minutos.",
                "need_valid_date": "Essa data não existe. Me diz uma data válida.",
                "no_time_left_today": "Já não cabe outra repetição hoje. Quer agendar para amanhã?",
            }.get(intent.kind, "Preciso de uma data e uma mensagem para agendar.")
        outbound = self._queue_outbound(
            message, decision, text,
            metadata={"local_control": True, "agenda_command": intent.kind,
                      "agenda_reason": reason, "transport_revision": message.transport_revision,
                      "delivery_message_id": message.message_id},
            reason_codes=[reason, "LOCAL_AGENDA_OWNER_COMMAND"],
        )
        return InboundResult(decision=decision, outbound=[outbound])

    def _presence_control_result(
        self,
        message: InboundMessage,
        decision: AttentionDecision,
        control: PresenceControlOutcome,
    ) -> InboundResult:
        reason = (
            "PLATFORM_PRESENCE_CONTROL_EXECUTED"
            if control.authorized and control.executed
            else "PLATFORM_PRESENCE_CONTROL_STATUS"
            if control.authorized
            else "PLATFORM_PRESENCE_CONTROL_DENIED"
        )
        self.store.add_inbound_reason(
            platform=message.platform,
            account_scope=message.account_scope,
            conversation_id=message.conversation_id,
            message_id=message.message_id,
            reason=reason,
        )

        if message.channel_type == ChannelType.GROUP and not self.attention.floor.validate_reply(message, decision):
            return InboundResult(
                decision=decision.model_copy(
                    update={
                        "action": RoutingAction.SILENCE,
                        "reason_codes": [*decision.reason_codes, "REPLY_LEASE_INVALIDATED"],
                    }
                )
            )

        outbound = self._queue_outbound(
            message,
            decision,
            control.response_text,
            metadata={
                "local_control": True,
                "presence_control_action": control.intent.action.value,
                "presence_control_platform": control.intent.platform.value,
                "presence_control_authorized": control.authorized,
                "presence_control_executed": control.executed,
                "transport_revision": message.transport_revision,
                "delivery_message_id": message.message_id,
            },
            reason_codes=[reason, "LOCAL_DETERMINISTIC_CONTROL_REPLY"],
        )
        return InboundResult(decision=decision, outbound=[outbound])

    def _disclosure_replay_allowed(self, message, decision, outbound) -> bool:
        return (
            message.channel_type == ChannelType.GROUP
            and is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id)
            and outbound.status.value != "cancelled"
            and self.store.disclosure_is_current(outbound)
            and public_text_allowed(outbound.text)
            and audience_text_allowed(outbound.text, audience_id=self._session_ref(message))
        )

    def _memory_disclosure_result(self, message, decision, request, intent) -> InboundResult:
        from datetime import timedelta
        from amora.events import PrivacyScope

        grant = None
        if message.channel_type != ChannelType.GROUP:
            reason = "MEMORY_DISCLOSURE_GROUP_REQUIRED"
            text = "Para compartilhar uma lembrança aqui, faça o pedido no canal de destino."
        elif not self.attention.floor.validate_reply(message, decision):
            return self._invalidated_result(message)
        elif not is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id):
            reason = "MEMORY_DISCLOSURE_AUTHORITY_REJECTED"
            text = "Não posso compartilhar lembranças pessoais por esse pedido."
        elif message.privacy_scope not in {PrivacyScope.PERSONAL, PrivacyScope.PUBLIC, PrivacyScope.SOCIAL}:
            reason = "MEMORY_DISCLOSURE_PRIVACY_BLOCKED"
            text = "Não posso compartilhar uma lembrança com essa classificação de privacidade."
        elif not intent.valid:
            reason = "MEMORY_DISCLOSURE_NEEDS_TOPIC"
            text = "Indique uma lembrança específica que você quer compartilhar neste canal."
        else:
            memory_store = self.cognition.compiler.memory.store
            if intent.record_id:
                record = memory_store.shareable_owner_record(OWNER_ENTITY_ID, intent.record_id)
                records, complete = ([record] if record else []), True
            else:
                records, complete = memory_store.recall_owner_records(
                    OWNER_ENTITY_ID, intent.topic, limit=2, share_only=True)
            if not complete or len(records) > 1:
                reason = "MEMORY_DISCLOSURE_AMBIGUOUS"
                text = ("Preciso de uma lembrança mais específica. Confira no privado qual registro quer "
                        "compartilhar e autorize somente ele aqui.")
            elif not records:
                reason = "MEMORY_DISCLOSURE_NO_ELIGIBLE_MATCH"
                text = "Não encontrei uma lembrança que possa compartilhar por esse pedido. Podemos conferir no privado."
            else:
                record = records[0]
                excerpt = disclosure_excerpt(record, intent)
                if excerpt is None:
                    reason = "MEMORY_DISCLOSURE_NEEDS_REVIEW"
                    text = "Não consegui selecionar um trecho seguro e específico. Vamos conferir no privado."
                else:
                    reason = "MEMORY_DISCLOSURE_AUTHORIZED"
                    text = render_memory_reply([(record, excerpt)])
                    # Bind the exact record version to this one outbound/turn.
                    # No scope or remote-consent mutation, no provider payload.
                    grant = {"record_id": str(record.id), "updated_at": record.updated_at.isoformat(),
                             "owner_id": OWNER_ENTITY_ID, "session_id": request.session_id,
                             "turn_id": str(request.turn_id),
                             "expires_at": (self.clock.now() + timedelta(minutes=5)).isoformat(),
                             "source_excerpt": excerpt}
        if message.channel_type == ChannelType.GROUP and (
                not public_text_allowed(text) or not audience_text_allowed(text, audience_id=request.session_id)
                or (grant is not None and (
                    not public_text_allowed(grant["source_excerpt"])
                    or not audience_text_allowed(grant["source_excerpt"], audience_id=request.session_id)))):
            # Do not echo a blocked excerpt or confirm the existence of a record.
            grant = None
            reason = "MEMORY_DISCLOSURE_POLICY_BLOCKED"
            text = "Não posso compartilhar essa informação neste canal."
            if not public_text_allowed(text) or not audience_text_allowed(text, audience_id=request.session_id):
                return InboundResult(decision=decision.model_copy(update={
                    "action": RoutingAction.SILENCE,
                    "reason_codes": [*decision.reason_codes, "CONFIDENTIAL_OUTPUT_SUPPRESSED"],
                }))
        self.cognition.record_turn_decision(
            request, "TAKE_TURN", [reason, "LOCAL_OWNER_DISCLOSURE"], decision.score)
        self.store.add_inbound_reason(
            platform=message.platform, account_scope=message.account_scope,
            conversation_id=message.conversation_id, message_id=message.message_id, reason=reason)
        metadata = {
            "local_control": True, "cognitive_turn_id": str(request.turn_id),
            "generation_stage": "memory_disclosure", "provider": "local_control",
            "generation_error_code": None, "cognitive_reason_codes": [reason],
            "transport_revision": message.transport_revision,
            "delivery_message_id": message.message_id,
        }
        if grant is not None:
            metadata["memory_disclosure"] = grant
        outbound = self._queue_outbound(
            message, decision, text, metadata=metadata,
            reason_codes=[reason, "LOCAL_OWNER_DISCLOSURE"])
        return InboundResult(decision=decision, outbound=[outbound])

    def _temporal_recall_result(self, message, decision, request, intent) -> InboundResult:
        """Answer a verified owner's explicit date query from original evidence."""
        from amora.events import PrivacyScope
        from amora.cognition.temporal import conversation_zone
        from amora.memory.recall_delivery import make_recall_evidence

        evidence = None
        shared = message.channel_type != ChannelType.DM
        records = []
        complete = True
        if shared and not self.attention.floor.validate_reply(message, decision):
            return InboundResult(decision=decision.model_copy(update={
                "action": RoutingAction.SILENCE,
                "reason_codes": [*decision.reason_codes, "REPLY_LEASE_INVALIDATED"],
            }))
        if not is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id):
            reason = "TEMPORAL_RECALL_AUTHORITY_BLOCKED"
            text = "Não posso consultar esse histórico nesta conversa."
        elif shared:
            reason = "TEMPORAL_RECALL_PRIVATE_DM_REQUIRED"
            text = "Para procurar conversas antigas por data, me pergunta no nosso privado."
        elif message.privacy_scope not in {PrivacyScope.PERSONAL, PrivacyScope.PRIVATE}:
            reason = "TEMPORAL_RECALL_PRIVACY_BLOCKED"
            text = "Não posso consultar conversas antigas com essa classificação."
        else:
            start, end = intent.utc_bounds()
            records, complete = self.cognition.store.owner_day_conversations(
                OWNER_ENTITY_ID, start, end, terms=intent.topic, limit=4, include_delivery_evidence=True,
            )
            if not records:
                reason = "TEMPORAL_RECALL_NO_MATCH" if complete else "TEMPORAL_RECALL_INCOMPLETE"
                text = (f"Não encontrei uma conversa comprovada em {intent.day_label}"
                        + (" sobre esse assunto." if intent.topic else ".")
                        + ("" if complete else " A busca foi limitada; pode haver mais mensagens."))
            else:
                reason = "TEMPORAL_RECALL_FOUND"
                zone = conversation_zone()
                parts = [f"Estas são conversas registradas em {intent.day_label} (horário local):"]
                for row in records:
                    at = row["at"].astimezone(zone).strftime("%H:%M")
                    user = " ".join(row["user_text"].split())
                    answer = " ".join((row["reply_text"] or "").split())
                    parts.append(f"• {at} — Você: “{user[:210]}{'…' if len(user) > 210 else ''}”")
                    if answer:
                        parts.append(f"  Eu respondi: “{answer[:240]}{'…' if len(answer) > 240 else ''}”")
                    elif intent.assistant_only:
                        parts.append("  Não encontrei uma resposta confirmada como enviada.")
                if not complete:
                    parts.append("Essa é uma amostra; há mais mensagens para pesquisar.")
                text = "\n".join(parts)
                # Avoid Discord's message length limit without changing evidence.
                if len(text) > 1900:
                    text = text[:1899] + "…"
                evidence = make_recall_evidence(
                    self.cognition.compiler.memory.store, self.cognition.store, [], records,
                    text=text, session_id=request.session_id)
                if evidence is None:
                    records = []
                    complete = False
                    reason = "TEMPORAL_RECALL_INCOMPLETE"
                    text = "Não consegui confirmar essas conversas com segurança agora."

        if shared and (not public_text_allowed(text)
                       or not audience_text_allowed(text, audience_id=request.session_id)):
            return InboundResult(decision=decision.model_copy(update={
                "action": RoutingAction.SILENCE,
                "reason_codes": [*decision.reason_codes, "CONFIDENTIAL_OUTPUT_SUPPRESSED"],
            }))
        self.cognition.record_turn_decision(
            request, "TAKE_TURN", [reason, "LOCAL_TEMPORAL_HISTORY_RECALL"], decision.score)
        self.store.add_inbound_reason(
            platform=message.platform, account_scope=message.account_scope,
            conversation_id=message.conversation_id, message_id=message.message_id, reason=reason)
        outbound = self._queue_outbound(
            message, decision, text,
            metadata={
                "local_control": True, "cognitive_turn_id": str(request.turn_id),
                "generation_stage": "temporal_recall", "provider": "local_control",
                "generation_error_code": None, "cognitive_reason_codes": [reason],
                "memory_recall_count": len(records) if not shared else 0,
                "memory_recall_source": "verified_conversation_history" if not shared else "restricted",
                **({"explicit_recall_evidence": evidence} if evidence else {}),
                "memory_recall_search_complete": complete if not shared else False,
                "transport_revision": message.transport_revision,
                "delivery_message_id": message.message_id,
            },
            reason_codes=[reason, "LOCAL_TEMPORAL_HISTORY_RECALL"],
        )
        return InboundResult(decision=decision, outbound=[outbound])

    def _explicit_recall_result(self, message, decision, request, intent) -> InboundResult:
        from amora.events import PrivacyScope
        from amora.memory.recall_intent import topic_terms
        from amora.memory.recall_delivery import make_recall_evidence, FOUND

        evidence = None
        rendered_history = []
        shared = message.channel_type != ChannelType.DM
        records = []
        episodes = {}
        project_count = 0
        project_sources = []
        episode_complete = True
        complete = True
        if shared and not self.attention.floor.validate_reply(message, decision):
            return InboundResult(decision=decision.model_copy(update={
                "action": RoutingAction.SILENCE,
                "reason_codes": [*decision.reason_codes, "REPLY_LEASE_INVALIDATED"],
            }))
        if message.privacy_scope not in {PrivacyScope.PERSONAL, PrivacyScope.PRIVATE,
                                         PrivacyScope.PUBLIC, PrivacyScope.SOCIAL}:
            reason = "MEMORY_RECALL_PRIVACY_BLOCKED"
            text = "Não posso consultar lembranças nesse contexto."
        elif intent.project_catalog:
            if shared:
                # A collection of private historical names is never disclosed
                # to a group based on a broad recall request.
                reason = "MEMORY_RECALL_SHARED_SCOPE_RESTRICTED"
                text = "Pra listar os nossos projetos antigos, me chama no privado."
                complete = False
            else:
                from amora.memory.project_catalog import owner_project_evidence, render_project_names
                names, project_sources, episode_complete = owner_project_evidence(
                    self.cognition.compiler.memory.store, self.cognition.store,
                    OWNER_ENTITY_ID, exclude_turn=request.turn_id,
                )
                # Filtered history exhaustion does not establish an exhaustive
                # catalog across every possible historical memory source.
                complete = False
                project_count = len(names)
                reason = ("MEMORY_RECALL_PROJECT_NAMES_FOUND" if names
                          else "MEMORY_RECALL_PROJECT_NAMES_INCOMPLETE")
                text = render_project_names(names)
        elif not intent.generic and not topic_terms(intent.topic):
            reason = "MEMORY_RECALL_NEEDS_TOPIC"
            text = "Qual informação você quer que eu procure na memória?"
        else:
            # Shared sessions never query personal records, even for their owner.
            # A missing public match does not reveal whether a private one exists.
            records, complete = self.cognition.compiler.memory.store.recall_owner_records(
                OWNER_ENTITY_ID, intent.topic, generic=intent.generic, public_only=shared)
            if shared:
                # No disclosure of private record existence, IDs or content.
                records = [r for r in records if r.privacy_scope == PrivacyScope.PUBLIC]
            if records:
                excerpts = [(record, record.content.strip()[:500] +
                             ("…" if len(record.content.strip()) > 500 else "")) for record in records]
                if shared and any(
                        not public_text_allowed(excerpt)
                        or not audience_text_allowed(excerpt, audience_id=request.session_id)
                        for _, excerpt in excerpts):
                    return InboundResult(decision=decision.model_copy(update={
                        "action": RoutingAction.SILENCE,
                        "reason_codes": [*decision.reason_codes, "CONFIDENTIAL_OUTPUT_SUPPRESSED"],
                    }))
                text = render_memory_reply(excerpts, generic=intent.generic)
                if not shared and not any(r.metadata.get("versioned_fact_key") for r in records):
                    # A memory summary alone can lose context. Reattach the
                    # verified owner DM utterance and the *sent* Amora answer.
                    # Unsent drafts, edited sources and third parties never
                    # qualify. Historical evidence is fetched locally only.
                    turn_ids = [item.metadata.get("turn_id") for item in records
                                if item.metadata.get("turn_id")]
                    episodes = self.cognition.store.owner_turn_conversations(
                        OWNER_ENTITY_ID, turn_ids, include_delivery_evidence=True) if turn_ids else {}
                    if episodes:
                        from amora.cognition.temporal import conversation_zone
                        zone = conversation_zone()
                        lines = []
                        rendered_history = list(episodes.values())[:3]
                        for row in rendered_history:
                            at = row["at"].astimezone(zone).strftime("%d/%m/%Y %H:%M")
                            original = " ".join(row["user_text"].split())
                            reply = " ".join((row["reply_text"] or "").split())
                            lines.append(
                                f"Na conversa de {at}, você disse: "
                                f"“{original[:200]}{'…' if len(original)>200 else ''}”"
                            )
                            if reply:
                                lines.append(
                                    f"Eu respondi: “{reply[:250]}{'…' if len(reply)>250 else ''}”"
                                )
                        text += "\n\nNo histórico original:\n" + "\n".join(lines)
                        if len(text) > 1900:
                            text = text[:1899] + "…"
                reason = "MEMORY_RECALL_PUBLIC_FOUND" if shared else "MEMORY_RECALL_PERSISTENT_FOUND"
            elif not shared and not intent.generic:
                from amora.memory.owner_evidence import recall_episodes,render_episodes
                episodes,episode_complete=recall_episodes(self.cognition.store,OWNER_ENTITY_ID,
                    intent.topic,exclude_turn=request.turn_id,include_delivery_evidence=True)
                complete=complete and episode_complete
                if episodes:
                    reason="MEMORY_RECALL_EPISODIC_FOUND"
                    text=render_episodes(episodes)
                    rendered_history = list(episodes.values())
                elif not complete:
                    reason="MEMORY_RECALL_SEARCH_INCOMPLETE"
                    text="Não consegui achar essa lembrança ainda. Lembra de algum nome ou detalhe que me ajude a procurar?"
                else:
                    reason="MEMORY_RECALL_NO_MATCH"
                    text="Não achei essa lembrança por aqui. Não quer dizer que você não tenha me contado. Lembra de algum detalhe?"
            elif shared:
                reason = "MEMORY_RECALL_SHARED_SCOPE_RESTRICTED"
                text = ("Aqui só consigo consultar lembranças públicas sem uma autorização específica. "
                        "Se quiser, me pede para compartilhar aqui o que lembro de um assunto seu, "
                        "ou me chama no privado.")
            elif not complete:
                reason = "MEMORY_RECALL_SEARCH_INCOMPLETE"
                text = "Não consegui achar essa lembrança ainda. Lembra de algum nome ou detalhe que me ajude a procurar?"
            else:
                reason = "MEMORY_RECALL_NO_MATCH"
                text = "Não achei essa lembrança por aqui. Não quer dizer que você não tenha me contado. Lembra de algum detalhe?"
        if reason in FOUND:
            evidence = make_recall_evidence(
                self.cognition.compiler.memory.store, self.cognition.store, records, rendered_history,
                text=text, session_id=request.session_id, public_only=shared)
            if evidence is None:
                records, episodes = [], {}
                rendered_history = []
                complete = False
                reason = "MEMORY_RECALL_SHARED_SCOPE_RESTRICTED" if shared else "MEMORY_RECALL_SEARCH_INCOMPLETE"
                text = ("Aqui só consigo consultar lembranças públicas sem uma autorização específica. "
                        "Se quiser, me pede para compartilhar aqui o que lembro de um assunto seu, "
                        "ou me chama no privado." if shared else
                        "Não consegui confirmar essa lembrança com segurança agora.")
        if shared and (not public_text_allowed(text) or not audience_text_allowed(text, audience_id=request.session_id)):
            return InboundResult(decision=decision.model_copy(update={
                "action": RoutingAction.SILENCE,
                "reason_codes": [*decision.reason_codes, "CONFIDENTIAL_OUTPUT_SUPPRESSED"],
            }))
        self.cognition.record_turn_decision(
            request, "TAKE_TURN", [reason, "LOCAL_PERSISTENT_MEMORY_RECALL"], decision.score)
        self.store.add_inbound_reason(
            platform=message.platform, account_scope=message.account_scope,
            conversation_id=message.conversation_id, message_id=message.message_id, reason=reason)
        outbound = self._queue_outbound(
            message, decision, text,
            metadata={
                "local_control": True, "cognitive_turn_id": str(request.turn_id),
                "generation_stage": "persistent_recall", "provider": "local_control",
                "generation_error_code": None, "cognitive_reason_codes": [reason],
                "memory_recall_count": len(records), "memory_recall_source": (
                    "verified_project_labels" if intent.project_catalog and not shared else "persistent_store"),
                **({"memory_recall_project_count": project_count} if intent.project_catalog and not shared else {}),
                **({"project_recall_sources": project_sources} if project_count else {}),
                "memory_recall_episode_count": len(rendered_history) if not shared else 0,
                **({"explicit_recall_evidence": evidence} if evidence else {}),
                "memory_recall_episode_search_complete": episode_complete,
                "memory_recall_search_complete": complete,
                # The group receives no private record IDs or status.
                "memory_recall_ids": [str(r.id) for r in records],
                "transport_revision": message.transport_revision,
                "delivery_message_id": message.message_id,
            },
            reason_codes=[reason, "LOCAL_PERSISTENT_MEMORY_RECALL"],
        )
        return InboundResult(decision=decision, outbound=[outbound])

    def _explicit_memory_result(self, message, decision, request, intent) -> InboundResult:
        from amora.events import PrivacyScope
        from amora.memory import MemoryCandidate, MemoryKind, MemoryProvenance, ProvenanceKind
        from amora.memory.versioned_fact import version_metadata, VersionedFactConflict

        reason = intent.reason
        memory_id = None
        remote_reuse = False
        if message.channel_type != ChannelType.DM:
            reason = "EXPLICIT_MEMORY_PRIVATE_DM_REQUIRED"
            text = "Me peça para guardar isso em uma conversa privada."
            if not self.attention.floor.validate_reply(message, decision):
                return InboundResult(decision=decision.model_copy(
                    update={"action": RoutingAction.SILENCE,
                            "reason_codes": [*decision.reason_codes, "REPLY_LEASE_INVALIDATED"]}))
        elif not is_verified_owner(self.attention.profiles, message, decision.speaker_entity_id):
            reason = "EXPLICIT_MEMORY_AUTHORITY_REJECTED"
            text = "Não posso registrar uma memória por solicitação direta nessa conversa."
        elif message.privacy_scope not in {PrivacyScope.PERSONAL, PrivacyScope.PRIVATE}:
            reason = "EXPLICIT_MEMORY_PRIVACY_BLOCKED"
            text = "Não posso salvar isso com essa classificação de privacidade."
        elif intent.content is None:
            text = {
                "EXPLICIT_MEMORY_CONTENT_TOO_LONG": "É muita informação para uma lembrança só. Me diga em partes o que devo guardar.",
                "EXPLICIT_MEMORY_CREDENTIAL_BLOCKED": "Não vou guardar senhas ou chaves de acesso na minha memória.",
            }.get(reason, "O que exatamente você quer que eu guarde na memória?")
        else:
            lease = _GENERATION_LEASE.get()
            if lease is None:
                raise InboundGenerationLost("INBOUND_GENERATION_LEASE_LOST")
            remote_reuse = (
                message.privacy_scope == PrivacyScope.PERSONAL
                and message.remote_processing_allowed
                and os.getenv("AMORA_REFLECTION_REMOTE_REUSE", "0") == "1"
            )
            # Keep the source wording and attribution. The request does not
            # grant authority to write a world fact, change identity or run tools.
            candidate = MemoryCandidate(
                kind=MemoryKind.EPISODIC,
                content=f"Relato de {OWNER_ENTITY_ID}: {intent.content}",
                provenance=MemoryProvenance(
                    kind=ProvenanceKind.USER_ASSERTION, source=PROVENANCE_SOURCE,
                    actor_id=OWNER_ENTITY_ID, session_id=request.session_id,
                ),
                privacy_scope=message.privacy_scope, owner_entity_id=OWNER_ENTITY_ID,
                remote_processing_allowed=remote_reuse,
                entity_refs={OWNER_ENTITY_ID: 1.0}, tags={"explicit_owner_memory"},
                importance=1.0,
                metadata={"turn_id": str(request.turn_id), "explicit_owner_request": True,
                          **version_metadata(intent.content, message.timestamp, self.clock.now())},
            )
            try:
                stored = self.cognition.compiler.memory.remember(
                    candidate, record_id=uuid5(NAMESPACE_URL, f"amora:explicit-memory:{request.turn_id}"),
                    explicit_owner_request=True, generation_lease=lease,
                )
            except VersionedFactConflict:
                stored = None
                reason = "EXPLICIT_MEMORY_VERSION_CONFLICT"
                text = "Não substituí a informação: essa versão é anterior ou ambígua. Envie a correção novamente."
            except RuntimeError as exc:
                if str(exc) == "INBOUND_GENERATION_LEASE_LOST":
                    raise InboundGenerationLost("INBOUND_GENERATION_LEASE_LOST") from None
                # No success receipt on a database failure; the inbound retry
                # can safely recover the deterministic record id.
                raise
            if stored is None:
                pass  # explicit conflict receipt above
            elif stored.memory is not None:
                memory_id = str(stored.memory.id)
                remote_reuse = stored.memory.remote_processing_allowed
                reason = "EXPLICIT_MEMORY_STORED"
                text = ("Pronto, salvei essa informação na minha memória."
                        if remote_reuse else
                        "Salvei essa informação na minha memória local. Ela ainda não está liberada para eu usar nas conversas com modelos externos.")
            else:
                reason = "EXPLICIT_MEMORY_NOT_STORED"
                text = "Não consegui salvar essa informação na memória. Pode tentar novamente?"

        self.cognition.record_turn_decision(
            request, "TAKE_TURN", [reason, "LOCAL_DETERMINISTIC_CONTROL_REPLY"], decision.score,
        )
        self.store.add_inbound_reason(
            platform=message.platform, account_scope=message.account_scope,
            conversation_id=message.conversation_id, message_id=message.message_id, reason=reason,
        )
        outbound = self._queue_outbound(
            message, decision, text,
            metadata={
                "local_control": True, "cognitive_turn_id": str(request.turn_id),
                "generation_stage": "explicit_memory", "generation_error_code": None,
                "provider": "local_control", "cognitive_reason_codes": [reason],
                "explicit_memory_id": memory_id, "explicit_memory_remote_reuse": remote_reuse,
                "transport_revision": message.transport_revision,
                "delivery_message_id": message.message_id,
            },
            reason_codes=[reason, "LOCAL_DETERMINISTIC_CONTROL_REPLY"],
        )
        return InboundResult(decision=decision, outbound=[outbound])

    def _build_outbound(
        self,
        message: InboundMessage,
        decision: AttentionDecision,
        text: str,
        *,
        metadata: dict[str, object],
    ) -> OutboundMessage:
        native_source_id = message.native_source_message_id
        outbound = OutboundMessage(
            id=self._outbound_id(message),
            platform=message.platform,
            account_scope=message.account_scope,
            conversation_id=message.conversation_id,
            target_entity_id=decision.speaker_entity_id,
            text=text,
            reply_to_message_id=native_source_id,
            source_message_id=native_source_id,
            created_at=self.clock.now(),
            metadata={
                **metadata,
                "idempotency_key_hash": self._hash(self._inbound_key(message)),
            },
        )
        return outbound

    @trace_stage("outbound_prepare")
    def _queue_outbound(self, message, decision, text, *, metadata, reason_codes):
        outbound = self._build_outbound(message, decision, text, metadata=metadata)
        lease = _GENERATION_LEASE.get()
        if lease is not None and not self.generations.stage(*lease, outbound, decision, reason_codes):
            raise InboundGenerationLost("INBOUND_GENERATION_LEASE_LOST")
        return self._persist_prepared_outbound(message, decision, outbound, reason_codes)

    async def _queue_generated_outbound(self, message, decision, text, *, metadata, reason_codes):
        lease = _GENERATION_LEASE.get()
        if not self._use_storage_lane(message) or lease is None:
            return self._queue_outbound(message, decision, text, metadata=metadata, reason_codes=reason_codes)
        outbound = self._build_outbound(message, decision, text, metadata=metadata)
        with span("outbound_prepare"):
            return await self.storage_lane.call(
                "persist_reply", message, decision, outbound, reason_codes, lease,
                self._hash(message.native_source_message_id),
            )

    def _persist_prepared_outbound(self, message, decision, outbound, reason_codes):
        return self.store.persist_prepared_reply(
            message, decision, outbound, reason_codes, lease=_GENERATION_LEASE.get(),
            native_hash=self._hash(message.native_source_message_id),
        )

    def invalidate_transport_batch(self, batch: TransportInvalidationBatch) -> dict[str, object]:
        # Reuse the canonical revision fences and idempotent cancellation/archive
        # operations. A partial failure is not acknowledged; replay safely reapplies
        # every item, including operations after a fence that already committed.
        common = batch.model_dump(exclude={"items"})
        results = [self.invalidate_transport(TransportInvalidation(
            **common, **item.model_dump(),
        )) for item in batch.items]
        return {"status": "ok", "results": results}

    def invalidate_transport(self, invalidation: TransportInvalidation) -> dict[str, object]:
        generation, floor_invalidated = self.attention.floor.invalidate_source(
            invalidation.platform,
            invalidation.account_scope,
            invalidation.conversation_id,
            invalidation.native_message_id,
        )
        # The worker supplies the new revision on edits; a deletion is final.
        # Unknown revisions fail closed instead of allowing an old input to reappear.
        through = (
            1_000_000
            if "DELETED" in invalidation.reason.upper() or invalidation.transport_revision is None
            else invalidation.transport_revision - 1
        )
        session_id = f"MSG_{invalidation.platform.value.upper()}_{self._hash(invalidation.account_scope + '|' + invalidation.conversation_id)}"
        cancelled_reflections = self.reflections.invalidate_source(
            session_id, self._hash(invalidation.native_message_id), through_revision=through,
        )
        self.generations.invalidate_prepared(session_id, self._hash(invalidation.native_message_id), through)
        previews=getattr(self,"visual_previews",None)
        if previews is not None:
            previews.discard_source(session_id,self._hash(invalidation.native_message_id),through)
        cancelled = self.store.cancel_outbound_by_source(
            platform=invalidation.platform, account_scope=invalidation.account_scope,
            conversation_id=invalidation.conversation_id, source_message_id=invalidation.native_message_id,
            reason=invalidation.reason, through_revision=through,
        )
        return {
            "status": "ok",
            "cancelled_reflections": cancelled_reflections,
            "floor_generation": generation,
            "floor_invalidated": floor_invalidated,
            "cancelled_outbound": cancelled,
            "transport_revision": invalidation.transport_revision,
        }

    def state(self) -> dict[str, object]:
        return {
            "messaging_audit_count": self.store.count_audit(),
            "messaging_outbound_pending_count": self.store.pending_outbound_count(),
            "messaging_inflight_count": len(self._inflight),
            "durable_reply_active": bool(self.durable_replies and self.durable_replies.active),
            "memory_reflection_jobs": self.reflections.counts(),
            "messaging_cognition_timeout_seconds": self.cognition_timeout_seconds,
            "messaging_provider_total_budget_seconds": self.provider_total_budget_seconds,
            "messaging_provider_attempt_budget_seconds": self.provider_attempt_budget_seconds,
        }

    @staticmethod
    def _log_result(
        result: InboundResult,
        *,
        provider: str | None = None,
        fallback_used: bool | None = None,
        cognitive_reason_codes: list[str] | None = None,
        remote_processing_allowed: bool | None = None,
    ) -> None:
        metadata = result.outbound[0].metadata if result.outbound else {}
        _LOG.info(
            "messaging_inbound_result action=%s outbound=%d duplicate=%s provider=%s fallback_used=%s remote_processing_allowed=%s attention_reasons=%s cognitive_reasons=%s",
            result.decision.action.value,
            len(result.outbound),
            result.duplicate,
            provider or "none",
            fallback_used,
            remote_processing_allowed,
            ",".join(result.decision.reason_codes) or "none",
            ",".join(cognitive_reason_codes or []) or "none",
            extra={
                "turn_id": metadata.get("cognitive_turn_id"),
                "model": metadata.get("model"),
                "generation_stage": metadata.get("generation_stage"),
                "generation_error_code": metadata.get("generation_error_code"),
                "generation_latency_ms": metadata.get("generation_latency_ms"),
            },
        )

    @classmethod
    def _turn_id(cls, message: InboundMessage) -> UUID:
        return uuid5(NAMESPACE_URL, f"amora:messaging-turn:{cls._inbound_key(message)}")

    @classmethod
    def _outbound_id(cls, message: InboundMessage) -> UUID:
        return uuid5(NAMESPACE_URL, f"amora:messaging-outbound:{cls._inbound_key(message)}")

    @staticmethod
    def _inbound_key(message: InboundMessage) -> str:
        return "|".join(
            (
                message.platform.value,
                message.account_scope,
                message.conversation_id,
                message.message_id,
            )
        )

    async def _quoted_sticker_observation(self, message, decision):
        return None

    async def _incoming_visual_observation(self, message, decision):
        # The base service does not opt into visual inference. Modality layer
        # implements the explicit owner-DM boundary.
        return None

    @staticmethod
    def _cognitive_text(message: InboundMessage) -> str:
        if message.text.strip():
            return message.text.strip()
        labels = []
        for attachment in message.attachments[:4]:
            label = attachment.media_type or "arquivo"
            if attachment.filename:
                label += f" ({attachment.filename})"
            labels.append(label)
        joined = ", ".join(labels) if labels else "anexo"
        return f"[Mensagem contém anexo não analisado: {joined}]"

    @staticmethod
    def _hash(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]

    @classmethod
    def _conversation_ref(cls, message: InboundMessage) -> str:
        return f"{message.platform.value}:{cls._hash(message.conversation_id)}"

    @classmethod
    def _session_ref(cls, message: InboundMessage) -> str:
        return messaging_session_ref(message.platform.value, message.account_scope, message.conversation_id)
