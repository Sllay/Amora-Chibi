"""Owner-only Discord call turn: bounded Opus in, incremental Fish S3 PCM out."""
from __future__ import annotations

import asyncio
import base64
import binascii
import os
import logging
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from amora.audio.stt import GroqWhisperSTT, SttCredentialsError, SttError, SttRateLimitedError
from amora.cognition import CognitiveRequest
from amora.conversation.models import SpeechUtterance
from amora.events import PrivacyScope
from amora.voice.cloud import FISH_API_URL, FISH_S3_FREE_MODEL, FishGeminiVoiceBackend

from .discord_voice_ingress import opus_duration
from .discord_voice import VOICE_MAX_CHARS
from .disclosure import audience_text_allowed, public_text_allowed
from .explicit_memory import OWNER_ENTITY_ID
from .voice_probe_routes import PlaybackProbe

_LOG = logging.getLogger(__name__)
CAP = 112 * 1024
PCM_LIMIT = 44_100 * 2 * 22


class LiveCallTurn(PlaybackProbe):
    session_id: UUID
    opus_base64: str = Field(min_length=80, max_length=((CAP + 2) // 3) * 4)


def allowed_call_turn(core, payload: LiveCallTurn) -> bool:
    env = os.environ
    if (
        env.get("AMORA_DISCORD_VOICE_PILOT_ENABLED") != "1"
        or env.get("AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED") != "1"
        or env.get("DISCORD_TEST_GUILD_ID") != payload.guild_id
        or env.get("AMORA_DISCORD_VOICE_PILOT_GUILD_ID") != payload.guild_id
        or env.get("AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID") != payload.channel_id
        or env.get("AMORA_DISCORD_VOICE_PILOT_OWNER_ID") != payload.actor_id
        or payload.guild_id == payload.channel_id or payload.account_scope != "primary"
        or any(int(s) >= 1 << 64 for s in (payload.actor_id, payload.guild_id, payload.channel_id))
    ):
        return False
    actor = core.profiles.resolve_actor(
        platform="discord", identifier_type="discord_user_id",
        external_actor_id=payload.actor_id, account_scope=payload.account_scope,
    )
    return bool(actor and actor.id == OWNER_ENTITY_ID and core.profiles.can_control_platform_presence(OWNER_ENTITY_ID)
                and core.profiles.has_verified_discord_binding(
                    entity_id=OWNER_ENTITY_ID, identifier_type="discord_user_id",
                    external_actor_id=payload.actor_id, account_scope=payload.account_scope))


async def fish_pcm(core, client, text: str) -> AsyncIterator[bytes]:
    voice = FishGeminiVoiceBackend(core.secrets)
    key = core.secrets.get("FISH_API_KEY")
    if not key or not voice.reference_id:
        voice.close()
        return
    item = SpeechUtterance(text=text, created_at=core.clock.now(), target_id=OWNER_ENTITY_ID,
                           privacy_scope=PrivacyScope.PERSONAL, metadata={"remote_tts_allowed": True})
    try:
        payload = voice._fish_payload(item, audio_format="pcm")
    finally:
        voice.close()  # This transport uses its cancellable async client instead.
    async with client.stream("POST", FISH_API_URL, json=payload, headers={
        "Authorization": f"Bearer {key}", "model": FISH_S3_FREE_MODEL,
    }) as res:
        res.raise_for_status()
        async for chunk in res.aiter_bytes():
            if chunk:
                yield chunk


async def speak_turn(core, payload, text: str, *, trace_id: str) -> AsyncIterator[bytes]:
    # Keep the canonical Core response path, but do not create a text outbox
    # or a cross-device speech delivery. Never speak a draft: check the entire
    # final result so a protected literal split across clauses cannot leak.
    async with asyncio.timeout(25), httpx.AsyncClient(timeout=7.0) as client:
        request = CognitiveRequest(
            text=text, speaker_id=OWNER_ENTITY_ID, target_id="ENTITY_AMORA",
            privacy_scope=PrivacyScope.PERSONAL, remote_processing_allowed=True,
            session_id=f"DISCORD_OWNER_CALL:{payload.session_id}",
            metadata={"platform": "discord", "interaction_mode": "live_call"},
        )
        loop = asyncio.get_running_loop()
        reasoning_started = loop.time()
        plan = await core.cognition.respond(request, on_segment=None)
        _LOG.info("discord_live_call_response_ready", extra={
            "call_trace_id": trace_id,
            "response_ms": round((loop.time() - reasoning_started) * 1000),
        })
        speech = plan.speech_text.strip()
        display = plan.display_text.strip()
        if (not speech or len(speech) > VOICE_MAX_CHARS or not public_text_allowed(speech)
                or not audience_text_allowed(speech) or not public_text_allowed(display)
                or not audience_text_allowed(display)
                or not await asyncio.to_thread(allowed_call_turn, core, payload)):
            return
        total = 0
        started = asyncio.get_running_loop().time()
        tail = b""
        async for chunk in fish_pcm(core, client, speech):
            data = tail + chunk
            n = len(data) & ~1
            tail = data[n:]
            if n and total == 0:
                _LOG.info("discord_live_call_first_pcm", extra={
                    "call_trace_id": trace_id,
                    "model": FISH_S3_FREE_MODEL, "fish_first_pcm_ms":
                    round((asyncio.get_running_loop().time() - started) * 1000),
                })
            total += n
            if total > PCM_LIMIT:
                return
            if n:
                yield data[:n]


def register_live_call_route(app, core, require_auth):
    active = None
    lease_until = next_at = float("-inf")

    @app.post("/v1/messaging/worker/discord-call-turn", dependencies=[Depends(require_auth)])
    async def discord_call_turn(payload: LiveCallTurn, request: Request):
        nonlocal active, lease_until, next_at
        if (getattr(request.state, "security_role", None) != "messaging"
                or not await asyncio.to_thread(allowed_call_turn, core, payload)):
            raise HTTPException(403, "DISCORD_LIVE_CALL_DENIED")
        try:
            opus = base64.b64decode(payload.opus_base64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "DISCORD_LIVE_CALL_AUDIO_INVALID") from None
        duration = opus_duration(opus) if len(opus) <= CAP else None
        if duration is None or not 0.30 <= duration <= 6:
            raise HTTPException(400, "DISCORD_LIVE_CALL_AUDIO_INVALID")
        now = asyncio.get_running_loop().time()
        if (active is not None and now < lease_until) or now < next_at:
            raise HTTPException(429, "DISCORD_LIVE_CALL_BUSY")
        next_at = now + 1.5
        lease = active = object()
        lease_until = now + 36
        # Per-turn correlation only: do not log the Discord IDs, session, or text.
        trace_id = uuid4().hex

        def release():
            nonlocal active
            if active is lease:
                active = None
        try:
            started = asyncio.get_running_loop().time()
            async with asyncio.timeout(7):
                transcript = await GroqWhisperSTT(core.secrets, timeout_seconds=5).transcribe_live_discord_opus(
                    opus, duration_seconds=duration,
                )
            text = transcript.text.strip()
            _LOG.info("discord_live_call_stt_result", extra={
                "call_trace_id": trace_id,
                "audio_ms": round(duration * 1000),
                "transcription_ms": round((asyncio.get_running_loop().time() - started) * 1000),
                "speech_accepted": bool(text),
                "rejection_reason": transcript.provider_metadata.get("rejection_reason"),
            })
            if not text or len(text) > 1000 or not public_text_allowed(text) or not audience_text_allowed(text):
                release()
                return Response(status_code=204, headers={"Cache-Control": "no-store"})
        except (TimeoutError, SttError) as exc:
            release()
            reason = (
                "quota" if isinstance(exc, SttRateLimitedError)
                else "credentials" if isinstance(exc, SttCredentialsError)
                else "timeout" if isinstance(exc, TimeoutError) or isinstance(exc.__cause__, httpx.TimeoutException)
                else "provider"
            )
            upstream = exc.__cause__.response.status_code if isinstance(exc.__cause__, httpx.HTTPStatusError) else None
            _LOG.warning("discord_live_call_stt_unavailable", extra={
                "call_trace_id": trace_id, "stt_failure": reason, "stt_upstream_status": upstream,
                "transcription_ms": round((asyncio.get_running_loop().time() - started) * 1000),
            })
            raise HTTPException(503, "DISCORD_LIVE_CALL_STT_UNAVAILABLE",
                                headers={"X-Amora-Call-Trace-Id": trace_id}) from None
        except BaseException:
            release()
            raise

        async def chunks():
            try:
                async for chunk in speak_turn(core, payload, text, trace_id=trace_id):
                    yield chunk
            except Exception as exc:
                # Avoid including upstream URLs, payload, transcript or secrets.
                _LOG.warning("discord_live_call_stream_failed", extra={"call_trace_id": trace_id, "failure_type": type(exc).__name__})
            finally:
                release()

        return StreamingResponse(chunks(), media_type="application/octet-stream",
                                 headers={"Cache-Control": "no-store", "X-Amora-Pcm": "s16le/44100/1",
                                          "X-Amora-Call-Trace-Id": trace_id})
