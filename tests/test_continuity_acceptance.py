"""Acceptance regressions at the local Core and Web API boundaries."""
import json
from datetime import timedelta
from time import perf_counter

import pytest

from test_continuity_local import ADMIN, PREFIX, config, identifier, open_core, post
from test_continuity_web_advanced import Model, enabled, web


def campaign(client):
    root = f"{PREFIX}/campaigns/{identifier(601)}"
    actor, visitor, person, other = (identifier(i) for i in range(602, 606))
    post(client, f"{PREFIX}/campaigns", {"id": identifier(601), "title": "Estação",
         "characters": [{"id": id_, "name": name} for id_, name in (
             (actor, "Amora"), (visitor, "Bia"), (person, "Nara"), (other, "Iara"))]})
    return root, actor, visitor, person, other


def record(client, root, event, scene, text, subject, audience, *, kind="observation"):
    return post(client, f"{root}/evidence", {
        "id": identifier(event), "scene": scene, "text": text, "subject": subject,
        "audience": audience, "kind": kind, "share_with_provider": True,
    })


def recall(client, root, actor, query="O que você lembra?"):
    return post(client, f"{root}/characters/{actor}/recall", {
        "query": query, "provider": "inferway", "allow_processing": True,
    })


@pytest.mark.parametrize("act,positive", [
    ("Nara escondeu o broche sob ordens da dona.", False),
    ("Nara devolveu o broche sob coação.", False),
    ("Nara entregou o broche à dona.", True),
    ("Nara escondeu o broche para proteger a dona.", False),
    ("Nara restituiu o broche apenas após ser apanhada.", False),
    ("Nara reteve o broche em obediência à proprietária.", False),
    ("Nara devolveu o broche sob ameaça de expulsão.", False),
    ("Nara restituiu o broche mediante chantagem.", False),
    ("Nara devolveu o broche com medo de retaliação.", False),
    ("Por ordem da dona, Nara escondeu o broche.", False),
    ("Nara, pressionada por terceiros, devolveu o broche.", False),
    ("Nara devolveu o broche após ameaçarem a irmã dela.", False),
    ("Nara devolveu o broche a contragosto.", False),
    ("Nara reteve o broche no cumprimento da ordem.", False),
])
def test_recall_treats_context_as_evidence_and_not_motive(enabled, monkeypatch, act, positive):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, visitor, person, _ = campaign(client)
        first = record(client, root, 610, "ponte", "Nara encontrou o broche.", person, [actor, visitor])
        core.clock.advance(timedelta(minutes=1))
        second = record(client, root, 611, "salão", act, person, [actor])
        result = recall(client, root, actor)
        print(f"act recall: {act} -> {result['reply']} ({len(model.payloads)} simulated calls)")
        assert result["provider_selection"] == "not_needed"
        if positive:
            assert "confiança cautelosa" in result["reply"]
            assert result["sources"] == [first["id"], second["id"]]
        else:
            assert "confiança" not in result["reply"] and "sustentam dúvida" not in result["reply"]
            assert act in result["reply"]
            assert second["id"] in result["sources"]
        restricted = recall(client, root, visitor)
        assert "outra cena" in restricted["reply"]
        assert act not in json.dumps(restricted, ensure_ascii=False)
        assert model.payloads == []
        attitudes = client.get(f"{root}/characters/{actor}/inferred-attitudes", headers=ADMIN)
        assert attitudes.json() == []
    finally:
        client.close()
        core.close()


def test_vague_action_recall_uses_strong_and_recent_same_scene_across_core_and_web(enabled, monkeypatch):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, visitor, person, other = campaign(client)
        strong = record(client, root, 611, "oficina", "Nara ajustou a dobradiça.", person, [actor, visitor])
        core.clock.advance(timedelta(minutes=1))
        recent = record(client, root, 612, "oficina", "Nara fechou a janela.", person, [actor, visitor], kind="report")
        record(client, root, 613, "pátio", "Nara FONTE-PRIVADA.", person, [visitor])
        record(client, root, 614, "galeria", "Iara girou o painel.", other, [actor])
        question = "O que Nara fez na cena?"
        result = recall(client, root, actor, question)
        result_web = web(client, question, campaign=identifier(601), actor=actor, route="sync")
        print(f"vague recall: Core={result['reply']}; Web={result_web['state']}")
        assert result["sources"] == [strong["id"], recent["id"]]
        assert "ajustou a dobradiça" in result["reply"] and "fechou a janela" in result["reply"]
        assert "Relato" in result["reply"]
        assert "FONTE-PRIVADA" not in json.dumps(result, ensure_ascii=False)
        assert result_web["state"] == "fiction_local_recall"
        assert result_web["text"] == result["reply"] and result_web["sources"] == result["sources"]
        assert "Qual cena" in recall(client, root, visitor, question)["reply"]
        assert "Qual pessoa" in recall(client, root, actor, "O que aconteceu na cena?")["reply"]
        assert model.payloads == []
    finally:
        client.close()
        core.close()


def test_one_clue_route_measurement(enabled, monkeypatch):
    model = Model(monkeypatch)
    model.moves = [{"kind": "select_evidence", "text": '{"evidence":"invalid"}'}]
    core, client = open_core()
    try:
        root, actor, _, person, _ = campaign(client)
        record(client, root, 610, "ponte", "Nara encontrou o broche.", person, [actor])
        started = perf_counter()
        result = recall(client, root, actor)
        elapsed = (perf_counter() - started) * 1000
        print(f"one-clue: {len(model.payloads)} simulated HTTP calls, {elapsed:.2f} ms, {result['reply']}")
        assert "outra cena" in result["reply"]
        assert not model.payloads
        assert result["provider_selection"] == "not_needed"
    finally:
        client.close()
        core.close()
