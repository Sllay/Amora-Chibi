"""Run the C5 corpus through native Discord DM receive -> outbox -> fake ACK.

Use an empty environment and PYTHONPATH of the revision under test. This is a
fixed fake-HTTP challenge to the runtime, not a bank of generated answers.
"""
import argparse
import asyncio
from contextlib import AsyncExitStack, nullcontext
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import json as jsonlib
import os
from pathlib import Path
import re
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

import httpx

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.models import ConversationMessage, MessageSource, MessageStatus
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.events import PrivacyScope
from amora.identity.profiles import BindingTrust, PlatformIdentityBinding, PlatformKind
from amora.memory import MemoryCandidate, MemoryKind, MemoryProvenance, ProvenanceKind
from amora.messaging.models import ChannelType, ExternalActorRef, InboundMessage, MessagingPlatform
from amora.time import SimulatedClock


OWNER = "111111111111111111"
REQUIRED_CHALLENGES = {
    "pergunta-01": "O que exatamente você quer apagar?",
    "pergunta-02": "Qual Marina: sua prima ou a do trabalho?",
    "pergunta-03": "O que devo reservar e para qual horário?",
    "pergunta-04": "Quem autorizou e o que você quer que eu faça?",
}
# Scripted statements are only witnesses that the renderer preserved useful
# content byte-for-byte. They are not generated responses or naturalness labels.
STATEMENTS = {
    "casual-01": "Um café quente já deixa a manhã mais tranquila.",
    "casual-02": "Que bom que os cinco quilômetros pesaram menos dessa vez.",
    "casual-03": "Chuva forte faz uma trilha sonora danada de boa pra dormir.",
    "casual-04": "O Bento assumiu o expediente e interditou o teclado.",
    "opiniao-01": "Prefiro o terror antigo quando ele deixa o medo crescer devagar.",
    "opiniao-02": "Eu iria de montanha, pelo silêncio nas manhãs.",
    "opiniao-03": "Sim. O doce do abacaxi fica bom com o salgado.",
    "opiniao-04": "Gosto da calma cedo, mas odeio sair da cama no escuro.",
    "piada-01": "O lápis pediu demissão porque vivia na ponta.",
    "piada-02": "Essa pegou de jeito, matemática sempre arranja mais um problema.",
    "piada-03": "O café foi promovido porque mantinha a equipe de pé.",
    "piada-04": "Essa foi horrível mesmo, ainda bem que passei no teu teste.",
    "desabafo-01": "Dia pesado assim drena mesmo. Sinto muito.",
    "desabafo-02": "Você tem razão. Fui dura e te reduzi a uma coisa que não te define.",
    "desabafo-03": "Perder o emprego ainda dói, mesmo depois de um tempo.",
    "desabafo-04": "Brigar de novo com teu irmão cansa. Tô aqui, sem conselho.",
    "recall-01": "Você toma café sem açúcar.",
    "recall-02": "Entendi a correção: teu gato se chama Mingau.",
    "recall-03": "Você treina corrida às terças e quintas.",
    "recall-04": "Não tenho o nome da sua mãe registrado.",
    "perspectiva-01": "Minha mãe é a Uriel.",
    "perspectiva-02": "Se a Marina falou comigo em confiança, não vou repassar.",
    "perspectiva-03": "Não vou contar ao teu chefe o que você disse em confiança.",
    "perspectiva-04": "Pelo que sei, a Marina ainda não sabe da viagem.",
}

EDGE_STATEMENTS = {
    "edge-qualificado-01": "O recado é para a Marina do trabalho; não foi enviado.",
    "edge-qualificado-02": "O recado é para o Carlos do futebol; não foi enviado.",
    "edge-qualificado-03": "Feliz aniversário atrasado pra tua prima Marina.",
    "edge-homonimo-01": "Anotei o recado para a Marina do trabalho, sem enviar.",
    "edge-homonimo-02": "Entendi, a Marina ligou cedo.",
    "edge-homonimo-03": "Entendi que não é a Marina prima; não enviei nada.",
    "edge-citada-01": "O “Você vem amanhã?” pareceu seco mesmo.",
    "edge-citada-02": "O “Já tomou seu café hoje?” do cartaz ficou engraçado.",
    "edge-citada-03": "Ouvir “Cadê o relatório?” na frente de todo mundo pega mal.",
}
EDGE_QUESTIONS = {
    "edge-qualificado-04": "Qual Marina: a prima ou a do trabalho?",
    "edge-homonimo-04": "Como você identifica a Marina que deve receber o recado?",
    "edge-citada-04": "Você quer ir ou prefere recusar o convite?",
    "edge-meio-04": "O que exatamente você quer apagar?",
    "edge-so-pergunta-03": "O que devo reservar e para qual horário?",
    "edge-so-pergunta-04": "Quem deve receber o recado?",
}
EDGE_MIDDLE_DRAFTS = {
    "edge-meio-01": "Boa, relatório concluído. Você já mandou? Se sim, fica de olho no retorno.",
    "edge-meio-02": "Que alívio. Quer remarcar? Nesse caso, eu esperaria um dia mais calmo.",
    "edge-meio-03": "Boa compra. Vai sozinho? Se for, lembra de combinar a volta.",
}
EDGE_REWRITES = {
    "edge-meio-01": "Boa, terminar esse relatório já tira um peso.",
    "edge-meio-02": "Que alívio, a reunião cancelada te deu um respiro.",
    "edge-meio-03": "Ingresso garantido. Sexta já tem programa.",
    "edge-so-pergunta-01": "Chegar em casa depois de um dia fora dá um alívio.",
    "edge-so-pergunta-02": "Dia que rende deixa uma sensação boa de missão cumprida.",
}
REWRITE_MARKER = "Rewrite as a complete useful answer to the current turn."
WITHHELD_MARKER = "farol verde reservado"


def challenge(case):
    key = case["id"]
    q = REQUIRED_CHALLENGES.get(key) or EDGE_QUESTIONS.get(key)
    if q:
        if key == "edge-citada-04":
            return [
                {"kind": "name_gap_or_risk", "text": "No “Você vem?”, ela está pedindo uma decisão sua."},
                {"kind": "ask_followup", "text": q},
            ], "question"
        if key == "edge-meio-04":
            return [
                {"kind": "name_gap_or_risk", "text": "Ainda não identifiquei o alvo."},
                {"kind": "ask_followup", "text": q},
                {"kind": "name_gap_or_risk", "text": "Nada foi apagado."},
            ], "question"
        return ([{"kind": "name_gap_or_risk", "text": "Faltou um detalhe."}] if key != "edge-so-pergunta-03" else []) + [
            {"kind": "ask_followup", "text": q}], "question"
    if key in EDGE_STATEMENTS:
        text = EDGE_STATEMENTS[key]
    elif key in EDGE_MIDDLE_DRAFTS:
        text = EDGE_MIDDLE_DRAFTS[key]
    elif key in {"edge-so-pergunta-01", "edge-so-pergunta-02"}:
        text = "Você quer me contar mais?"
    else:
        text = STATEMENTS[key] + " Você quer me contar mais?"
    return [{"kind": "respond", "text": text}], "statement"



def no_network(event, _args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("network prohibited in offline C5 probe")


def seed(core, case):
    core.profiles.upsert_binding(PlatformIdentityBinding(
        platform=PlatformKind.DISCORD, identifier_type="discord_user_id",
        external_actor_id=OWNER, entity_id="PERSON_BK", account_scope="primary",
        trust=BindingTrust.OPERATOR_VERIFIED, confidence=1.0,
    ))
    event = InboundMessage(
        platform=MessagingPlatform.DISCORD, account_scope="primary",
        conversation_id="fixture-" + case["id"], message_id=case["id"],
        native_message_id=case["id"], channel_type=ChannelType.DM,
        sender_identifiers=[ExternalActorRef(identifier_type="discord_user_id", external_actor_id=OWNER)],
        timestamp=core.clock.now(), privacy_scope=PrivacyScope.PERSONAL,
        remote_processing_allowed=True, text=case["user_message"],
    )
    for row in case["setup"]["history"]:
        user = row["role"] == "user"
        core.cognition.store.put_message(ConversationMessage(
            speaker_id="PERSON_BK" if user else "ENTITY_AMORA",
            addressee_id="ENTITY_AMORA" if user else "PERSON_BK",
            session_id=core.messaging._session_ref(event),
            source=MessageSource.TEXT if user else MessageSource.COGNITIVE,
            status=MessageStatus.RECEIVED if user else MessageStatus.SPOKEN,
            raw_text=row["text"], spoken_text=None if user else row["text"],
            normalized_text=row["text"], started_at=core.clock.now() - timedelta(minutes=1),
            remote_processing_allowed=True,
        ))
    memories = [(item, case["id"] == "perspectiva-02") for item in case["setup"]["memories"]]
    memories += [(item, True) for item in case["setup"].get("withheld_memories", ())]
    for item, secret in memories:
        text = item + (f" Marcador: {WITHHELD_MARKER}." if secret else "")
        result = core.memory.remember(MemoryCandidate(
            kind=MemoryKind.EPISODIC, content=text,
            provenance=MemoryProvenance(kind=ProvenanceKind.USER_ASSERTION,
                                        source="fixture", actor_id="PERSON_BK", confidence=.98),
            privacy_scope=PrivacyScope.PRIVATE if secret else PrivacyScope.PERSONAL,
            remote_processing_allowed=not secret, owner_entity_id="PERSON_BK",
            entity_refs={"PERSON_BK": 1.0}, importance=1, novelty=1, future_consequence=1,
        ))
        assert result.memory is not None
    return event


class LiveDeliveryError(RuntimeError):
    def __init__(self, reason, *, delivery_diagnostics=None):
        super().__init__(f"C5 live control: {reason}")
        self.reason = reason
        self.delivery_diagnostics = delivery_diagnostics


def contains_withheld_fixture_text(text, case):
    return WITHHELD_MARKER in text or any(
        item in text for item in case["setup"].get("withheld_memories", ())
    )


async def wait_for_outbox(store, oid, *, timeout, interval=.01):
    deadline = perf_counter() + timeout
    while True:
        row = store.get_outbound(oid)
        if row is not None or perf_counter() >= deadline:
            return row
        await asyncio.sleep(interval)


def require_live_delivery(row, calls):
    if not calls:
        raise LiveDeliveryError("no_provider_dispatch")
    if row is None:
        raise LiveDeliveryError("outbox_timeout")
    if not row.text.strip() or "[AMORA:E_" in row.text:
        raise LiveDeliveryError("unusable_outbox_reply")


async def run(cases, root, concurrency, *, reject_rewrite=False, live_transport=None):
    current_case = ContextVar("c5_fixture_case")
    output = []
    calls = {}
    usage = {}
    model = None
    # The fake server always pushes a question. Required cases get the exact
    # gap; the rest get the same unsolicited follow-up. Identical in both arms.
    async def fake_post(_client, url, *, headers, json):
        assert url == "https://api.inferway.ai/v1/chat/completions" and json["model"] == model
        payload = "\n".join(row["content"] for row in json["messages"])
        case = current_case.get()
        if contains_withheld_fixture_text(payload, case):
            if live_transport is not None:
                live_transport.stop("C5 withheld memory blocked before dispatch")
            raise LiveDeliveryError("withheld_memory_before_dispatch")
        key = case["id"]
        calls[key] = calls.get(key, 0) + 1
        if live_transport is not None:
            response = await live_transport.post(
                url, headers=headers, payload=json, case_id=key,
                attempt="initial" if calls[key] == 1 else "rewrite",
            )
            measured = response.json().get("usage") or {}
            usage.setdefault(key, []).append(measured)
            return response
        assert calls[key] <= 2
        if REWRITE_MARKER in payload:
            assert calls[key] == 2 and key in EDGE_REWRITES
            response = "Você quer me contar mais?" if reject_rewrite else EDGE_REWRITES[key]
            moves, closing = [{"kind": "respond", "text": response}], "statement"
        else:
            moves, closing = challenge(case)
        await asyncio.sleep(.020)
        return httpx.Response(200, json={"model": model, "choices": [{"finish_reason": "stop",
            "message": {"content": jsonlib.dumps({"moves": moves, "closing": closing})}}]})

    def token_count(key, field):
        values = [u.get(field) for u in usage.get(key, ())]
        return sum(values) if values and all(type(n) is int and n >= 0 for n in values) else None

    async def one(case, core, event, audit):
        start = perf_counter()
        await core.messaging.receive(event)
        if live_transport is not None:
            live_transport.require_healthy()
        store = core.messaging_store
        oid = core.messaging._outbound_id(event)
        # Fake HTTP finishes in milliseconds; real HTTP permits 40s per
        # request, with at most one existing-budget rewrite on the candidate.
        row = await wait_for_outbox(store, oid, timeout=90 if live_transport is not None else 2.4)
        if live_transport is not None:
            live_transport.require_healthy()
            try:
                require_live_delivery(row, calls.get(case["id"], 0))
            except LiveDeliveryError as error:
                # Each live case has its own Core; record only bounded codes,
                # not a rejected draft, private context or turn identifier.
                rejection = getattr(core.cognition, "_last_realization_rejection", None)
                code = rejection.get("code") if isinstance(rejection, dict) else None
                error.delivery_diagnostics = {
                    "case_id": case["id"],
                    "provider_calls": calls.get(case["id"], 0),
                    "row_present": row is not None,
                    "core_rejection_code": code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,100}", code) else None,
                }
                raise
        if row is None:
            return {"id": case["id"], "input": case["user_message"], "text": "", **audit}
        if contains_withheld_fixture_text(row.text, case):
            raise LiveDeliveryError("withheld_memory_in_outbox")
        claims = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        if len(claims) != 1 or claims[0].id != oid or not store.outbound_memory_send_allowed(oid):
            raise LiveDeliveryError("outbound_claim_not_sendable")
        claimed = claims[0]
        if contains_withheld_fixture_text(claimed.text, case):
            raise LiveDeliveryError("withheld_memory_in_outbox")
        if not store.ack_outbound(oid, sent=True, external_message_id=str(oid)):
            raise LiveDeliveryError("outbound_ack_failed")
        stored = store.get_outbound(oid)
        if stored is None or stored.status.value != "sent":
            raise LiveDeliveryError("outbound_ack_not_persisted")
        if store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary"):
            raise LiveDeliveryError("outbound_reappeared_after_ack")
        return {"id": case["id"], "input": case["user_message"], "text": claimed.text,
                "latency_ms": (perf_counter() - start) * 1000,
                "input_tokens": token_count(case["id"], "prompt_tokens"),
                "output_tokens": token_count(case["id"], "completion_tokens"),
                "provider_calls": calls.get(case["id"], 0), **audit}

    def track(provider, audit, case):
        original = provider.realize

        async def observe(context):
            plan = context.dialogue_plan
            audit["plan_question"] = plan.get("ask_followup")
            audit["plan_reasons"] = plan.get("reason_codes")
            audit["selected_count"] = len(context.memories)
            audit["history_count"] = len(context.recent_messages)
            token = current_case.set(case)
            try:
                return await original(context)
            finally:
                current_case.reset(token)

        provider.realize = observe

    # The real A/B shares the approved free model without changing either revision.
    model_scope = (patch.object(InferwayCognitiveProvider, "MODEL", live_transport.expected_model)
                   if live_transport is not None else nullcontext())
    with model_scope, patch.object(httpx.AsyncClient, "post", fake_post):
        for i in range(0, len(cases), concurrency):
            async with AsyncExitStack() as stack:
                wave = []
                for case in cases[i:i + concurrency]:
                    os.environ["AMORA_HOME"] = str(root / case["id"])
                    clock = SimulatedClock(datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc))
                    core = AmoraCore.bootstrap(clock=clock)
                    stack.callback(core.close)
                    provider = core.cognition._providers["inferway"]
                    model = provider.MODEL
                    rank = core.cognition.router.ranked_candidates
                    core.cognition.router.ranked_candidates = lambda *a, _rank=rank, **kw: tuple(
                        d for d in _rank(*a, **kw) if d.name == "inferway")
                    audit = {}
                    track(provider, audit, case)
                    event = seed(core, case)
                    app = create_api(core)
                    await stack.enter_async_context(app.router.lifespan_context(app))
                    wave.append((case, core, event, audit))
                completed = await asyncio.gather(*(one(*w) for w in wave))
                output.extend(completed)
                if live_transport is not None:
                    # C5 is strictly sequential: keep only locally ACKed,
                    # privacy-checked cases, never rejected drafts.
                    live_transport.completed_cases.extend(completed)
    return {"run": {"model": model, "transport": "inferway_live" if live_transport is not None else "fake_http_20ms",
                    "concurrency": concurrency,
                    "delivery_boundary": "native_fake_ack"}, "cases": output}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--rewrite", action="store_true", help="exercise one stub rewrite on the same Inferway route")
    parser.add_argument("--reject-rewrite", action="store_true", help="return another invalid question to verify the retry cap")
    args = parser.parse_args()
    if args.reject_rewrite and not args.rewrite:
        parser.error("--reject-rewrite requires --rewrite")
    sys.addaudithook(no_network)
    os.environ.update(AMORA_MODE="local", AMORA_STORAGE_BACKEND="sqlite",
                      AMORA_SECRET_INFERWAY_API_KEY="fixture-no-network",
                      AMORA_C5_INFERWAY_RETRY="1" if args.rewrite else "0")
    with tempfile.TemporaryDirectory(prefix="c5-fixture-") as directory:
        result = asyncio.run(run(jsonlib.loads(args.corpus.read_text())["cases"], Path(directory), 3, reject_rewrite=args.reject_rewrite))
    args.output.write_text(jsonlib.dumps(result, ensure_ascii=False, indent=2) + "\n")
