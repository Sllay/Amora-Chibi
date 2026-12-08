"""Acceptance regressions at the local Core and Web API boundaries."""
import json
from datetime import timedelta
from time import perf_counter

import pytest

from test_continuity_local import ADMIN, PREFIX, config, identifier, open_core, post
from test_continuity_web_advanced import Model, enabled, web


def campaign(client, campaign_id=601, *, person_name="Nara", other_name="Iara"):
    root = f"{PREFIX}/campaigns/{identifier(campaign_id)}"
    actor, visitor, person, other = (identifier(i) for i in range(602, 606))
    post(client, f"{PREFIX}/campaigns", {"id": identifier(campaign_id), "title": "Estação",
         "characters": [{"id": id_, "name": name} for id_, name in (
             (actor, "Amora"), (visitor, "Bia"), (person, person_name), (other, other_name))]})
    return root, actor, visitor, person, other


def record(client, root, event, scene, text, subject, audience, *, kind="observation", **fields):
    return post(client, f"{root}/evidence", {
        "id": identifier(event), "scene": scene, "text": text, "subject": subject,
        "audience": audience, "kind": kind, "share_with_provider": True, **fields,
    })


def recall(client, root, actor, query="O que você lembra?", **fields):
    return post(client, f"{root}/characters/{actor}/recall", {
        "query": query, "provider": "inferway", "allow_processing": True, **fields,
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


@pytest.mark.continuity_acceptance
@pytest.mark.parametrize("question", [
    "O que Nara fez na cena?",
    "Você lembra o que Nara fez na cena?",
    "E na oficina, o que a Nara fez?",
])
def test_action_paraphrases_recall_same_authorized_sources(enabled, monkeypatch, question):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, visitor, person, other = campaign(client)
        observed = record(client, root, 621, "oficina", "Nara regulou a dobradiça.", person, [actor])
        core.clock.advance(timedelta(minutes=1))
        reported = record(client, root, 622, "oficina", "Nara trancou a janela.", person, [actor], kind="report")
        record(client, root, 623, "pátio", "Nara FONTE-PRIVADA.", person, [visitor])
        record(client, root, 624, "galeria", "Iara girou o painel.", other, [actor])
        answer = recall(client, root, actor, question)
        web_answer = web(client, question, campaign=identifier(601), actor=actor, route="sync")
        print(f"{question} Core={answer['reply']} Web={web_answer['state']} calls={len(model.payloads)}")
        sources = [observed["id"], reported["id"]]
        assert answer.get("sources") == sources
        assert [row["kind"] for row in answer["catalog"]] == ["observation", "report"]
        assert answer["reply"].splitlines() == [
            "Observação na cena oficina: “Nara regulou a dobradiça.”",
            "Relato na cena oficina: “Nara trancou a janela.”",
        ]
        assert web_answer["state"] == "fiction_local_recall"
        assert web_answer["text"] == answer["reply"] and web_answer["sources"] == sources
        assert not model.payloads
    finally:
        client.close()
        core.close()


@pytest.mark.continuity_acceptance
@pytest.mark.parametrize("surface", ["core", "web"])
def test_threat_with_consequence_before_condition_leaves_attitude_open(enabled, monkeypatch, surface):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, _, iara, _ = campaign(client, person_name="Iara", other_name="Nara")
        found = record(client, root, 661, "escadaria", "Iara encontrou a pulseira.", iara, [actor])
        core.clock.advance(timedelta(minutes=1))
        returned = record(client, root, 662, "refúgio", "Iara devolveu a pulseira.", iara, [actor])
        core.clock.advance(timedelta(minutes=1))
        threat = record(client, root, 663, "refúgio",
                        "Iara foi ameaçada de expulsão caso não devolvesse a pulseira.", iara, [actor])

        if surface == "core":
            answer = recall(client, root, actor)
            assert answer["provider_selection"] == "not_needed"
            text = answer["reply"]
        else:
            answer = web(client, "O que você lembra?", campaign=identifier(601), actor=actor, route="sync")
            assert answer["state"] == "fiction_local_recall"
            text = answer["text"]

        assert "leitura em aberto" in text and "confiança" not in text
        assert returned["text"] in text and threat["text"] in text
        assert answer["sources"] == [found["id"], returned["id"], threat["id"]]
        assert model.payloads == []
    finally:
        client.close()
        core.close()


THREAT_FORMS = (
    "Nara foi ameaçada: se não devolvesse o broche, seria expulsa.",
    "Nara foi ameaçada de expulsão caso não devolvesse o broche.",
)


@pytest.mark.continuity_acceptance
@pytest.mark.parametrize("condition", ["correction", "withdrawal"])
@pytest.mark.parametrize("threat_text", THREAT_FORMS, ids=["condition-first", "consequence-first"])
def test_later_learned_threat_suspends_accepted_return_and_can_be_revised(enabled, monkeypatch, condition, threat_text):
    exercise_separate_threat(monkeypatch, condition, threat_text)


def exercise_separate_threat(monkeypatch, condition, threat_text, *, storage=None):
    model = Model(monkeypatch)
    core, client = open_core(storage=storage)
    try:
        root, actor, visitor, person, _ = campaign(client)
        first = record(client, root, 631, "ponte", "Nara encontrou o broche.", person, [actor, visitor])
        core.clock.advance(timedelta(minutes=1))
        returned = record(client, root, 632, "salão", "Nara devolveu o broche.", person, [actor])
        free = recall(client, root, actor)
        assert free["sources"] == [first["id"], returned["id"]] and "confiança cautelosa" in free["reply"]
        model.write("participant", "Eu respiro fundo por um instante.")
        proposal = web(client, "Como você reage ao que lembra?", campaign=identifier(601), actor=actor)
        accept = f"{root}/characters/{actor}/drafts/{proposal['id']}/accept"
        assert post(client, accept)["relationship"] == "confiança"
        core.clock.advance(timedelta(minutes=1))
        threat = record(client, root, 633, "salão", threat_text, person, [actor])
        calls = len(model.payloads)
        answer = recall(client, root, actor)
        restricted = recall(client, root, visitor)
        web_answer = web(client, "O que você lembra?", campaign=identifier(601), actor=actor, route="sync")
        web_restricted = web(client, "O que você lembra?", campaign=identifier(601), actor=visitor, route="sync")
        print(f"separate threat: {answer['reply']} sources={answer['sources']} Web={web_answer['state']}")
        assert "confiança" not in answer["reply"] and "Nara devolveu o broche." in answer["reply"]
        assert threat["text"] in answer["reply"] and "leitura em aberto" in answer["reply"]
        assert answer["sources"] == [first["id"], returned["id"], threat["id"]]
        as_of_return = recall(client, root, actor, before=returned["learned_at"])
        assert as_of_return["sources"] == free["sources"] and as_of_return["reply"] == free["reply"]
        assert web_answer["state"] == "fiction_local_recall" and web_answer["sources"] == answer["sources"]
        assert threat["text"] not in json.dumps(restricted, ensure_ascii=False)
        assert [row["id"] for row in restricted["catalog"]] == [first["id"]]
        assert web_restricted["sources"] == [] and "outra cena" in web_restricted["text"]
        assert len(model.payloads) == calls
        attitudes = f"{root}/characters/{actor}/inferred-attitudes"
        assert client.get(attitudes, headers=ADMIN).json() == []
        assert client.post(accept, headers=ADMIN).status_code == 409
        replacement = record(client, root, 634, "salão", "O registro não dizia respeito a Nara.",
                             person, [actor], kind=condition, parents=[threat["id"]])
        refreshed = recall(client, root, actor)
        assert refreshed["sources"] == free["sources"] and refreshed["reply"] == free["reply"]
        opened = post(client, f"{root}/characters/{actor}/open", {"ids": [returned["id"]]})
        assert opened[0]["id"] == returned["id"]
        assert client.post(f"{root}/characters/{actor}/open", headers=ADMIN,
                           json={"ids": [threat["id"]]}).status_code == 404
        assert replacement["parents"] == [threat["id"]]
    finally:
        client.close()
        core.close()


@pytest.mark.continuity_acceptance
@pytest.mark.parametrize("case,query,expected", [
    ("two-scenes", "Você lembra o que Nara fez na cena?", "Qual cena você quer retomar?"),
    ("homonyms", "E na oficina, o que a Nara fez?", "Qual pessoa você quer retomar?"),
    ("outside", "E no pátio, o que a Nara fez?", "Em qual cena devo procurar?"),
])
def test_action_clarification_matches_in_core_and_web(enabled, monkeypatch, case, query, expected):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, visitor, person, other = campaign(client, other_name="Nara" if case == "homonyms" else "Iara")
        record(client, root, 641, "oficina", "Nara regulou a dobradiça.", person, [actor])
        record(client, root, 642, "pátio", "Nara girou o painel.", person, [actor] if case == "two-scenes" else [visitor])
        if case == "homonyms":
            record(client, root, 643, "oficina", "Nara fechou a tampa.", other, [actor])
        answer = recall(client, root, actor, query)
        web_answer = web(client, query, campaign=identifier(601), actor=actor)
        assert answer["reply"] == web_answer["text"] == expected
        assert web_answer["state"] == "fiction_local_recall"
        assert answer["sources"] == web_answer["sources"] == []
        assert not model.payloads
    finally:
        client.close()
        core.close()


def test_threat_in_other_campaign_or_outside_audience_cannot_cancel_proof(enabled, monkeypatch):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        root, actor, visitor, person, _ = campaign(client)
        other_root, *_ = campaign(client, 608)
        first = record(client, root, 651, "ponte", "Nara encontrou o broche.", person, [actor, visitor])
        core.clock.advance(timedelta(minutes=1))
        returned = record(client, root, 652, "salão", "Nara devolveu o broche.", person, [actor])
        text = "Nara foi ameaçada: se não devolvesse o broche, seria expulsa."
        for dest, audience, id_ in ((other_root, [actor], 653), (root, [visitor], 654)):
            threat = record(client, dest, id_, "salão", text, person, audience)
            answer = recall(client, root, actor)
            assert answer["sources"] == [first["id"], returned["id"]]
            assert threat["id"] not in json.dumps(answer)
            assert "confiança cautelosa" in answer["reply"]
        assert not model.payloads
    finally:
        client.close()
        core.close()
