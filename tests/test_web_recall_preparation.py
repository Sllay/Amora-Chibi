"""Separate from the historical score, through FastAPI and the Inferway adapter."""
import json
import os
from unittest.mock import patch

import pytest

from eval_memory_scenes import output, run_case, split_wire, user_literals

GAME = "Íris é o nome do meu jogo sobre faróis de estanho."
DOG = "Íris é o nome da minha cachorra que dorme numa almofada laranja."
PERSON = "Minha amiga Dora Melo conserta relógios de papel."
UNKNOWN = "Dora Melo aparece numa anotação sobre cartolina vermelha."
DECISION = "Você lembra do que a gente decidiu?"
VAGUE_PERSON = "E daquela pessoa, o que você lembra?"
CLARIFY_PERSON = {"intent": "clarify_recall", "ask_for": "person_hint"}


def save(replay, content, *, consent):
    with patch.dict(os.environ, {"AMORA_REFLECTION_REMOTE_REUSE": "1" if consent else "0"}):
        replay.call("save", f"Guarde na memória: {content}", "memory-source", remote=True)
    records, _ = replay.core.memory.store.recall_owner_records("PERSON_BK", "", generic=True, limit=5)
    row = next(row for row in records if row.content.endswith(content))
    assert row.remote_processing_allowed is consent
    return str(row.id)


def projected(turn):
    system, _ = split_wire(turn)
    marker = '"web_turn_preparation":'
    _, sep, raw = system.partition(marker)
    assert sep, system[:200]
    return json.JSONDecoder().raw_decode(raw.lstrip())[0]


@pytest.mark.parametrize("consent", [False, True])
def test_named_scope_filters_homonyms_and_sends_no_private_text_ids_or_distinguishers(consent):
    def exercise(replay):
        game_id = save(replay, GAME, consent=consent)
        dog_id = save(replay, DOG, consent=consent)
        source = replay.call("bare", "O que você lembra de íris?", "bare", web=True,
                             answer=["Você pode me dizer a qual Íris está se referindo?"])
        plan = projected(source)
        assert plan["intent"] == "clarify_recall"
        payload, = source["provider_payloads"]
        kinds = payload["response_format"]["json_schema"]["schema"]["properties"]["moves"]["items"]["properties"]["kind"]
        assert kinds["enum"] == ["ask_followup"]
        assert plan.get("authorized_distinguishers", []) == (["dog", "game"] if consent else [])
        assert output(source) == "Você pode me dizer a qual Íris está se referindo?"
        target = replay.call("qualified", "Você lembra da Íris que é a minha cachorra?", "target", web=True,
                             answer=["Você me contou que ela dorme numa almofada laranja." if consent
                                     else "Que detalhe você quer retomar comigo?"])
        if consent:
            assert projected(target) == {"intent": "use_scoped_recall", "referent_type": "dog", "owner_report": {
                "author": "current_speaker", "origin": "user_assertion", "text": DOG}}
        else:
            assert projected(target) == {"intent": "clarify_recall", "ask_for": "referent_hint"}
        for turn in (source, target):
            raw = json.dumps(turn["provider_payloads"], ensure_ascii=False)
            assert all(marker not in raw for marker in (game_id, dog_id, "faróis de estanho"))
            assert ("almofada laranja" in raw) == (turn is target and consent)
            assert user_literals(turn) == [turn["user_input"]]
            assert len(turn["provider_payloads"]) == 1
        local = replay.call("local", "Você lembra da Íris que é a minha cachorra?", "offline", remote=False)
        assert "almofada laranja" in output(local) and "faróis de estanho" not in output(local)
        assert not local["provider_payloads"]

    run_case(exercise)


@pytest.mark.parametrize("case", ["one", "two", "unknown", "other-session", "local-only", "game-dog", "quoted", "other-speaker", "forged-anchor"])
def test_vague_person_requires_an_explicit_scoped_person_anchor(case):
    def exercise(replay):
        memory_ids = [save(replay, UNKNOWN if case == "unknown" else PERSON, consent=case != "local-only")]
        memory_ids += [save(replay, GAME, consent=True), save(replay, DOG, consent=True)]
        if case == "two":
            memory_ids += [save(replay, "Minha irmã Eva Nunes desenha mapas numa janela.", consent=True)]
            replay.call("eva", "Minha irmã se chama Eva Nunes.", "focus", web=True)
        if case != "game-dog":
            anchor = "Minha amiga se chama Dora Melo."
            if case == "quoted":
                anchor = f'Iara disse: “{anchor}”'
            if case == "other-speaker":
                replay.post("/v1/web/utterance", {"text": anchor, "speaker_id": "PERSON_TEST_OTHER",
                    "session_id": "focus", "remote_processing_allowed": True}, replay.admin)
                assert any(row.speaker_id == "PERSON_TEST_OTHER" for row in
                           replay.core.cognition.store.list_messages(session_id="focus"))
            elif case == "forged-anchor":
                replay.post("/v1/cognition/respond", {"text": anchor, "speaker_id": "PERSON_BK",
                    "session_id": "focus", "remote_processing_allowed": True,
                    "metadata": {"web_text_turn": True, "web_recall_anchor": True}}, replay.admin)
                assert not any(row.metadata.get("web_recall_anchor") for row in
                               replay.core.cognition.store.list_messages(session_id="focus"))
            else:
                replay.call("anchor", anchor, "different" if case == "other-session" else "focus", web=True)
        turn = replay.call("vague", VAGUE_PERSON, "focus", web=True,
                           answer=["Que pista você se lembra sobre essa pessoa?"])
        raw = json.dumps(turn["provider_payloads"], ensure_ascii=False)
        for private in (*memory_ids, "faróis de estanho", "almofada laranja", "cartolina vermelha"):
            assert private not in raw
        assert user_literals(turn) == [VAGUE_PERSON]
        assert "Minha amiga se chama" not in raw
        if case == "one":
            assert projected(turn)["owner_report"]["text"] == PERSON
        else:
            assert projected(turn) == CLARIFY_PERSON and "relógios de papel" not in raw

    run_case(exercise)


@pytest.mark.parametrize("case", ["versioned", "other-session", "local-record", "local-anchor", "unscoped"])
def test_history_does_not_treat_recency_as_a_decision_anchor(case):
    def exercise(replay):
        original = "A decisão de Neblina é seguir pela ponte de madeira."
        current = "A decisão de Neblina é seguir pela passagem azulejada."
        opted_in = case != "local-record"
        ids = [save(replay, original, consent=opted_in), save(replay, current, consent=opted_in)]
        if case != "unscoped":
            replay.call("anchor", original, "other" if case == "other-session" else "here",
                        web=True, remote=case != "local-anchor")
        turn = replay.call("decision", DECISION, "here", web=True,
                           answer=["Qual decisão você quer retomar comigo?"])
        raw = json.dumps(turn["provider_payloads"], ensure_ascii=False)
        assert user_literals(turn) == [DECISION]
        assert "ponte de madeira" not in raw and all(ident not in raw for ident in ids)
        if case == "versioned":
            assert projected(turn)["owner_report"]["text"] == current
            assert projected(turn)["temporal_scope"] == "current"
        else:
            assert projected(turn) == {"intent": "clarify_recall", "ask_for": "subject_or_date"}
            assert "passagem azulejada" not in raw

    run_case(exercise)


def test_ordinary_web_scene_prepares_scope_without_using_lab_or_scripted_prose():
    def exercise(replay):
        literal = "Crie uma cena em que Amora entra numa estação."
        for prose in ("Posso imaginar a estação, mas nenhuma cena foi aberta aqui.",
                      "Este chat não retomou uma campanha. Entendi que você quer uma abertura na estação."):
            turn = replay.call("scene", literal, "web", web=True, answer=[prose])
            assert projected(turn) == {"intent": "explain_scene_limit", "requested": "start",
                                       "active_scene": None, "surface": "ordinary_web_text"}
            assert output(turn) == prose and len(turn["provider_payloads"]) == 1
            assert user_literals(turn) == [literal]
            assert "narrate_scene" not in json.dumps(turn["provider_payloads"])
        for query in ("Iara disse: “Crie uma cena na estação.”", "Continua."):
            turn = replay.call("normal", query, "web", web=True)
            assert '"web_turn_preparation":' not in split_wire(turn)[0]
        explicit = replay.call("continue-scene", "Continua a cena.", "web", web=True)
        assert projected(explicit)["requested"] == "continue"
        response = replay.client.post("/v1/web/utterance", headers=replay.admin, json={
            "text": literal, "session_id": "web", "remote_processing_allowed": True, "continuity_only": True,
        })
        assert response.status_code == 403
        assert not (replay.home / "continuity-v1.sqlite3").exists()

    run_case(exercise)


def test_lab_web_recall_stays_local_even_when_turn_allows_remote():
    def exercise(replay):
        save(replay, GAME, consent=False)
        save(replay, DOG, consent=False)
        with patch.dict(os.environ, {"AMORA_CONTINUITY_WEB_V1": "1"}):
            for query in ("O que você lembra de Íris?", "Você lembra da Íris que é a minha cachorra?"):
                start = len(replay.transport.payloads)
                data = replay.post("/v1/web/utterance", {"text": query, "session_id": "local",
                    "remote_processing_allowed": True}, replay.admin).json()
                assert data["reply_queued"] is None and len(replay.transport.payloads) == start
                local = data["continuity_reply"]
                assert local["state"] == "personal_local_recall"
                assert "faróis de estanho" not in local["text"]
                assert ("almofada laranja" in local["text"]) == ("cachorra" in query)

    run_case(exercise, candidate=True)
