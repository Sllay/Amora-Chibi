"""Explicit Discord voice pilot. Text is the canonical reply; WAV is transport only."""
from __future__ import annotations

import io
import os
import re
import wave

from amora.conversation.models import SpeechUtterance
from amora.events import PrivacyScope
from amora.voice.cloud import FishGeminiVoiceBackend

from .disclosure import audience_text_allowed, public_text_allowed

VOICE_REQUEST = "discord_owner_voice_v1"
VOICE_MAX_CHARS = 600
VOICE_MAX_BYTES = 4 * 1024 * 1024
_REQUEST = re.compile(
    r"^(?:amora[, ]+)?(?:fala(?:r)? em [áa]udio|manda(?:r)? (?:o )?[áa]udio|responde(?:r)? em [áa]udio)"
    r"(?:[ \t]+a[íi])?(?:[\s]*[:–—-][\s]*(?P<topic>[^\n].*))?[ \t.!?]*$",
    re.IGNORECASE | re.DOTALL,
)


def enabled() -> bool:
    return os.environ.get("AMORA_DISCORD_OWNER_VOICE", "").strip().lower() in {"1", "true", "yes", "on"}


def request_topic(text: str) -> str | None:
    """An anchored command; None is no request and empty string asks for a topic."""
    match = _REQUEST.fullmatch(text.strip())
    return (match.group("topic") or "").strip() if match else None


def render_attachment(item, secrets, *, max_bytes=VOICE_MAX_BYTES, max_seconds=45) -> bytes:
    """Fish receives only the realized short message and the configured clone."""
    text = item.text.strip()
    if (not text or len(text) > VOICE_MAX_CHARS or not public_text_allowed(text)
            or not audience_text_allowed(text)):
        raise ValueError("DISCORD_VOICE_TEXT_NOT_ELIGIBLE")
    backend = FishGeminiVoiceBackend(secrets, timeout_seconds=14.0)
    try:
        utterance = SpeechUtterance(
            text=text, target_id="PERSON_BK", created_at=item.created_at,
            privacy_scope=PrivacyScope.PERSONAL, metadata={"remote_tts_allowed": True},
        )
        wav = backend.render_fish_only(utterance, max_bytes=max_bytes).wav_bytes
        with wave.open(io.BytesIO(wav), "rb") as audio:
            frames = audio.getnframes()
            if (frames > max_seconds * audio.getframerate()
                    or len(audio.readframes(frames)) != frames * audio.getnchannels() * audio.getsampwidth()):
                raise ValueError("DISCORD_VOICE_WAV_INCOMPLETE")
        return wav
    finally:
        backend.close()
