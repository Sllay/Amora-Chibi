"""Opt-in OneAIAPIKey fallback for explicitly PUBLIC text only."""
from __future__ import annotations

import asyncio
import json
import re
from time import perf_counter

import httpx

from amora.events import PrivacyScope
from amora.models import ProviderClass, ProviderDescriptor, TaskClass

from .models import CognitiveContext
from .providers import ProviderError
from .realization import RealizationError, RealizationValidator


class OneAIAPIKeyCognitiveProvider:
    API_URL = "https://api.oneaiapikey.com/v1/chat/completions"
    MODEL = "nvidia-deepseek-v4-1-flash:free"
    SECRET = "ONEAIAPIKEY_API_KEY"
    TIMEOUT_SECONDS = 12.0

    def __init__(self, secrets):
        self.secrets = secrets
        self.descriptor = ProviderDescriptor(
            name="oneaiapikey", model=self.MODEL,
            capabilities=frozenset({TaskClass.SOCIAL_DIALOGUE}),
            available=bool(secrets.get(self.SECRET)),
            quality=0.72, latency_score=0.65, cost_score=0.0, priority=0,
            provider_class=ProviderClass.REMOTE_EPHEMERAL,
            allowed_privacy_scopes=frozenset({PrivacyScope.PUBLIC}),
            supports_structured_output=True, supports_streaming=False,
            context_window_tokens=8192,
            metadata={"social_secondary_preference": True, "social_fallback_precedence": 1,
                      "zero_cost_path": True, "endpoint": self.API_URL},
        )

    async def realize(self, context: CognitiveContext) -> dict:
        if (context.privacy_scope != PrivacyScope.PUBLIC
                or not context.remote_processing_allowed
                or context.temporal_opportunity
                or context.dialogue_plan.get("self_choice_keys")
                or {"SCHEDULED_REMINDER", "AUTONOMOUS_INITIATION", "COGNITIVE_REFLECTION"}
                   .intersection(context.reason_codes)):
            raise ProviderError("OneAIAPIKey is limited to public text dialogue")
        text = context.user_text
        if not (0 < len(text.encode("utf-8")) <= 6000):
            raise ProviderError("OneAIAPIKey public input outside validated bounds")
        kinds = [k for k in (context.dialogue_plan.get("response_moves") or [])
                 if isinstance(k, str) and re.fullmatch(r"[a-z_]{1,64}", k)][:12]
        if not kinds:
            raise ProviderError("OneAIAPIKey requires a public dialogue plan")
        # No history, canon, memory, profiles, attachments, IDs or free-form
        # context fields are serialized. The user turn itself must be PUBLIC.
        instructions = (
            "Responda em português brasileiro, natural e breve. Não invente fatos pessoais. "
            'Retorne somente um JSON {"moves":[{"kind":"...","text":"..."}],'
            '"closing":"statement","self_choices":[]}. Atos permitidos: '
            + ", ".join(kinds)
            + (". Pergunta final é permitida quando fizer sentido." if context.dialogue_plan.get("ask_followup")
               else ". Não termine com pergunta.")
        )
        output, usage = await self._complete(instructions, text)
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
            "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": text}],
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
