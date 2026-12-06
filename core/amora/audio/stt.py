from __future__ import annotations

import math
from pathlib import Path

import httpx

from amora.secrets import SecretStore
from .models import AudioSegment, Transcript


class SttError(RuntimeError):
    pass


class SttCredentialsError(SttError):
    pass


class SttRateLimitedError(SttError):
    def __init__(self, message: str, *, retry_after: str | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class GroqWhisperSTT:
    """Groq/OpenAI-compatible Whisper transcription adapter.

    The API key is obtained only from SecretStore and is never placed in model
    output, ACIR, event payloads, or logs. Verbose segment metadata is used as a
    second no-speech gate so fan/room noise cannot silently become dialogue.
    """

    endpoint = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(
        self,
        secrets: SecretStore,
        *,
        model: str = "whisper-large-v3-turbo",
        timeout_seconds: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.secrets = secrets
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.transport = transport

    async def transcribe(self, segment: AudioSegment) -> Transcript:
        path = Path(segment.path)
        if not path.is_file():
            raise FileNotFoundError(path)
        with path.open("rb") as audio_file:
            return await self._transcribe_file(path.name, audio_file, segment.mime_type, segment.language)

    async def transcribe_discord_opus(self, audio: bytes) -> Transcript:
        """Native Discord voice notes stay in RAM and are never logged or saved."""
        return await self._transcribe_file("voice-message.ogg", audio, "audio/ogg", "pt")

    async def transcribe_live_discord_opus(self, audio: bytes, *, duration_seconds: float) -> Transcript:
        """Live frames can be noise or echo, unlike a deliberately sent note."""
        return await self._transcribe_file(
            "call-turn.ogg", audio, "audio/ogg", "pt", live_duration=duration_seconds,
        )

    async def _transcribe_file(
        self, filename: str, audio, mime: str, language: str | None,
        *, live_duration: float | None = None,
    ) -> Transcript:
        api_key = self.secrets.get("GROQ_API_KEY")
        if not api_key:
            raise SttCredentialsError("GROQ_API_KEY is not configured")
        data = {
            "model": self.model,
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if live_duration is None:
            data["prompt"] = "Conversa casual em português brasileiro. O nome próprio Amora pode aparecer como vocativo."
        else:
            data["timestamp_granularities[]"] = "segment"
        if language:
            data["language"] = language

        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds, transport=self.transport) as client:
                response = await client.post(
                    self.endpoint, headers={"Authorization": f"Bearer {api_key}"},
                    data=data, files={"file": (filename, audio, mime)},
                )
        except httpx.RequestError as exc:
            raise SttError("Groq STT transport failed") from exc

        if response.status_code == 429:
            raise SttRateLimitedError(
                "Groq STT rate limit exceeded",
                retry_after=response.headers.get("retry-after"),
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise SttError(f"Groq STT failed with HTTP {response.status_code}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise SttError("Groq STT returned invalid JSON") from exc
        if (not isinstance(payload, dict) or not isinstance(payload.get("text"), str)
                or not isinstance(payload.get("segments", []), list)):
            raise SttError("Groq STT returned an invalid transcription")
        raw_text = payload["text"].strip()
        metadata: dict[str, str] = {}
        for key in (
            "x-ratelimit-remaining-requests",
            "x-ratelimit-reset-requests",
            "retry-after",
        ):
            if key in response.headers:
                metadata[key] = response.headers[key]

        request_id = response.headers.get("x-request-id")
        if not request_id and isinstance(payload.get("x_groq"), dict):
            request_id = payload["x_groq"].get("id")

        segments = [item for item in payload.get("segments", []) if isinstance(item, dict)]
        avg_logprob: float | None = None
        no_speech_prob: float | None = None
        if segments:
            weighted_logprob = 0.0
            weighted_no_speech = 0.0
            total_weight = 0.0
            for item in segments:
                try:
                    start = float(item.get("start", 0.0))
                    end = float(item.get("end", start))
                    weight = max(0.05, end - start)
                    logprob = float(item.get("avg_logprob", -1.0))
                    no_speech = float(item.get("no_speech_prob", 0.0))
                except (TypeError, ValueError):
                    continue
                if not all(map(math.isfinite, (start, end, weight, logprob, no_speech))):
                    continue
                weighted_logprob += logprob * weight
                weighted_no_speech += no_speech * weight
                total_weight += weight
            if total_weight > 0:
                avg_logprob = weighted_logprob / total_weight
                no_speech_prob = weighted_no_speech / total_weight

        rejected = False
        rejection_reason: str | None = None
        word_count = len(raw_text.split())
        if not raw_text:
            rejected = True
            rejection_reason = "EMPTY_TRANSCRIPT"
        elif live_duration is not None:
            rejection_reason = _live_rejection(payload["segments"] if "segments" in payload else [],
                                               raw_text, live_duration)
            rejected = rejection_reason is not None
        elif no_speech_prob is not None and no_speech_prob >= 0.60:
            rejected = True
            rejection_reason = "HIGH_NO_SPEECH_PROBABILITY"
        elif (
            no_speech_prob is not None
            and avg_logprob is not None
            and no_speech_prob >= 0.35
            and avg_logprob <= -0.75
        ):
            rejected = True
            rejection_reason = "LOW_CONFIDENCE_NOISY_SEGMENT"
        elif (
            word_count <= 2
            and no_speech_prob is not None
            and no_speech_prob >= 0.45
        ):
            rejected = True
            rejection_reason = "SHORT_LOW_EVIDENCE_TRANSCRIPT"

        confidence = None
        if avg_logprob is not None:
            confidence = max(0.0, min(1.0, math.exp(avg_logprob)))
            metadata["avg_logprob"] = f"{avg_logprob:.6f}"
        if no_speech_prob is not None:
            metadata["no_speech_prob"] = f"{no_speech_prob:.6f}"
        metadata["speech_rejected"] = "true" if rejected else "false"
        if rejection_reason:
            metadata["rejection_reason"] = rejection_reason

        return Transcript(
            text="" if rejected else raw_text,
            provider="groq",
            model=self.model,
            language=language,
            confidence=confidence,
            request_id=request_id,
            provider_metadata=metadata,
        )


def _live_rejection(segments: list, text: str, duration: float) -> str | None:
    """Require timed evidence for the whole turn. Never blacklist valid words.

    Don't let a confident segment average out a fabricated one. Reject the turn
    rather than silently dropping a clause that could change its meaning.
    """
    if not segments:
        return "NO_SEGMENT_EVIDENCE"
    segment_text = []
    for segment in segments:
        try:
            if not isinstance(segment, dict):
                raise ValueError
            phrase = segment["text"]
            if not isinstance(phrase, str):
                raise ValueError
            if not phrase.strip():
                continue
            start, end, logprob, no_speech, ratio = (
                float(segment[k]) for k in ("start", "end", "avg_logprob", "no_speech_prob", "compression_ratio")
            )
            if not all(map(math.isfinite, (start, end, logprob, no_speech, ratio))):
                raise ValueError
            if not (0 <= start < end <= duration + 0.12 and logprob <= 0
                    and 0 <= no_speech <= 1 and ratio > 0):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            return "INVALID_SEGMENT_EVIDENCE"

        short = len(phrase.split()) <= 2
        if end - start < 0.08:
            return "SEGMENT_TOO_SHORT"
        if no_speech >= (0.30 if short else 0.45):
            return "HIGH_NO_SPEECH_PROBABILITY"
        if logprob < (-0.70 if short else -0.85) or ratio >= 2.4:
            return "UNCLEAR_SPEECH"
        segment_text.append(phrase.strip())

    if " ".join(" ".join(segment_text).split()) != " ".join(text.split()):
        return "UNSUPPORTED_TRANSCRIPT_TEXT"
    return None
