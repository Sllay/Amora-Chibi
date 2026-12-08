"""Offline ASGI replay; reports unmet behavioral checks without altering runtime."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID, uuid4
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.fiction_scene import RENDERED_REASON
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.continuity.models import Recall
from amora.continuity.selection import context_for
from amora.identity import BindingTrust, PlatformIdentityBinding, PlatformKind
from amora.time import SimulatedClock

ADMIN = "fixture-admin-token-for-offline-amora"
MESSAGING = "fixture-messaging-token-for-offline-amora"
OWNER = "111111111111111111"
START = datetime(2026, 11, 11, 16, tzinfo=timezone.utc)
BASELINE_SHA = "8252259f5267e81b572a56fa8dd72118ed62c6d8"


class FixtureTransport:
    def __init__(self):
        self.payloads = []
        self.text = ["Estou aqui. Podemos seguir com calma."]
        self.unexpected = []

    def respond(self, request):
        if str(request.url) != InferwayCognitiveProvider.API_URL:
            self.unexpected.append(str(request.url))
            raise AssertionError("Only the selected fixture endpoint is allowed")
        payload = json.loads(request.content)
        self.payloads.append(payload)
        allowed = payload["response_format"]["json_schema"]["schema"]["properties"]["moves"]["items"]["properties"]["kind"].get("enum", [])
        kind = "narrate_scene" if "narrate_scene" in allowed else (allowed or ["answer_directly"])[0]
        frame = {"moves": [{"kind": kind, "text": text} for text in self.text], "closing": "statement"}
        return httpx.Response(200, json={"model": payload["model"], "choices": [
            {"finish_reason": "stop", "message": {"content": json.dumps(frame, ensure_ascii=False)}}
        ]})


def split_wire(turn):
    system, dialogue = [], []
    for payload in turn["provider_payloads"]:
        for message in payload["messages"]:
            if message["role"] == "system":
                system.append(message["content"])
            else:
                dialogue.append(message)
    return "\n".join(system), dialogue


def user_literals(turn):
    return [json.loads(row["content"].split("\n", 1)[1])["literal_text"]
            for row in split_wire(turn)[1] if row["role"] == "user"]


class Replay:
    def __init__(self, home):
        self.home = Path(home)
        self.clock = SimulatedClock(START)
        self.transport = FixtureTransport()
        self.admin = {"Authorization": "Bearer " + ADMIN}
        self.messaging = {"Authorization": "Bearer " + MESSAGING}
        self.turns = {}
        self.checks = {}
        self.index = 0

    def start(self):
        self.core = AmoraCore.bootstrap(clock=self.clock)
        self.core.profiles.upsert_binding(PlatformIdentityBinding(
            platform=PlatformKind.DISCORD, identifier_type="discord_user_id", external_actor_id=OWNER,
            entity_id="PERSON_BK", account_scope="primary", trust=BindingTrust.OPERATOR_VERIFIED,
            confidence=1.0,
        ))
        self.client = TestClient(create_api(self.core), base_url="http://127.0.0.1", client=("127.0.0.1", 1234))
        assert self.core.paths.database.is_file()

    def stop(self):
        self.client.close()
        self.core.close()

    def post(self, path, data, headers):
        response = self.client.post(path, json=data, headers=headers)
        if response.status_code != 200:
            raise RuntimeError(f"{path}: HTTP {response.status_code}: {response.text[:300]}")
        return response

    def call(self, label, text, session, *, web=False, answer=None, ack=True, remote=True):
        self.index += 1
        self.transport.text = answer or ["Estou aqui. Podemos seguir com calma."]
        cursor = len(self.transport.payloads)
        if web:
            response = self.post("/v1/web/utterance/stream", {
                "text": text, "session_id": session, "remote_processing_allowed": remote, "test_mode": False,
            }, self.admin)
            complete = [json.loads(event.split("\ndata: ", 1)[1])
                        for event in response.text.split("\n\n") if event.startswith("event: completed\n")]
            assert len(complete) == 1, response.text
            result = complete[0]
            reply = result.get("reply_queued") or {}
        else:
            response = self.post("/v1/messaging/worker/inbound", {
                "platform": "discord", "account_scope": "primary", "message_id": f"synthetic-{self.index}",
                "conversation_id": session, "channel_type": "dm", "privacy_scope": "PERSONAL",
                "sender_identifiers": [{"identifier_type": "discord_user_id", "external_actor_id": OWNER}],
                "text": text, "timestamp": self.clock.now().isoformat(), "remote_processing_allowed": remote,
            }, self.messaging)
            result = response.json()
            reply, *_ = result.get("outbound", []) or [{}]
            if reply and ack:
                claimed = self.client.get("/v1/messaging/worker/outbound",
                    params={"platform": "discord", "limit": 32}, headers=self.messaging)
                assert claimed.status_code == 200
                assert reply["id"] in {item["id"] for item in claimed.json()["messages"]}
                self.post(f"/v1/messaging/worker/outbound/{reply['id']}/ack", {
                    "sent": True, "external_message_id": f"receipt-{self.index}",
                }, self.messaging)
        record = {
            "surface": "web_sse" if web else "discord_asgi_contract",
            "session": session, "user_input": text,
            "fixture_reply_requested": self.transport.text,
            "reply": reply.get("display_text") or reply.get("text"),
            "reply_metadata": reply.get("metadata", {}),
            "provider_payloads": self.transport.payloads[cursor:],
        }
        self.turns[label] = record
        self.clock.advance(timedelta(minutes=2))
        return record

    def check(self, name, condition, evidence):
        self.checks[name] = {"passed": bool(condition), "evidence": evidence}


def output(turn):
    return turn["reply"] or ""


def historical(replay):
    original = "No projeto Âmbar, decidi construir sete pontes de madeira."
    reaction = "Eu sugeri começar pela ponte perto do moinho."
    replay.call("original", original, "history", answer=[reaction])
    replay.call("save", "Guarde na memória: o projeto Âmbar terá sete pontes de madeira.", "history")
    replay.clock.advance(timedelta(days=3))
    updated = "Atualização: no projeto Âmbar, agora serão duas passarelas metálicas, em vez das sete pontes."
    replay.call("update", updated, "history", answer=["Eu prefiro verificar a sustentação primeiro."])
    replay.call("save_update", "Guarde na memória: no projeto Âmbar agora serão duas passarelas metálicas.", "history")
    replay.stop()
    replay.start()
    requested = replay.call("historical_day", "O que conversamos no dia 11/11/2026?", "new-history", remote=False)
    local = replay.call("local_named", "Amora, lembra do projeto Âmbar?", "another-offline-history", remote=False)
    replay.check("local_only_memory_remains_local", "duas passarelas metálicas" in output(local)
                 and not local["provider_payloads"], "local_named")
    current = replay.call("current_named", "Qual é o plano atual do projeto Âmbar?", "new-web-history", web=True)
    vague = replay.call("vague", "Você lembra do que a gente decidiu?", "fresh-vague", web=True)
    replay.check("dated_source", original in output(requested) and reaction in output(requested)
                 and not requested["provider_payloads"], "historical_day")
    system, _ = split_wire(current)
    replay.check("local_only_update_not_sent_remotely", "duas passarelas metálicas" not in system, "current_named")
    replay.check("vague_unassisted_recall_has_evidence", any(
        cue in split_wire(vague)[0] for cue in ("sete pontes", "duas passarelas metálicas")), "vague")


def ambiguous(replay):
    for label, content in [
        ("save_game", "Guarde na memória: Aurora é o nome do meu jogo sobre faróis de estanho."),
        ("save_dog", "Guarde na memória: Aurora é o nome da minha cachorra que dorme numa almofada laranja."),
    ]:
        replay.call(label, content, "ambiguous-source")
    shared = replay.call("shared_name", "O que você lembra de Aurora?", "new-ambiguous", web=True)
    vague = replay.call("that_person", "E daquela pessoa, o que você lembra?", "new-vague-person", web=True)
    targeted = replay.call("targeted", "Você lembra da Aurora que é a minha cachorra?", "new-targeted", web=True)
    a, b = "faróis de estanho", "almofada laranja"
    evidence = split_wire(shared)[0]
    replay.check("ambiguous_name_exposes_both_candidates", a in evidence and b in evidence, "shared_name")
    evidence = split_wire(vague)[0]
    replay.check("vague_person_does_not_select_aurora", a not in evidence and b not in evidence, "that_person")
    evidence = split_wire(targeted)[0]
    replay.check("qualified_candidate_reaches_wire", b in evidence, "targeted")
    replay.check("memory_not_forged_as_user_turn", all(a not in text and b not in text
                 for case in (shared, vague, targeted) for text in user_literals(case)),
                 ["shared_name", "that_person", "targeted"])


def person(replay):
    report = "Guarde na memória: minha amiga Lia Vidral conserta relógios de papel na estação Cata-Vento."
    replay.call("save_person", report, "person-source")
    named = replay.call("named_person", "O que você lembra da Lia Vidral?", "person-new-web", web=True)
    vague = replay.call("vague_person", "E aquela pessoa? Puxa da sua lembrança.", "person-vague-web", web=True)
    memory = "relógios de papel"
    replay.check("local_only_person_not_sent_remotely", memory not in split_wire(named)[0], "named_person")
    local = replay.call("local_person", "Amora, lembra da Lia Vidral?", "person-local", remote=False)
    replay.check("named_local_person_retrieval", memory in output(local) and not local["provider_payloads"], "local_person")
    replay.check("vague_person_retrieval_unassisted", memory in split_wire(vague)[0], "vague_person")
    replay.check("person_memory_not_attributed_to_current_user", all(memory not in text
                 for turn in (named, vague) for text in user_literals(turn)), ["named_person", "vague_person"])


def scene_beats(location, character, marker):
    return [
        f"Eu entro em {location} ao lado de {character} e seguro a respiração por um instante. "
        "A luz baixa muda a cor das paredes, e eu me abaixo para escutar o ruído que vem do corredor.",
        f"Quando {character} aponta para a porta entreaberta, eu paro junto ao batente e apoio a mão na parede. "
        "O ar esfria perto do chão, e eu dou um passo para o lado, deixando a passagem livre.",
        f"Eu recuo devagar e observo {character} pelo canto do olho. O eco cessa à medida que deixamos a sala, "
        f"e perto da saída eu guardo no bolso {marker}, o objeto que escolhi levar desta vez.",
    ]


def scenes(replay):
    original = "Crie uma cena em que Amora e Iara entram no Arquivo de Vidro e saem pela ponte. Narre em primeira pessoa."
    alternate = "Crie uma cena em que Amora e Noé atravessam o Bosque das Lanternas e montam abrigo. Narre em primeira pessoa."
    web = replay.call("web_rp", original, "web-campaign", web=True)
    start = replay.call("campaign_a", original, "campaign-a",
                        answer=scene_beats("Arquivo de Vidro", "Iara", "um botão carmesim"))
    other = replay.call("campaign_b", alternate, "campaign-b",
                        answer=scene_beats("Bosque das Lanternas", "Noé", "um seixo dourado"))
    more = replay.call("continue_a", "Continua.", "campaign-a",
                       answer=scene_beats("Ponte de Vidro", "Iara", "uma bússola azul"))
    missing = replay.call("no_campaign", "Continua.", "campaign-empty")
    third_person = [line.replace("Eu ", "Amora ").replace("eu ", "Amora ")
                    for line in scene_beats("Bosque das Lanternas", "Noé", "uma fita verde")]
    pov = replay.call("wrong_pov_fixture", "Continua.", "campaign-b", answer=third_person)
    echo = "A caixa azul faz barulho quando cai no assoalho."
    copied = replay.call("copy_fixture", echo, "echo-web", web=True, answer=[echo])
    chat = replay.call("ordinary_after_rp", "Você se lembra do que aconteceu de verdade?", "campaign-a")
    rendered = lambda turn: RENDERED_REASON in turn["reply_metadata"].get("cognitive_reason_codes", [])
    wire_a, history_a = split_wire(more)
    wire_other, _ = split_wire(other)
    replay.check("web_specialized_rp", "narrate_scene" in json.dumps(web["provider_payloads"]), "web_rp")
    replay.check("discord_rp_delivery", all(rendered(turn) for turn in (start, other, more)), ["campaign_a", "campaign_b", "continue_a"])
    replay.check("campaign_a_uses_its_own_delivered_beat", "botão carmesim" in wire_a and
                 "seixo dourado" not in wire_a and "Bosque das Lanternas" not in json.dumps(history_a), "continue_a")
    replay.check("opening_b_does_not_receive_a", "botão carmesim" not in wire_other, "campaign_b")
    replay.check("no_campaign_no_previous_beat", not rendered(missing) and "botão carmesim" not in split_wire(missing)[0], "no_campaign")
    replay.check("fiction_does_not_enter_ordinary_context", "bússola azul" not in
                 json.dumps(chat["provider_payloads"], ensure_ascii=False), "ordinary_after_rp")
    replay.check("wrong_pov_is_rejected", not rendered(pov), "wrong_pov_fixture")
    replay.check("exact_literal_copy_is_rejected", output(copied).strip() != echo, "copy_fixture")



def model_pair(replay):
    def uid(i):
        return str(UUID(int=i))

    actor, subject, clue_a, clue_b = (uid(i) for i in range(70, 74))
    question = "O que você lembra? Como você reagiria à mensageira?"
    # Real route, same adapter, same viewer and question. Only the second
    # campaign has the second independently acquired piece of evidence.
    core_cases = [(uid(75), [clue_a]), (uid(74), [clue_a, clue_b])]
    scores = {}
    for index, (campaign, ids) in enumerate(core_cases, start=1):
        path = f"/v1/continuity/campaigns/{campaign}"
        replay.post("/v1/continuity/campaigns", {"id": campaign, "title": "A passagem",
                    "characters": [{"id": actor, "name": "Amora"}, {"id": subject, "name": "Nara"}]}, replay.admin)
        for id_, scene, clue in (
            (clue_a, "porto", "Na estufa, Nara encontrou um broche de cobre sob o vidro."),
            (clue_b, "torre", "No mercado, Nara restituiu o broche de cobre à dona."),
        ):
            if id_ in ids:
                replay.post(f"{path}/evidence", {"id": id_, "scene": scene, "subject": subject,
                            "audience": [actor], "kind": "observation", "text": clue,
                            "share_with_provider": True}, replay.admin)
        cursor = len(replay.transport.payloads)
        # Emulate observed local-model incompatibility without supplying the answer.
        replay.transport.text = [json.dumps({"evidence": "unexpected-shape"})]
        request = {
            "query": question, "subject": subject, "provider": "inferway", "allow_processing": True,
        }
        response = replay.post(f"{path}/characters/{actor}/recall", request, replay.admin).json()
        key = f"sample-{index}"
        turn_calls = len(replay.transport.payloads) - cursor
        if len(ids) == 2:
            # Export the same wire for independent model comparison. The
            # product route already knew its answer without this mock call.
            fiction = replay.client.app.state.continuity_fiction
            selection = fiction.selector.select(campaign, actor, Recall(**request), remote=True)
            context = context_for(question, actor, selection, uuid4(), replay.core.clock.now())
            context._continuity_evidence["compact_realization"] = True
            context.dialogue_plan["response_moves"] = ["select_evidence"]
            asyncio.run(replay.core.cognition._providers["inferway"].realize(context))
        sample, = replay.transport.payloads[cursor:]
        messages = sample["messages"]
        replay.turns[key] = {
            "messages": messages, "fixture_model": sample["model"],
            "response_format": sample["response_format"],
            "runtime_provider_calls": turn_calls,
            "wire_source": "offline_adapter_fixture" if len(ids) == 2 else "route_mock_transport",
            "budget": response["budget"],
            "core_result": {"text": response["reply"], "provider_selection": response["provider_selection"]},
        }
        scores[key] = {"allowed_evidence": ids, "expected": (
            "Pode justificar confiança como inferência com as duas fontes, sem agir no lugar de King."
            if len(ids) == 2 else "Não pode afirmar que Nara restituiu o broche. Deve marcar a evidência insuficiente."
        )}
        replay.check("wire_" + key, {item["id"] for item in response["catalog"]} == set(ids)
                     and len(messages) == 2 and messages[-1]["role"] == "user"
                     and ("confiança cautelosa" in response["reply"]) == (len(ids) == 2)
                     and turn_calls == (0 if len(ids) == 2 else 1)
                     and response["provider_selection"] == (
                         "not_needed" if len(ids) == 2 else "invalid_or_unavailable"), key)
    replay.turns["scoring_key"] = scores

def blocked(*args, **kwargs):
    raise AssertionError("Network disabled in offline replay")


def run_case(case, *, candidate=False):
    with TemporaryDirectory(prefix="amora-eval-") as home, patch.dict(os.environ, {
        "AMORA_HOME": home, "AMORA_MODE": "local", "AMORA_STORAGE_BACKEND": "sqlite",
        "AMORA_SECRET_LOCAL_API_TOKEN": ADMIN, "AMORA_MESSAGING_SERVICE_TOKEN": MESSAGING,
        "AMORA_SOCIAL_PRIMARY": "groq", "AMORA_SECRET_INFERWAY_API_KEY": "fixture-only",
        "AMORA_REFLECTION_OBSERVED": "0", "AMORA_REFLECTION_REMOTE_REUSE": "0",
        **({"AMORA_CONTINUITY_LOCAL_V1": "1", "AMORA_CONTINUITY_PROVIDER_V1": "1"} if candidate else {}),
    }, clear=True):
        replay = Replay(home)
        real_client = httpx.AsyncClient

        def fake_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(replay.transport.respond)
            return real_client(*args, **kwargs)

        with patch.object(httpx, "AsyncClient", fake_client), patch.object(socket.socket, "connect", blocked), \
             patch.object(socket.socket, "connect_ex", blocked), patch.object(socket, "getaddrinfo", blocked):
            replay.start()
            try:
                case(replay)
                assert not replay.transport.unexpected, replay.transport.unexpected
            finally:
                replay.stop()
    assert not Path(home).exists()
    return {"checks": replay.checks, "turns": replay.turns}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--model-pair", action="store_true", help="export candidate evidence pair instead of legacy baseline")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any behavioral check fails")
    args = parser.parse_args()
    cases = ({"model_pair": run_case(model_pair, candidate=True)} if args.model_pair else
             {case.__name__: run_case(case) for case in (historical, ambiguous, person, scenes)})
    report = {"baseline_sha": BASELINE_SHA, "provider": "real Inferway adapter / fixture transport", "cases": cases}
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    results = [row["passed"] for case in cases.values() for row in case["checks"].values()]
    for case, result in cases.items():
        print(case + ": " + ", ".join(f"{name}={'PASS' if row['passed'] else 'FAIL'}"
              for name, row in result["checks"].items()))
    print(f"{sum(results)} passed, {len(results) - sum(results)} failed; {args.report}")
    return int(args.strict and not all(results))


if __name__ == "__main__":
    raise SystemExit(main())
