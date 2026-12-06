"""Explicit Discord voice pilot. Text is the canonical reply; WAV is transport only."""
from __future__ import annotations

import io
import logging
import os
import re
import struct
import wave

from amora.conversation.models import SpeechUtterance
from amora.events import PrivacyScope
from amora.voice.cloud import FishGeminiVoiceBackend

from .disclosure import audience_text_allowed, public_text_allowed

_LOG = logging.getLogger("amora.discord_voice")

VOICE_REQUEST = "discord_owner_voice_v1"
VOICE_TAG = "discord_owner_voice_tag_v1"
AUDIO_SUFFIX = "[*audio*]"
VOICE_SAMPLE_TEXT = "Oi! Tô aqui. Tudo bem por aí?"
VOICE_MAX_CHARS = 600
VOICE_MAX_BYTES = 4 * 1024 * 1024
_REQUEST = re.compile(
    r"^(?:amora[, ]+)?(?:fala(?:r)? em [áa]udio|responde(?:r)? em [áa]udio|"
    r"(?:pode )?(?:(?:me|mim) )?mand(?:a|e|ar) (?:me )?(?:(?:o|um) )?[áa]udio)"
    r"(?:[ \t]+a[íi])?(?:[\s]*[:–—-][\s]*(?P<topic>[^\n].*))?[ \t.!?]*$",
    re.IGNORECASE | re.DOTALL,
)


def enabled() -> bool:
    return os.environ.get("AMORA_DISCORD_OWNER_VOICE", "").strip().lower() in {"1", "true", "yes", "on"}


def request_topic(text: str) -> str | None:
    """An anchored command; None is no request and empty string requests the fixed voice sample."""
    match = _REQUEST.fullmatch(text.strip())
    return (match.group("topic") or "").strip() if match else None


def tagged_text(text: str) -> str | None:
    """Strip a literal final modifier, never quoted/mid-sentence text or a bare tag."""
    trimmed = text.rstrip()
    if not trimmed.endswith(AUDIO_SUFFIX) or trimmed.endswith("\\" + AUDIO_SUFFIX):
        return None
    return trimmed[:-len(AUDIO_SUFFIX)].rstrip() or None


# Fish's HTTP-streamed PCM WAV announces placeholder RIFF/data sizes
# while the final response is already byte-bounded and complete. Match only
# the exact observed header, never a loosely truncated arbitrary WAV.
_FISH_STREAM_RIFF = 0xFFFFFF24
_FISH_STREAM_DATA = 0xFFFFFF00


def finalize_fish_streaming_wav(wav: bytes) -> bytes:
    if (len(wav) < 44 or wav[:4] != b"RIFF"
            or int.from_bytes(wav[4:8], "little") != _FISH_STREAM_RIFF):
        return wav  # Conventional WAV goes through the usual strict checks.
    fields = struct.unpack_from("<4sI4s4sIHHIIHH4sI", wav)
    _, _, wtype, fmt, fmt_size, codec, channels, rate, byte_rate, align, bits, data, size = fields
    available = len(wav) - 44
    if (wtype != b"WAVE" or fmt != b"fmt " or fmt_size != 16 or codec != 1
            or channels not in {1, 2} or not 8_000 <= rate <= 48_000
            or bits != 16 or align != channels * 2 or byte_rate != rate * align
            or data != b"data" or size != _FISH_STREAM_DATA
            or available <= 0 or available % align):
        raise ValueError("DISCORD_VOICE_WAV_INCOMPLETE")
    result = bytearray(wav)
    struct.pack_into("<I", result, 4, len(wav) - 8)
    struct.pack_into("<I", result, 40, available)
    return bytes(result)


def render_attachment(item, secrets, *, max_bytes=VOICE_MAX_BYTES, max_seconds=45) -> bytes:
    """Fish receives only the realized short message and the configured clone."""
    text = item.text.strip()
    if (not text or len(text) > VOICE_MAX_CHARS or not public_text_allowed(text)
            or not audience_text_allowed(text)):
        raise ValueError("DISCORD_VOICE_TEXT_NOT_ELIGIBLE")
    # Reauthorized explicit owner DM voice replies use the pilot; older
    # audio commands and unrelated surfaces keep their current model.
    from .discord_voice_ingress import NOTE_OK, VOICE_INGEST, enabled as ingress_enabled
    metadata = getattr(item, "metadata", {})
    use_s3 = (ingress_enabled()
              and os.getenv("AMORA_DISCORD_DM_FISH_S3_PILOT", "").strip().lower() in {"1", "true", "yes", "on"}
              and (metadata.get(VOICE_INGEST) == NOTE_OK
                   or metadata.get(VOICE_TAG) is True))
    backend = FishGeminiVoiceBackend(secrets, timeout_seconds=14.0)
    try:
        utterance = SpeechUtterance(
            text=text, target_id="PERSON_BK", created_at=item.created_at,
            privacy_scope=PrivacyScope.PERSONAL, metadata={"remote_tts_allowed": True},
        )
        result = backend.render_fish_only(utterance, max_bytes=max_bytes,
                                          **({"use_s3_free": True} if use_s3 else {}))
        wav = finalize_fish_streaming_wav(result.wav_bytes)
        with wave.open(io.BytesIO(wav), "rb") as audio:
            frames = audio.getnframes()
            if (frames > max_seconds * audio.getframerate()
                    or len(audio.readframes(frames)) != frames * audio.getnchannels() * audio.getsampwidth()):
                raise ValueError("DISCORD_VOICE_WAV_INCOMPLETE")
        if use_s3:
            _LOG.info("discord_dm_fish_s3_rendered", extra={
                "model": "s3-pro-free",
                "audio_bytes": len(wav),
                "synthesis_ms": max(0, round(result.synthesis_seconds * 1000)),
            })
        return wav
    finally:
        backend.close()
