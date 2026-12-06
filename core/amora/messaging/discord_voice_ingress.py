"""Owner-only, opt-in Discord voice notes. No audio enters the messaging ledger."""
from __future__ import annotations

import asyncio
import base64
import os
import re

from fastapi import HTTPException

from amora.audio.stt import GroqWhisperSTT, SttError

from .explicit_memory import OWNER_ENTITY_ID, is_verified_owner
from .generation_lifecycle import InboundGenerationBusy
from .models import VOICE_NOTE_MAX_BYTES, VOICE_NOTE_MAX_SECONDS

VOICE_INGEST = "discord_voice_ingest_v1"
NOTE_OK = "transcribed"
NOTE_UNAVAILABLE = "unavailable"
ID_PATTERN = re.compile(r"[1-9][0-9]{16,19}")


def enabled() -> bool:
    return os.getenv("AMORA_DISCORD_DM_AUDIO", "").strip().lower() in {"true", "1", "yes", "on"}


def opus_duration(data: bytes) -> float | None:
    """Accept one bounded Ogg/Opus stream, using its final 48 kHz sample count."""
    offset = 0
    page = 0
    previous = 0
    while offset + 27 <= len(data):
        header = data[offset:offset + 27]
        if header[:5] != b"OggS\0":
            return None
        flags = header[5]
        granule = int.from_bytes(header[6:14], "little")
        stream = header[14:18]
        sequence = int.from_bytes(header[18:22], "little")
        count = header[26]
        body_start = offset + 27 + count
        if body_start > len(data) or not count:
            return None
        end = body_start + sum(data[offset + 27:body_start])
        if end > len(data):
            return None
        if page == 0:
            if (flags != 2 or count != 1 or end - body_start != 19 or granule
                    or data[body_start:body_start + 9] != b"OpusHead\x01"
                    or data[body_start + 9] not in {1, 2}):
                return None
            serial = stream
            pre_skip = int.from_bytes(data[body_start + 10:body_start + 12], "little")
        elif stream != serial or flags & ~5:
            return None
        if page == 1 and (flags != 0 or data[body_start:body_start + 8] != b"OpusTags"):
            return None
        if sequence != page:
            return None
        if granule != (1 << 64) - 1:
            if granule < previous or granule > pre_skip + VOICE_NOTE_MAX_SECONDS * 48_000:
                return None
            previous = granule
        if flags & 4:
            if end != len(data) or page < 2 or not pre_skip < granule <= previous:
                return None
            return (granule - pre_skip) / 48_000
        page += 1
        offset = end
    return None


class DiscordVoiceIngress:
    def __init__(self, core):
        self.core = core
        self.active: dict[str, asyncio.Task] = {}

    async def receive(self, message, role):
        if role != "messaging" or not enabled():
            raise HTTPException(403, "DISCORD_DM_AUDIO_NOT_ALLOWED")
        actor = message.sender_identifiers[0].external_actor_id
        if not all(ID_PATTERN.fullmatch(value) and int(value) < (1 << 64)
                   for value in (actor, message.message_id, message.conversation_id,
                                 message.incoming_voice_note.attachment_id)):
            raise HTTPException(403, "DISCORD_DM_AUDIO_NOT_ALLOWED")
        if not await asyncio.to_thread(is_verified_owner, self.core.profiles, message, OWNER_ENTITY_ID):
            raise HTTPException(403, "DISCORD_DM_AUDIO_NOT_ALLOWED")
        key = self.core.messaging._inbound_key(message)
        task = self.active.get(key)
        if task is None:
            if len(self.active) >= 4:
                raise InboundGenerationBusy()
            task = self.active[key] = asyncio.create_task(self._receive(message))
            def release(done):
                self.active.pop(key, None)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(release)
        return await asyncio.shield(task)

    async def _receive(self, message):
        messaging = self.core.messaging
        note = message.incoming_voice_note
        clean = message.model_copy(update={"incoming_voice_note": None})
        if await asyncio.to_thread(messaging._source_invalidated, clean):
            return await asyncio.to_thread(messaging._invalidated_result, clean)
        audit = await messaging._audit_call(
            clean, "get_audit", platform=clean.platform, account_scope=clean.account_scope,
            conversation_id=clean.conversation_id, message_id=clean.message_id,
        )
        if audit is not None:
            state = audit.metadata.get(VOICE_INGEST)
            if (audit.sender_external_id != clean.sender_identifiers[0].external_actor_id
                    or state not in {NOTE_OK, NOTE_UNAVAILABLE}):
                raise HTTPException(409, "DISCORD_DM_AUDIO_SOURCE_CONFLICT")
            clean.text = audit.text
            clean._discord_voice_ingest = state
            return await messaging.receive(clean)
        text = ""
        if note.content_base64 and note.duration_seconds:
            try:
                audio = base64.b64decode(note.content_base64, validate=True)
                if (len(audio) > VOICE_NOTE_MAX_BYTES or len(audio) != clean.attachments[0].size_bytes):
                    raise ValueError("invalid voice size")
                duration = opus_duration(audio)
                if duration is None or abs(duration - note.duration_seconds) > 2:
                    raise ValueError("invalid voice duration")
                async with asyncio.timeout(16):
                    transcript = await GroqWhisperSTT(self.core.secrets, timeout_seconds=13).transcribe_discord_opus(audio)
                if 0 < len(transcript.text.strip()) <= 4000:
                    text = transcript.text.strip()
            except (SttError, TimeoutError, ValueError):
                pass
        if await asyncio.to_thread(messaging._source_invalidated, clean):
            return await asyncio.to_thread(messaging._invalidated_result, clean)
        # Fail closed if permission changed while the provider was working.
        if not enabled() or not await asyncio.to_thread(is_verified_owner, self.core.profiles, clean, OWNER_ENTITY_ID):
            raise HTTPException(403, "DISCORD_DM_AUDIO_NOT_ALLOWED")
        clean.text = text
        clean._discord_voice_ingest = NOTE_OK if text else NOTE_UNAVAILABLE
        return await messaging.receive(clean)
