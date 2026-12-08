"""Synthetic acceptance at the ordinary Web queue and legacy Discord ASGI boundary."""
import json
from uuid import UUID

import pytest

from amora.cognition.fiction_scene import RENDERED_REASON
from eval_memory_scenes import output, run_case, scene_beats


ECHO = "A caixa azul faz barulho quando cai no assoalho."
PREMISE = "Crie uma cena em que Amora e Iara entram no Arquivo de Vidro. Narre em primeira pessoa."


@pytest.mark.parametrize("third_person", [
    "Amora entro no Arquivo de Vidro e seguro a respiração ao ouvir um ruído no corredor.",
    "Ao chegar ao Arquivo de Vidro, Amora recolheu a bússola do chão e parou junto à janela.",
])
def test_legacy_fiction_rejects_external_amora_without_promoting_acked_output(third_person):
    def exercise(replay):
        opening = scene_beats("Arquivo de Vidro", "Iara", "um botão carmesim")
        opening[0] = (
            "Entro no Arquivo de Vidro e seguro a respiração. Iara aponta para o balcão e diz: "
            "“Amora chegou cedo.” Eu sigo pelo corredor com cuidado, para não pisar nos cacos."
        )
        opening[1] += "\n— Amora, a janela está aberta! — diz Iara."
        accepted = replay.call("start", PREMISE, "campaign", answer=opening)
        assert RENDERED_REASON in accepted["reply_metadata"]["cognitive_reason_codes"]
        assert "Iara aponta" in output(accepted) and "Amora chegou cedo." in output(accepted)

        bad = scene_beats("Arquivo de Vidro", "Iara", "um marcador rejeitado")
        bad[0] = third_person
        rejected = replay.call("rejected", "Continua.", "campaign", answer=bad)
        assert "botão carmesim" in json.dumps(rejected["provider_payloads"], ensure_ascii=False)
        assert RENDERED_REASON not in rejected["reply_metadata"].get("cognitive_reason_codes", [])
        assert third_person not in output(rejected)
        assert 1 <= len(rejected["provider_payloads"]) <= 2

        replay.index -= 1  # Reuse the message ID of the acknowledged inbound.
        duplicate = replay.call("duplicate", "Continua.", "campaign", ack=False)
        assert duplicate["provider_payloads"] == [] and output(duplicate) == output(rejected)
        assert RENDERED_REASON not in duplicate["reply_metadata"].get("cognitive_reason_codes", [])

        next_ = replay.call("next", "Continua.", "campaign")
        assert RENDERED_REASON not in next_["reply_metadata"].get("cognitive_reason_codes", [])
        assert "marcador rejeitado" not in json.dumps(next_["provider_payloads"], ensure_ascii=False)
        ordinary = replay.call("normal", "O que você sabe de verdade sobre mim?", "campaign")
        assert "marcador rejeitado" not in json.dumps(ordinary["provider_payloads"], ensure_ascii=False)
        assert replay.core.memory.store.count() == 0

    run_case(exercise)


def web_turn(replay, route, text, answer):
    if route == "stream":
        return replay.call("web", text, "web", web=True, answer=[answer])
    replay.transport.text = [answer]
    cursor = len(replay.transport.payloads)
    data = replay.post("/v1/web/utterance", {
        "text": text, "session_id": "web", "remote_processing_allowed": True, "test_mode": False,
    }, replay.admin).json()["reply_queued"]
    return {"reply": data.get("display_text") or data["text"], "reply_metadata": data["metadata"],
            "provider_payloads": replay.transport.payloads[cursor:]}


@pytest.mark.parametrize("route, answer", [
    ("stream", ECHO),
    ("sync", "A caixa AZUL faz  barulho quando cai no assoalho!"),
])
def test_ordinary_web_echo_abstains_before_queue_without_retry(route, answer):
    def exercise(replay):
        turn = web_turn(replay, route, ECHO, answer)
        assert output(turn) == "Não consegui formular uma resposta agora."
        metadata = turn["reply_metadata"]
        assert metadata["generation"]["reason_codes"] == ["REALIZATION_LITERAL_ECHO", "LOCAL_FALLBACK"]
        segments = replay.core.cognition.store.list_segments(UUID(metadata["cognitive_turn_id"]))
        assert [segment.speech_text for segment in segments] == [output(turn)]
        assert len(turn["provider_payloads"]) == 1

    run_case(exercise)


@pytest.mark.parametrize("input_,answer", [
    ("Oi!", "Oi!"),
    ("Repita literalmente esta frase por inteiro, incluindo este pedido.",
     "Repita literalmente esta frase por inteiro, incluindo este pedido."),
    (ECHO, f'Você disse: “{ECHO}” Imagino que o impacto surpreendeu.'),
    (f'Traduza para inglês: “{ECHO}”', f'“{ECHO}” em inglês é “The blue box makes noise when it hits the floor.”'),
    ("Guarde na memória: Iara pinta a caixa de azul.", "Guarde na memória: Iara pinta a caixa de azul."),
    (PREMISE, "Entro com Iara no Arquivo de Vidro."),
])
def test_ordinary_web_echo_check_preserves_other_contracts(input_, answer):
    def exercise(replay):
        turn = web_turn(replay, "stream", input_, answer)
        assert output(turn) == answer
        assert len(turn["provider_payloads"]) == 1

    run_case(exercise)
