from __future__ import annotations

import asyncio
from typing import Literal
from time import perf_counter

from amora.latency_trace import bind_latency_trace, elapsed_ms, log_trace, set_ms, install_remote_storage_probe
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from .explicit_memory import OWNER_ENTITY_ID
from .generation_lifecycle import InboundGenerationBusy
from .models import (
    ExternalActorRef,
    ChannelType,
    InboundMessage,
    MessagingPlatform,
    PresenceCommand,
    PresenceState,
    TransportInvalidation,
    TransportInvalidationBatch,
)
from .presence_control import PresenceControlAction, PresenceControlIntent
from .visual_routes import register_visual_enrichment_routes


from .delivery_segments import DeliverySegmentRequest
from . import discord_voice, discord_voice_ingress


class VoiceAttachmentClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_scope: str = Field(min_length=1, max_length=96)
    lease: str = Field(min_length=20, max_length=64)


class OutboundAckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sent: bool
    external_message_id: str | None = Field(default=None, max_length=512)
    error_code: str | None = Field(default=None, max_length=120)
    segment: DeliverySegmentRequest | None = None


class OutboundCancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=120)


class PresenceReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: PresenceState
    generation: int | None = Field(default=None, ge=0)
    error_code: str | None = Field(default=None, max_length=120)
    check_complete: bool = False


class PresenceCommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command: PresenceCommand
    account_scope: str = Field(default="primary", min_length=1, max_length=96)


class WorkerPresenceControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    platform: MessagingPlatform
    account_scope: str = Field(default="primary", min_length=1, max_length=96)
    action: PresenceControlAction
    sender_identifiers: list[ExternalActorRef] = Field(min_length=1, max_length=6)
    verify_discord_owner: bool = False


class PresenceAuthorityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    confirm: bool = False


def register_messaging_routes(app, core, require_auth) -> None:
    """Register a narrow worker boundary plus operator audit/presence controls."""

    register_visual_enrichment_routes(app, core, require_auth)
    from .voice_probe_routes import register_voice_probe_route
    register_voice_probe_route(app, core, require_auth)
    from .live_call_routes import register_live_call_route
    register_live_call_route(app, core, require_auth)
    from .realtime_routes import register_realtime_routes
    register_realtime_routes(app,core,require_auth)
    install_remote_storage_probe()

    voice_ingress = discord_voice_ingress.DiscordVoiceIngress(core)

    @app.post("/v1/messaging/worker/inbound", dependencies=[Depends(require_auth)])
    async def messaging_inbound(message: InboundMessage, request: Request):
        try:
            if message.incoming_voice_note is not None:
                return await voice_ingress.receive(message, getattr(request.state, "security_role", None))
            return await core.messaging.receive(message)
        except InboundGenerationBusy:
            raise HTTPException(status_code=503, detail="INBOUND_GENERATION_BUSY") from None

    @app.get("/v1/messaging/worker/reply-jobs/status", dependencies=[Depends(require_auth)])
    async def durable_reply_status():
        runtime = core.messaging.durable_replies
        if runtime is None:
            return {"mode": "off", "active": False}
        return await runtime.status()

    @app.get("/v1/messaging/worker/progress/{turn_id}", dependencies=[Depends(require_auth)])
    async def messaging_progress(turn_id: UUID):
        # No database, private text, model output or native identifiers.
        return {"active": core.messaging.progress_active(turn_id)}

    @app.post("/v1/messaging/worker/invalidate-batch", dependencies=[Depends(require_auth)])
    def messaging_transport_invalidate_batch(payload: TransportInvalidationBatch):
        return core.messaging.invalidate_transport_batch(payload)

    @app.post("/v1/messaging/worker/invalidate", dependencies=[Depends(require_auth)])
    def messaging_transport_invalidate(payload: TransportInvalidation):
        return core.messaging.invalidate_transport(payload)

    @app.get("/v1/messaging/worker/outbound", dependencies=[Depends(require_auth)])
    def messaging_outbound_claim(
        platform: MessagingPlatform,
        account_scope: str = Query(default="primary", min_length=1, max_length=96),
        limit: int = Query(default=1, ge=1, le=32),
        lease_seconds: int = Query(default=120, ge=5, le=120),
        segmented_delivery: bool = Query(default=False),
        realtime_delivery: bool = Query(default=False),
    ):
        with bind_latency_trace() as trace:
            started = perf_counter()
            items = core.messaging_store.claim_outbound(
                platform=platform, account_scope=account_scope,
                limit=limit, lease_seconds=lease_seconds, segmented_delivery=segmented_delivery,
                **({"realtime_delivery":True} if realtime_delivery and core.messaging.realtime_bridge is not None else {}),
            )
            result = {"messages": [item.model_dump(mode="json") for item in items]}
            set_ms("outbound_claim_total_ms", elapsed_ms(started))
            if items or trace["outbound_claim_total_ms"] >= 1000:
                log_trace("outbound_claim", trace, outbound_id=items[0].id if items else None)
            return result

    voice_active: asyncio.Task[bytes] | None = None
    voice_attempts: dict[UUID, float] = {}

    def current_voice_item(message_id: UUID, payload: VoiceAttachmentClaim):
        store = core.messaging_store
        item = store.discord_voice_claim(message_id, payload.account_scope, payload.lease)
        if item is None or item.metadata.get("remote_processing_allowed") is not True:
            return None
        audit_id = item.metadata.get("delivery_message_id")
        if not isinstance(audit_id, str):
            return None
        source = store.get_audit(platform=item.platform, account_scope=item.account_scope,
                                 conversation_id=item.conversation_id, message_id=audit_id)
        if (source is None or source.channel_type != ChannelType.DM or source.speaker_entity_id != "PERSON_BK"
                or source.metadata.get("transport_revision") != item.metadata.get("transport_revision")
                or source.metadata.get("native_message_id_hash") != core.messaging._hash(item.source_message_id)
                or not source.sender_external_id
                or not core.profiles.has_verified_discord_binding(
                    entity_id="PERSON_BK", identifier_type="discord_user_id",
                    external_actor_id=source.sender_external_id, account_scope=item.account_scope)):
            return None
        if item.metadata.get(discord_voice_ingress.VOICE_INGEST) == discord_voice_ingress.NOTE_OK:
            if (not discord_voice_ingress.enabled()
                    or source.metadata.get(discord_voice_ingress.VOICE_INGEST) != discord_voice_ingress.NOTE_OK):
                return None
            return item
        if item.metadata.get(discord_voice.VOICE_TAG) is True:
            return item if (discord_voice_ingress.enabled()
                            and source.metadata.get(discord_voice.VOICE_TAG) is True
                            and source.metadata.get("attachment_count") == 0) else None
        if not discord_voice.enabled():
            return None
        topic = discord_voice.request_topic(source.text)
        if topic is None or (topic == "" and item.text != discord_voice.VOICE_SAMPLE_TEXT):
            return None
        return item

    @app.post("/v1/messaging/worker/outbound/{message_id}/discord-voice", dependencies=[Depends(require_auth)])
    async def messaging_discord_voice(message_id: UUID, payload: VoiceAttachmentClaim, request: Request):
        nonlocal voice_active
        if getattr(request.state, "security_role", None) != "messaging":
            raise HTTPException(status_code=403, detail="DISCORD_VOICE_WORKER_REQUIRED")
        if not (discord_voice.enabled() or discord_voice_ingress.enabled()):
            raise HTTPException(status_code=503, detail="DISCORD_VOICE_DISABLED")
        store = core.messaging_store
        item = await asyncio.to_thread(current_voice_item, message_id, payload)
        if item is None:
            raise HTTPException(status_code=410, detail="DISCORD_VOICE_CLAIM_STALE")
        now = store.clock.monotonic()
        for attempt, expiry in list(voice_attempts.items()):
            if expiry <= now:
                voice_attempts.pop(attempt)
        if message_id in voice_attempts:
            raise HTTPException(status_code=409, detail="DISCORD_VOICE_ALREADY_ATTEMPTED")
        if len(voice_attempts) >= 64 or (voice_active is not None and not voice_active.done()):
            raise HTTPException(status_code=503, detail="DISCORD_VOICE_BUSY")
        voice_attempts[message_id] = now + 120
        voice_active = asyncio.create_task(asyncio.to_thread(discord_voice.render_attachment, item, core.secrets))
        # Retrieve exceptions even if the HTTP client disconnects and rendering finishes later.
        voice_active.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        try:
            wav = await asyncio.wait_for(asyncio.shield(voice_active), timeout=18)
        except Exception:
            # Never expose the provider body, input text or model/clone credentials.
            raise HTTPException(status_code=503, detail="DISCORD_VOICE_UNAVAILABLE") from None
        if not await asyncio.to_thread(current_voice_item, message_id, payload):
            raise HTTPException(status_code=410, detail="DISCORD_VOICE_CLAIM_STALE")
        return Response(wav, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.post("/v1/messaging/worker/outbound/{message_id}/ack", dependencies=[Depends(require_auth)])
    def messaging_outbound_ack(message_id: UUID, payload: OutboundAckRequest):
        # A disabled bridge or rolling back the worker must not allow an
        # ordinary ACK to bypass the Realtime receipt protocol.
        item=core.messaging_store.get_outbound(message_id)
        if item is not None and item.metadata.get("realtime_v1"):
            raise HTTPException(status_code=409,detail="REALTIME_RECEIPTS_REQUIRED")
        with bind_latency_trace() as trace:
            started = perf_counter()
            from .detail_delivery import SECTION
            if item is not None and SECTION in item.metadata:
                accepted = payload.segment is None and core.messaging_store.ack_detail_section(
                    message_id, sent=payload.sent, external_message_id=payload.external_message_id,
                    error_code=payload.error_code)
            elif payload.segment is not None:
                accepted = core.messaging_store.ack_delivery_segment(message_id,payload.segment,
                    sent=payload.sent,external_message_id=payload.external_message_id,error_code=payload.error_code)
            else:
                accepted = core.messaging_store.ack_outbound(
                    message_id, sent=payload.sent,
                    external_message_id=payload.external_message_id,
                    error_code=payload.error_code,
                )
            set_ms("outbound_ack_total_ms", elapsed_ms(started))
            log_trace("outbound_ack", trace, outbound_id=message_id,
                      outcome="ok" if accepted else "not_claimable")
            if not accepted:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="outbound message not claimable")
            return {"status": "ok"}

    @app.post("/v1/messaging/worker/outbound/{message_id}/authorize-send", dependencies=[Depends(require_auth)])
    def messaging_outbound_authorize_send(message_id: UUID):
        return {"allowed": core.messaging_store.outbound_memory_send_allowed(message_id)}

    @app.post("/v1/messaging/worker/outbound/{message_id}/cancel", dependencies=[Depends(require_auth)])
    def messaging_outbound_cancel(message_id: UUID, payload: OutboundCancelRequest):
        if not core.messaging_store.cancel_outbound(message_id, reason=payload.reason):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="outbound message not cancellable")
        return {"status": "ok"}

    @app.get("/v1/messaging/worker/presence/{platform}", dependencies=[Depends(require_auth)])
    def messaging_presence_worker_get(
        platform: MessagingPlatform,
        account_scope: str = Query(default="primary", min_length=1, max_length=96),
    ):
        return core.platform_presence.snapshot(platform, account_scope).model_dump(mode="json")

    @app.post("/v1/messaging/worker/presence/{platform}/report", dependencies=[Depends(require_auth)])
    def messaging_presence_worker_report(
        platform: MessagingPlatform,
        payload: PresenceReportRequest,
        account_scope: str = Query(default="primary", min_length=1, max_length=96),
    ):
        try:
            snapshot = core.platform_presence.report(
                platform,
                payload.state,
                account_scope=account_scope,
                generation=payload.generation,
                error_code=payload.error_code,
                check_complete=payload.check_complete,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        return snapshot.model_dump(mode="json")

    @app.post("/v1/messaging/worker/presence-control", dependencies=[Depends(require_auth)])
    def messaging_worker_presence_control(payload: WorkerPresenceControlRequest):
        if payload.verify_discord_owner:
            # A narrow, read-only request used by the off-by-default Discord
            # call pilot. A general presence authority is not the owner.
            ref = payload.sender_identifiers[0]
            actor = None
            if (payload.platform == MessagingPlatform.DISCORD and len(payload.sender_identifiers) == 1
                    and ref.identifier_type == "discord_user_id"):
                actor = core.profiles.resolve_actor(
                    platform="discord", identifier_type=ref.identifier_type,
                    external_actor_id=ref.external_actor_id, account_scope=payload.account_scope,
                )
            verified = (
                payload.platform == MessagingPlatform.DISCORD
                and payload.action == PresenceControlAction.STATUS
                and len(payload.sender_identifiers) == 1
                and ref.identifier_type == "discord_user_id"
                and actor is not None
                and actor.id == OWNER_ENTITY_ID
                and core.profiles.has_verified_discord_binding(
                    entity_id=OWNER_ENTITY_ID, identifier_type=ref.identifier_type,
                    external_actor_id=ref.external_actor_id, account_scope=payload.account_scope,
                )
                and core.profiles.can_control_platform_presence(OWNER_ENTITY_ID)
            )
            return {"verified_discord_owner": verified}
        speaker_entity_id = None
        for ref in sorted(payload.sender_identifiers, key=lambda item: item.confidence, reverse=True):
            entity = core.profiles.resolve_actor(
                platform=payload.platform.value,
                identifier_type=ref.identifier_type,
                external_actor_id=ref.external_actor_id,
                account_scope=payload.account_scope,
            )
            if entity is not None:
                speaker_entity_id = entity.id
                break
        outcome = core.messaging.presence_control.execute_intent(
            PresenceControlIntent(platform=payload.platform, action=payload.action),
            speaker_entity_id=speaker_entity_id,
            account_scope=payload.account_scope,
        )
        return {
            "authorized": outcome.authorized,
            "executed": outcome.executed,
            "response_text": outcome.response_text,
            "platform": outcome.intent.platform.value,
            "action": outcome.intent.action.value,
            "speaker_entity_id": speaker_entity_id,
            "snapshot": outcome.snapshot.model_dump(mode="json") if outcome.snapshot else None,
        }

    @app.get("/v1/operator/messaging/audit", dependencies=[Depends(require_auth)])
    def messaging_operator_audit(
        platform: MessagingPlatform | None = None,
        conversation_id: str | None = Query(default=None, max_length=512),
        limit: int = Query(default=100, ge=1, le=500),
        reveal_private: Literal["false", "true"] = "false",
    ):
        items = core.messaging_store.list_audit(
            platform=platform,
            conversation_id=conversation_id,
            limit=limit,
        )
        reveal = reveal_private == "true"
        rows = []
        for item in items:
            data = item.model_dump(mode="json")
            if not reveal:
                data["sender_external_id"] = _mask_identifier(item.sender_external_id)
                data["conversation_id"] = _mask_identifier(item.conversation_id)
                data["mentions"] = [_mask_identifier(value) for value in item.mentions]
            rows.append(data)
        return {"records": rows, "private_revealed": reveal}

    @app.get("/v1/operator/messaging/presence", dependencies=[Depends(require_auth)])
    def messaging_operator_presence():
        return {
            "platforms": [
                item.model_dump(mode="json") for item in core.messaging_store.list_presence()
            ],
            "authority_ids": sorted(core.profiles.platform_presence_authorities()),
        }

    @app.post("/v1/operator/messaging/presence/{platform}", dependencies=[Depends(require_auth)])
    def messaging_operator_presence_command(
        platform: MessagingPlatform,
        payload: PresenceCommandRequest,
    ):
        return core.platform_presence.request(
            platform,
            payload.command,
            account_scope=payload.account_scope,
        ).model_dump(mode="json")

    @app.put(
        "/v1/operator/messaging/presence-authority/{entity_id}",
        dependencies=[Depends(require_auth)],
    )
    def messaging_operator_presence_authority(
        entity_id: str,
        payload: PresenceAuthorityRequest,
    ):
        if not payload.confirm:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="platform presence authority change requires explicit confirmation",
            )
        profile = core.profiles.profile(entity_id)
        if profile is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="person profile not found")
        if profile.can_control_platform_presence == payload.enabled:
            return profile.model_dump(mode="json")
        saved = core.profiles.upsert_profile(
            profile.model_copy(update={"can_control_platform_presence": payload.enabled}),
            source_revision="operator:web:platform-presence-authority",
            allow_platform_presence_authority_change=True,
        )
        return saved.model_dump(mode="json")


def _mask_identifier(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) <= 4:
        return "••••"
    return "••••" + value[-4:]