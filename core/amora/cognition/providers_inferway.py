"""Structured dialogue only, through the pinned Inferway Qwen endpoint."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
from time import perf_counter

import httpx

from amora.events import PrivacyScope
from amora.latency_trace import set_ms
from amora.models import ProviderClass, ProviderDescriptor, TaskClass

from .context_budget import ensure_payload
from .payload_metrics import log_payload_metrics
from .provider_prompt import ProviderPrompt
from .provider_resilience import terminal_realization_error
from .providers import ProviderError
from .providers_identity import _realization_schema
from .providers_structured import _dialogue_token_budget
from .realization import realization_instruction


class InferwayCognitiveProvider:
    API_URL = "https://api.inferway.ai/v1/chat/completions"
    MODEL = "qwen/qwen4-35b-a3b-uncensored"

    def __init__(self, secrets, *, timeout_seconds: float = 25.0):
        self.secrets = secrets
        self.timeout_seconds = timeout_seconds
        self._http_client = None
        self._http_loop = None
        self._http_config = None
        self.descriptor = ProviderDescriptor(
            name="inferway", model=self.MODEL,
            capabilities=frozenset({TaskClass.SOCIAL_DIALOGUE}),
            available=bool(secrets.get("INFERWAY_API_KEY")),
            provider_class=ProviderClass.REMOTE_GENERAL,
            allowed_privacy_scopes=frozenset({PrivacyScope.PUBLIC, PrivacyScope.PERSONAL}),
            supports_structured_output=True, context_window_tokens=262144,
        )

    def _new_http_client(self):
        return httpx.AsyncClient(timeout=httpx.Timeout(self.timeout_seconds, connect=8.0),
                                 follow_redirects=False)

    def _config(self, key):
        return (key, self.API_URL, self.timeout_seconds)

    async def start_transport(self):
        loop = asyncio.get_running_loop()
        if self._http_client is not None:
            if self._http_loop is not loop:
                raise RuntimeError("Inferway transport belongs to a different event loop")
            return
        key = self.secrets.get("INFERWAY_API_KEY")
        if key:
            self._http_client = self._new_http_client()
            self._http_loop = loop
            self._http_config = self._config(key)

    async def stop_transport(self):
        if self._http_client is None:
            return
        if self._http_loop is not asyncio.get_running_loop():
            raise RuntimeError("Inferway transport belongs to a different event loop")
        client = self._http_client
        self._http_client = self._http_loop = self._http_config = None
        await client.aclose()

    @asynccontextmanager
    async def _client_scope(self, key):
        if (self._http_client is not None and self._http_loop is asyncio.get_running_loop()
                and self._http_config == self._config(key)):
            yield self._http_client
        else:
            async with self._new_http_client() as client:
                yield client

    async def realize(self, context):
        if (not context.remote_processing_allowed
                or context.privacy_scope not in self.descriptor.allowed_privacy_scopes):
            raise ProviderError("Inferway dialogue is not authorized")
        api_key = self.secrets.get("INFERWAY_API_KEY")
        if not api_key:
            raise ProviderError("Inferway key is not configured")
        schema = _realization_schema(context)
        plan = context.dialogue_plan
        # Do not advertise a closing expressly forbidden by the same Core
        # contract on private owner dialogue. Reflection/clarification and
        # special surfaces retain their existing schema and validation.
        private_ordinary = (
            context.speaker_id == "PERSON_BK" and context.scene_visibility == "private"
            and not context.temporal_opportunity and not context._fiction_scene
            and not context._detail_section and not context._continuity_evidence
            and "SCHEDULED_REMINDER" not in context.reason_codes
        )
        reasons = set(plan.get("reason_codes") or [])
        direct_joke = (private_ordinary and plan.get("ask_followup") is False
                       and not plan.get("allow_reflective_question")
                       and "EXPLICIT_JOKE_REQUEST" in reasons
                       and plan.get("response_moves") == ["tell_requested_joke"])
        # Only the generated format example is specialized, not the profile,
        # evidence, literal dialogue, structural schema, or local validator.
        prompt = ProviderPrompt.from_context(context, task=(
            "AMORA REALIZATION CONTRACT\n" + realization_instruction(
                context, compact_support=True, joke_only_wire=direct_joke)
        ), compact_acir=True)
        messages = prompt.chat_messages()
        contract = None
        move_schema = schema["properties"]["moves"]
        move_fields = move_schema["items"]["properties"]
        # Keep the provider wire schema within the previously exercised
        # structural keywords. The Core checks every genuine question in the
        # delivered text, including invitations without punctuation and quotes.
        if private_ordinary and plan.get("ask_followup") is False and not plan.get("allow_reflective_question"):
            schema["properties"]["closing"]["enum"] = ["none", "statement"]
            contract = (
                "CONTRATO OBRIGATÓRIO DESTE TURNO — ZERO PERGUNTAS. "
                "Responda ao assunto diretamente com uma fala completa em português brasileiro, "
                "sem perguntas reais, retóricas, convites para responder ou pedidos de continuação "
                "em nenhuma parte da fala ou dos moves. Uma piada pode ter graça em formato de afirmação "
                "e punchline, sem transformar a fala em pergunta. Citações literais relevantes de outra "
                "pessoa continuam permitidas; não use uma citação para disfarçar uma pergunta própria. "
                "Termine com uma afirmação ou reação natural. Respeite exatamente a personalidade e "
                "as evidências do Core abaixo, sem inventar fatos."
            )
            if "EXPLICIT_JOKE_REQUEST" in reasons or "EXPLICIT_VENT_ONLY" in reasons:
                # A single complete speech move, never a second conversational
                # initiative. A literal quoted question is data, not a follow-up.
                move_schema["maxItems"] = 1
                schema["properties"]["closing"]["enum"] = ["statement"]
                contract += (
                    " PEDIDO EXPLÍCITO DE PIADA: conte somente a piada em formato de afirmação "
                    "com a graça no final; nenhum convite, explicação ou pergunta."
                    if "EXPLICIT_JOKE_REQUEST" in reasons else
                    " PEDIDO EXPLÍCITO DE DESABAFO: acolha o sentimento relatado, sem conselho, "
                    "solução, pergunta ou novo assunto."
                )
        elif (private_ordinary and plan.get("ask_followup") is True
                and plan.get("closing_mode") == "question"
                and "CLARIFICATION_REQUIRED" in (plan.get("reason_codes") or [])):
            schema["properties"]["closing"]["enum"] = ["question"]
            if "ask_followup" in (plan.get("response_moves") or []):
                # The one move can include a short declarative risk/gap
                # explanation followed by exactly one interrogative ending.
                # Local genuine_questions/full validation still applies.
                move_schema["maxItems"] = 1
                move_fields["kind"]["enum"] = ["ask_followup"]
            contract = (
                "CONTRATO OBRIGATÓRIO DESTE TURNO — UMA PERGUNTA NECESSÁRIA. "
                "Nomeie somente a lacuna concreta ou risco que o plano identifica. Faça uma única "
                "frase interrogativa pertinente, com um único ponto de interrogação no fim. "
                "Se faltarem dois dados da mesma decisão, reúna-os nessa mesma pergunta; "
                "não divida em várias perguntas nem adicione perguntas de assunto ou convites. "
                "Pode haver uma afirmação breve antes. closing=question. Não execute, não prometa "
                "executar, não escolha por BK e não invente informação. Preserve a personalidade abaixo."
            )
        if contract is not None:
            messages[0] = {**messages[0], "content": contract + "\n\n" + messages[0]["content"]}
        if direct_joke:
            # Reassert the plan next to generation, after the long data frame:
            # the generic conversational initiative must not leak into a joke.
            # No canned answer, stripping, or second call is introduced.
            messages[0]["content"] += (
                "\n\nREALIZAÇÃO FINAL DO CORE — PIADA PEDIDA: "
                "Crie uma piada curta, com premissa em afirmação e graça em afirmação. "
                "Se a ideia começar por uma adivinha interrogativa, transforme a premissa "
                "em afirmação antes de escrever. Termine exatamente na graça. "
                "Não peça reação nem acrescente convite, comentário ou explicação. "
                "Use um único move tell_requested_joke, closing=statement. "
                "Confira que sua fala não contém pergunta própria ou pedido de continuação; "
                "citação literal relevante não é pergunta própria. Entregue apenas o JSON."
            )
        payload = {
            "model": self.MODEL, "messages": messages,
            "stream": False, "temperature": 0.70, "top_p": 0.80,
            # Match the certified C5 wire request. Hidden reasoning must not
            # exhaust the bounded spoken JSON output before its closing frame.
            "reasoning_effort": "none",
            "max_tokens": _dialogue_token_budget(context),
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "amora_realization", "schema": schema,
            }},
        }
        ensure_payload(context, payload, descriptor=self.descriptor)
        log_payload_metrics("inferway", self.API_URL, payload, phase="realization")
        started = perf_counter()
        async with self._client_scope(api_key) as client:
            response = await client.post(self.API_URL,
                headers={"Authorization": f"Bearer {api_key}"}, json=payload)
        elapsed_ms = (perf_counter() - started) * 1000
        set_ms("provider_nonstream_http_ms", elapsed_ms)
        try:
            root = response.json()
        except ValueError:
            root = None
        error = root.get("error") if isinstance(root, dict) else None
        if response.status_code >= 400 or error:
            code = error.get("code") if isinstance(error, dict) else None
            if code == "content_policy_violation":
                raise terminal_realization_error("content_filter")
            mapped_status = {
                "context_length_exceeded": 400, "free_quota_exhausted": 429,
                "rate_limited": 429, "upstream_timeout": 504,
            }.get(code) if isinstance(code, str) else None
            raise ProviderError("Inferway dialogue request rejected",
                status_code=mapped_status or (response.status_code if response.status_code >= 400 else 502),
                retry_after=response.headers.get("retry-after"),
                diagnostics={"provider_error_category": "context_length_exceeded"}
                            if code == "context_length_exceeded" else None)
        try:
            choice = root["choices"][0]
            if root.get("model") != self.MODEL:
                raise ProviderError("Inferway response model did not match the pinned model")
            finish = choice.get("finish_reason")
            if finish == "content_filter":
                raise terminal_realization_error("content_filter")
            if finish == "length":
                raise terminal_realization_error("output_token_limit")
            if finish != "stop":
                raise terminal_realization_error("incomplete_output")
            result = json.loads(choice["message"]["content"])
            if not isinstance(result, dict):
                raise TypeError
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise ProviderError("Inferway returned invalid structured dialogue") from None
        usage = root.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        result["_usage"] = {
            "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
            "status_code": response.status_code, "latency_ms": elapsed_ms,
            "transport": "chat_completions", "instructions_separate": True,
        }
        return result
