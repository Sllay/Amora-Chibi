"""Opt-in OneAIAPIKey fallback for PUBLIC and narrowly authorized owner DM text."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
import re
from time import perf_counter
from typing import Awaitable, Callable
from uuid import UUID

import httpx

from amora.events import PrivacyScope
from amora.models import ProviderClass, ProviderDescriptor, TaskClass

from .models import CognitiveContext
from .provider_prompt import ProviderPrompt
from .providers import ProviderError
from .realization import RealizationError, RealizationValidator


@dataclass(frozen=True)
class _DMGrant:
    turn_id: UUID
    text: str
    guard: Callable[[], Awaitable[bool]]


_ACTIVE_OWNER_DM: ContextVar[_DMGrant | None] = ContextVar("oneai_owner_dm_grant", default=None)


def oneai_owner_dm_enabled() -> bool:
    return os.getenv("AMORA_ONEAIAPIKEY_OWNER_DM", "").strip().lower() in {"1", "true", "yes", "on"}


@contextmanager
def grant_verified_owner_dm(turn_id: UUID, text: str, guard: Callable[[], Awaitable[bool]]):
    """Bind a grant internally to one validated ingress; never accept metadata."""
    token = _ACTIVE_OWNER_DM.set(_DMGrant(turn_id, text, guard))
    try:
        yield
    finally:
        _ACTIVE_OWNER_DM.reset(token)


def _owner_dm_grant(turn_id: UUID, text: str) -> _DMGrant | None:
    grant = _ACTIVE_OWNER_DM.get()
    if grant is None or grant.turn_id != turn_id or grant.text != text:
        return None
    return grant


_PRIVATE_CONTEXT_ACTS = frozenset({
    "answer_self_fact", "relational_reaction", "continue_topic", "tease", "complain",
    "respond_to_disclosure", "set_boundary", "support_request",
})
_PRIVATE_CONTEXT_CUE = re.compile(
    r"\b(?:lembra\w*|recorda\w*|na nossa conversa|entre nos|nosso vinculo|"
    r"nossa rela[cç][aã]o|nossos momentos|momentos juntos|"
    r"(?:eu|tu|voce|vc|a gente|nos)\s+(?:(?:ja|me|te|lhe)\s+){0,2}(?:disse|falou|contou|respondeu|conversou|combinou)|"
    r"(?:o que|como|quanto|voce|vc|tu)\b.{0,36}\b(?:sente|sentiu|"
    r"sentimentos|amor|ama|me ama|gosta de mim|me ve|me enxerga|saudade|obsessiv[ao]|ciumes?)\b|"
    r"(?:meu|nosso|seu|teu)\s+(?:amor|apego|sentimento)|(?:sua|tua)\s+personalidade)\b"
)


def oneai_owner_dm_context_needed(context: CognitiveContext) -> bool:
    from amora.memory.recall_intent import normalize_recall
    return bool(
        context.dialogue_plan.get("act") in _PRIVATE_CONTEXT_ACTS
        or context.dialogue_plan.get("self_choice_keys")
        or _PRIVATE_CONTEXT_CUE.search(normalize_recall(context.user_text))
    )


def oneai_owner_dm_candidate(turn_id: UUID, text: str, context: CognitiveContext) -> bool:
    return _owner_dm_grant(turn_id, text) is not None and not oneai_owner_dm_context_needed(context)


# Conservative local identifiers, not a semantic DLP guarantee. Never resolve
# placeholders back into original identifiers in an external response.
_DM_IDENTIFIERS = (
    (re.compile(r"https?://[^\s<>]+", re.I), "[link oculto]"),
    (re.compile(r"(?<![\w.+-])[\w.+-]+@[\w.-]+\.[a-z]{2,}", re.I), "[e-mail oculto]"),
    (re.compile(r"(?<!\d)(?:\d{3}\.\d{3}\.\d{3}-\d{2}|\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2})(?!\d)"),
     "[documento oculto]"),
    (re.compile(r"(?<!\w)(?:\+55[ -]?)?\(\d{2}\)[ -]?\d{4,5}[- ]?\d{4}(?!\d)"),
     "[telefone oculto]"),
    (re.compile(r"<@!?\d{17,22}>"), "[menção oculta]"),
)
_DM_SECRETS = re.compile(r"\b(?:Bearer\s+[A-Za-z0-9._~-]{12,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,})", re.I)


def _masked_owner_text(text: str) -> str:
    for pattern, replacement in _DM_IDENTIFIERS:
        text = pattern.sub(replacement, text)
    return text


class OneAIAPIKeyCognitiveProvider:
    API_URL = "https://api.oneaiapikey.com/v1/chat/completions"
    MODEL = "nvidia-deepseek-v4-1-flash:free"
    SECRET = "ONEAIAPIKEY_API_KEY"
    TIMEOUT_SECONDS = 12.0

    def __init__(self, secrets, *, allow_public: bool = True, allow_owner_dm: bool = False):
        self.secrets = secrets
        self.allow_owner_dm = allow_owner_dm
        scopes = (({PrivacyScope.PUBLIC} if allow_public else set())
                  | ({PrivacyScope.PERSONAL} if allow_owner_dm else set()))
        self.descriptor = ProviderDescriptor(
            name="oneaiapikey", model=self.MODEL,
            capabilities=frozenset({TaskClass.SOCIAL_DIALOGUE}),
            available=bool(scopes and secrets.get(self.SECRET)),
            quality=0.72, latency_score=0.65, cost_score=0.0, priority=0,
            provider_class=ProviderClass.REMOTE_EPHEMERAL,
            allowed_privacy_scopes=frozenset(scopes),
            supports_structured_output=True, supports_streaming=False,
            context_window_tokens=8192,
            metadata={"social_secondary_preference": True, "social_fallback_precedence": 1,
                      "zero_cost_path": True, "endpoint": self.API_URL},
        )

    async def realize(self, context: CognitiveContext) -> dict:
        grant = None
        if context.privacy_scope == PrivacyScope.PERSONAL and self.allow_owner_dm:
            grant = _owner_dm_grant(context.turn_id, context.user_text)
        if (context.privacy_scope not in self.descriptor.allowed_privacy_scopes
                or (context.privacy_scope == PrivacyScope.PERSONAL and grant is None)
                or not context.remote_processing_allowed
                or context.temporal_opportunity
                or context.visual_observation or context.web_research
                or context.dialogue_plan.get("self_choice_keys")
                or {"SCHEDULED_REMINDER", "AUTONOMOUS_INITIATION", "COGNITIVE_REFLECTION"}
                   .intersection(context.reason_codes)):
            raise ProviderError("OneAIAPIKey is limited to public text or verified owner text DMs")
        text = context.user_text
        if not (0 < len(text.encode("utf-8")) <= 6000):
            raise ProviderError("OneAIAPIKey public input outside validated bounds")
        kinds = [k for k in (context.dialogue_plan.get("response_moves") or [])
                 if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,64}", k)][:12]
        if not kinds:
            raise ProviderError("OneAIAPIKey requires a public dialogue plan")
        # No history, canon, memory, profiles, attachments, IDs or free-form
        # context fields are serialized, even in a verified owner DM.
        instructions = (
            "Responda em português brasileiro, natural e breve. Não invente fatos pessoais. "
            'Retorne somente um JSON {"moves":[{"kind":"...","text":"..."}],'
            '"closing":"statement","self_choices":[]}. Atos permitidos: '
            + ", ".join(kinds)
            + (". Pergunta final é permitida quando fizer sentido." if context.dialogue_plan.get("ask_followup")
               else ". Não termine com pergunta.")
        )
        if grant is not None:
            from amora.messaging.disclosure import audience_text_allowed, public_text_allowed
            from amora.messaging.explicit_memory import _CREDENTIAL
            if (_CREDENTIAL.search(text) or _DM_SECRETS.search(text) or not public_text_allowed(text)
                    or not audience_text_allowed(text)):
                raise ProviderError("OneAIAPIKey blocked protected input")
            if oneai_owner_dm_context_needed(context):
                raise ProviderError("OneAIAPIKey has no authorized private conversational context")
            if not await grant.guard():
                raise ProviderError("OneAIAPIKey owner DM grant was revoked")
        outbound_text = _masked_owner_text(text) if grant is not None else text
        output, usage = await self._complete(instructions, outbound_text)
        try:
            validated = RealizationValidator.parse_and_validate(context, output, enforce_dialogue_plan=True)
        except RealizationError:
            raise ProviderError("OneAIAPIKey reply failed Core validation") from None
        if validated.frame.self_choices:
            raise ProviderError("OneAIAPIKey reply attempted a canonical choice")
        return {**validated.frame.model_dump(mode="json"), "_usage": usage}

    async def probe(self) -> dict:
        """One authorized synthetic request. No conversation or memory access."""
        result, usage = await self._complete(
            'Responda em JSON com uma string no campo answer.', 'Quanto é 2 mais 2?'
        )
        return {"success": result.get("answer") == "4", "model": self.MODEL, **usage}

    async def _complete(self, instruction: str, text: str) -> tuple[dict, dict]:
        key = self.secrets.get(self.SECRET)
        if not key:
            raise ProviderError("OneAIAPIKey secret missing")
        payload = {
            "model": self.MODEL,
            "messages": ProviderPrompt.text_only(instruction, text).chat_messages(),
            "stream": False,
            "max_tokens": 600,
            "response_format": {"type": "json_object"},
        }
        started = perf_counter()
        async with asyncio.timeout(self.TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                follow_redirects=False, timeout=httpx.Timeout(self.TIMEOUT_SECONDS, connect=4)
            ) as client:
                async with client.stream("POST", self.API_URL,
                    headers={"Authorization": f"Bearer {key}", "X-No-Log": "true",
                             "X-Request-Timeout": "10000"},
                    json=payload,
                ) as response:
                    if response.status_code != 200:
                        raise ProviderError("OneAIAPIKey rejected request", status_code=response.status_code,
                                            retry_after=response.headers.get("Retry-After"))
                    if response.headers.get("X-Fallback-From") is not None:
                        raise ProviderError("OneAIAPIKey substituted the pinned model")
                    body = bytearray()
                    async for part in response.aiter_bytes():
                        if len(body) + len(part) > 65536:
                            raise ProviderError("OneAIAPIKey reply exceeded local bound")
                        body.extend(part)
                    quota = response.headers.get("X-Daily-Remaining")
        try:
            root = json.loads(body)
            if root.get("model") != self.MODEL or root.get("error"):
                raise ValueError
            choice = root["choices"][0]
            if choice.get("finish_reason") != "stop" or choice["message"].get("tool_calls"):
                raise ValueError
            output = json.loads(choice["message"]["content"])
            if not isinstance(output, dict):
                raise ValueError
        except (AttributeError, KeyError, ValueError, IndexError, TypeError):
            raise ProviderError("OneAIAPIKey reply did not match the pinned JSON contract") from None
        usage = root.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return output, {"status_code": 200, "latency_ms": (perf_counter() - started) * 1000,
                        "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                        "remaining_requests": int(quota) if quota and re.fullmatch(r"[0-9]{1,8}", quota) else None}
