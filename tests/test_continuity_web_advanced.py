"""Local Safari entry, model wire, and source authority with a disposable Core."""
import json
from datetime import timedelta

import httpx
import pytest

from amora.cognition.providers_inferway import InferwayCognitiveProvider
from test_continuity_local import ADMIN, MESSAGING, PREFIX, config, identifier, open_core, post, save_memory


@pytest.fixture
def enabled(config, monkeypatch):
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_WEB_V1", "1")
    monkeypatch.setenv("AMORA_CONTINUITY_PROVIDER_V1", "1")
    monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "offline-fixture")
    return config


class Model:
    def __init__(self, monkeypatch):
        self.payloads = []
        self.moves = []
        real = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs:
                            real(*args, **kwargs, transport=httpx.MockTransport(self.respond)))

    def respond(self, request):
        assert str(request.url) == InferwayCognitiveProvider.API_URL
        payload = json.loads(request.content)
        self.payloads.append(payload)
        return httpx.Response(200, json={
            "model": payload["model"], "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({
                "moves": self.moves, "closing": "statement",
            })}}],
        })

    def write(self, voice, text, *, inference=None):
        self.moves = [{"kind": "narrate_scene", "text": json.dumps({"voice": voice, "text": text})}]
        if inference:
            self.moves.append({"kind": "propose_inference", "text": json.dumps(inference)})

    def evidence(self):
        return json.loads(self.payloads[-1]["messages"][0]["content"].split("DATA ONLY\n", 1)[1])


def web(client, text, *, session="fixture-web", campaign=None, actor=None, route="stream"):
    data = {"text": text, "session_id": session, "remote_processing_allowed": True}
    if campaign:
        data.update(continuity_campaign=campaign, continuity_character=actor)
    suffix = "/stream" if route == "stream" else ""
    response = client.post("/v1/web/utterance" + suffix, headers=ADMIN, json=data)
    assert response.status_code == 200, response.text
    if suffix:
        completed, = [json.loads(frame.split("data: ", 1)[1]) for frame in response.text.split("\n\n")
                      if frame.startswith("event: completed")]
    else:
        completed = response.json()
        assert response.headers["cache-control"] == "no-store"
    assert completed["reply_queued"] is None
    return completed["continuity_reply"]


def test_web_natural_start_continue_and_pov_after_restart(enabled, monkeypatch):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        model.write("participant", "Eu escuto o corredor antes de avançar.")
        opening = web(client, "Crie uma cena em que Amora visita um arquivo com Lia.")
        assert opening["state"] == "fiction_draft"
        assert model.evidence()["voice"] == "participant"
        assert "visita um arquivo" not in model.payloads[-1]["messages"][0]["content"]
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()
    core, client = open_core()
    try:
        model.write("participant", "Eu seguro a lanterna junto ao portal.")
        assert web(client, "Continua.", session="outro")["state"] == "fiction_needs_scene"
        second = web(client, "Continua.")
        assert second["state"] == "fiction_draft" and second["campaign"] == opening["campaign"]
        assert model.evidence()["previous_drafts"] == [opening["text"]]
        model.write("participant", "Eu seguro a lanterna junto ao portal.")
        assert web(client, "Continua.")["state"] == "fiction_output_rejected"
        model.write("narrator", "A Amora abre a janela.")
        assert web(client, "Continua.")["state"] == "fiction_output_rejected"
        model.write("participant", "Eu observo. King corre e pega a chave.")
        assert web(client, "Continua.")["state"] == "fiction_output_rejected"
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()


def test_personal_vague_recall_is_local_and_avoids_confidential_facts(enabled, monkeypatch):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        save_memory(client, "Minha amiga Lia Vidral conserta relógios de papel.")
        save_memory(client, "MARCADOR-PRIVADO")
        monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", '["MARCADOR-PRIVADO"]')
        recalled = web(client, "E aquela pessoa?", session="nova", route="sync")
        assert recalled["state"] == "personal_local_recall"
        assert "Lia Vidral" in recalled["text"] and "MARCADOR-PRIVADO" not in recalled["text"]
        assert not model.payloads
        save_memory(client, "Minha amiga Lia Carvalho organiza a biblioteca.")
        reply = web(client, "E aquela pessoa?", session="outra")
        assert "mais de uma" in reply["text"] and "Vidral" not in reply["text"] and not model.payloads
        assert client.post("/v1/web/utterance", headers=MESSAGING,
                           json={"text": "O que você lembra?"}).status_code == 403
    finally:
        client.close()
        core.close()


def test_web_two_old_scenes_inference_retcon_and_character_secrecy(enabled, monkeypatch):
    model = Model(monkeypatch)
    campaign, amora, other, target, a, b, correction, king = (identifier(i) for i in range(81, 89))
    root = f"{PREFIX}/campaigns/{campaign}"
    core, client = open_core()
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Farol", "characters": [
            {"id": amora, "name": "Amora"}, {"id": other, "name": "Lia"},
            {"id": target, "name": "Lia"}, {"id": king, "name": "King", "human_only": True},
        ]})
        base = {"subject": target, "kind": "observation", "share_with_provider": True}
        post(client, f"{root}/evidence", dict(base, id=a, scene="porto", audience=[amora, other],
                                             text="Lia trazia o selo turquesa."))
        core.clock.advance(timedelta(days=1))
        post(client, f"{root}/evidence", dict(base, id=b, scene="torre", audience=[amora],
                                             effect="supports_trust", text="Lia protegeu a chave no portão."))
        # Crossing the former 256-row global window with observations that
        # this POV could never access does not evict either authorized clue.
        store = client.app.state.continuity_fiction.store
        from amora.continuity.models import Evidence
        for i in range(300):
            store.add(campaign, Evidence(
                id=identifier(500 + i), scene="outro-local", subject=target, kind="observation",
                text="Um detalhe fora da perspectiva da Amora.", audience=[other],
            ))
        core.clock.advance(timedelta(days=1))
    finally:
        client.close()
        core.close()
    core, client = open_core()
    try:
        core.clock.advance(timedelta(days=2))
        question = "O que você conclui agora? Faça a cena de reação."
        model.write("participant", "Eu fico em silêncio e considero o que testemunhei.",
                    inference={"target": target, "sources": [a, b]})
        draft = web(client, question, actor=amora, campaign=campaign)
        assert draft["inference"]["relationship"] == "confiança"
        assert draft["inference"]["sources"] == [a, b]
        assert {row["id"] for row in model.evidence()["evidence"]} == {a, b}
        assert len(json.dumps(model.payloads[-1]["messages"], ensure_ascii=False)) < 5000
        attitude_path = f"{root}/characters/{amora}/inferred-attitudes"
        assert client.get(attitude_path, headers=ADMIN).json() == []
        accepted = post(client, f"{root}/characters/{amora}/drafts/{draft['id']}/accept")
        assert accepted["relationship"] == "confiança"
        assert client.get(attitude_path, headers=ADMIN).json() == [accepted]
        model.write("participant", "Eu levo a ideia de cooperação para a próxima conversa.")
        informed = web(client, "E agora, como reage?", actor=amora, campaign=campaign)
        assert informed["state"] == "fiction_draft"
        assert model.evidence()["accepted_attitudes"] == [accepted]
        model.write("participant", "Eu fico em silêncio e considero o que testemunhei.",
                    inference={"target": target, "sources": [a, b]})
        proposed_with_missing = web(client, question, actor=other, campaign=campaign)
        assert proposed_with_missing["state"] == "fiction_output_rejected"
        assert b not in json.dumps(model.evidence())
        assert client.post(f"{root}/characters/{other}/open", headers=ADMIN, json={"ids": [b]}).status_code == 404

        post(client, f"{root}/evidence", dict(base, id=correction, scene="torre", audience=[amora],
            kind="correction", effect="undermines_trust", parents=[b], text="Lia abandonou a chave no portão."))
        assert client.get(attitude_path, headers=ADMIN).json() == []
        assert client.post(f"{root}/characters/{amora}/drafts/{draft['id']}/accept", headers=ADMIN).status_code == 409
        model.write("participant", "Eu recuo um passo antes de decidir.",
                    inference={"target": target, "sources": [a, correction]})
        revised = web(client, question, actor=amora, campaign=campaign)
        assert revised["inference"]["relationship"] == "dúvida"
        assert revised["inference"]["emotion"] == "cautela"
        assert not model.evidence()["previous_drafts"]
        assert not model.evidence()["accepted_attitudes"]
        assert client.get(f"{root}/characters/{amora}/decisions", headers=ADMIN).json() == []
        state = post(client, f"{root}/control", {"expected_revision": 0, "scene": "torre",
             "role": "character", "controlled": king})
        assert state["controlled"] == king
        assert client.get(attitude_path, headers=ADMIN).status_code == 404
        assert "chave" not in client.get(f"{root}/world", headers=ADMIN).text
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()


def test_compact_selector_refuses_fabricated_facts_even_with_valid_ids(enabled, monkeypatch):
    model = Model(monkeypatch)
    campaign, char, person, first, second = (identifier(i) for i in range(91, 96))
    root = f"{PREFIX}/campaigns/{campaign}"
    path = f"{root}/characters/{char}/recall"
    core, client = open_core()
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Farol", "characters": [
            {"id": char, "name": "Amora"}, {"id": person, "name": "Lia"},
        ]})
        for id_, scene, effect, text in ((first, "porto", "none", "Um selo foi encontrado."),
                                         (second, "ponte", "supports_trust", "Lia protegeu a chave.")):
            post(client, f"{root}/evidence", {"id": id_, "scene": scene, "subject": person, "audience": [char],
                 "kind": "report", "share_with_provider": True, "effect": effect, "text": text})
        payload = {"query": "O que você lembra?", "provider": "inferway", "allow_processing": True}
        model.moves = [{"kind": "select_evidence", "text": json.dumps(
            {"sources": [first], "claim": "A chave ficou na caixa de segurança."})}]
        pair = post(client, path, payload)
        assert pair["provider_selection"] == "not_needed"
        assert "confiança cautelosa" in pair["reply"]
        assert model.payloads == []
        assert first not in pair["reply"] and "Lia protegeu a chave" not in pair["reply"]
        assert pair["budget"]["tokens_estimated"] < 1200
        post(client, f"{root}/evidence", {"id": identifier(96), "scene": "ponte", "subject": person,
             "audience": [char], "kind": "withdrawal", "parents": [second], "share_with_provider": True,
             "text": "Relato retirado."})
        rejected = post(client, path, payload)
        assert "caixa" not in rejected["reply"] and "outra cena" in rejected["reply"]
        assert rejected["provider_selection"] == "not_needed"
        assert not model.payloads
        core.cognition._providers.pop("inferway")
        fallback = post(client, path, payload)
        assert fallback["reply"] == rejected["reply"] and fallback["provider_selection"] == "not_needed"
    finally:
        client.close()
        core.close()


def test_secrets_revoked_in_inspection_world_and_compact(enabled, monkeypatch):
    model = Model(monkeypatch)
    campaign, actor, other, world, secret, snapshot = (identifier(i) for i in range(101, 107))
    root = f"{PREFIX}/campaigns/{campaign}"
    core, client = open_core()
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Segredo",
            "characters": [{"id": actor, "name": "Amora"}, {"id": other, "name": "Lia"}]})
        post(client, f"{root}/control", {"expected_revision": 0, "scene": "arquivo", "role": "narrator"})
        common = {"scene": "arquivo", "subject": actor, "kind": "observation",
                  "share_with_provider": True}
        post(client, f"{root}/evidence", dict(common, id=world, audience=[], world_visible=True,
                                             text="O relógio parou."))
        post(client, f"{root}/evidence", dict(common, id=secret, audience=[actor],
                                             text="O objeto AZUL-FIXTURE estava no armário."))
        assert secret not in client.get(f"{root}/world", headers=ADMIN).text
        assert world in client.get(f"{root}/world", headers=ADMIN).text
        model.write("narrator", "A luz vacila no corredor.")
        scene = web(client, "Narre o ambiente.", campaign=campaign, actor=actor)
        assert scene["state"] == "fiction_draft"
        assert [row["id"] for row in model.evidence()["world_visible_to_narrator"]] == [world]
        assert not model.evidence()["evidence"] and "AZUL-FIXTURE" not in json.dumps(model.evidence())
        scope = f"{root}/characters/{actor}"
        snap = f"{scope}/compact/{snapshot}"
        assert client.put(snap, headers=ADMIN, json={"query": "O que você lembra?"}).status_code == 200
        monkeypatch.setenv("AMORA_CONFIDENTIAL_LITERALS_JSON", '["AZUL-FIXTURE"]')
        assert "AZUL-FIXTURE" not in client.get(f"{scope}/evidence", headers=ADMIN).text
        assert client.post(f"{scope}/open", headers=ADMIN, json={"ids": [secret]}).status_code == 404
        assert client.get(snap, headers=ADMIN).status_code == 404
        result = client.post(f"{root}/evidence", headers=ADMIN,
                             json=dict(common, id=identifier(107), audience=[actor], text="AZUL-FIXTURE"))
        assert result.status_code == 409 and "AZUL-FIXTURE" not in result.text
        assert client.get(f"{scope}/evidence", headers=MESSAGING).status_code == 403
    finally:
        client.close()
        core.close()


def test_v4_journal_migrates_audience_without_making_old_facts_world_visible(enabled):
    import sqlite3
    from amora.continuity.schema import MIGRATIONS

    campaign, actor, event = (identifier(i) for i in range(110, 113))
    with sqlite3.connect(enabled / "continuity-v1.sqlite3") as db:
        for version in range(1, 5):
            db.executescript(MIGRATIONS[version])
        db.execute("PRAGMA user_version=4")
        db.execute("INSERT INTO continuity_campaign VALUES (?,?,?)", (campaign, "Legado", "2026-11-01"))
        db.execute("INSERT INTO continuity_character VALUES (?,?,?,?)", (actor, campaign, "Amora", 0))
        db.execute("INSERT INTO continuity_event VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (
            campaign, event, "porto", actor, "observation", "A luz acendeu.", None,
            "2026-11-01T00:00:00+00:00", "2026-11-01T00:00:00+00:00",
            json.dumps([actor]), "[]", 0,
        ))
    core, client = open_core()
    try:
        path = f"{PREFIX}/campaigns/{campaign}/characters/{actor}/evidence"
        item, = client.get(path, headers=ADMIN).json()
        assert item["id"] == event and item["happened_at"] is None and not item["world_visible"]
        assert item["effect"] == "none" and not item["share_with_provider"]
    finally:
        client.close()
        core.close()


def test_new_portuguese_prose_drives_core_attitude_and_abstains_on_conflict(enabled, monkeypatch):
    exercise_causal_prose(monkeypatch)


def exercise_causal_prose(monkeypatch, *, storage=None):
    model = Model(monkeypatch)
    campaign, amora, visitor, target, first, next_, third, withdraw = (identifier(i) for i in range(231, 239))
    root = f"{PREFIX}/campaigns/{campaign}"
    core, client = open_core(storage=storage)
    prompt = "Como você reage ao que lembra?"
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Trilhos", "characters": [
            {"id": amora, "name": "Amora"}, {"id": visitor, "name": "Eva"}, {"id": target, "name": "Nara"},
        ]})
        common = {"subject": target, "kind": "observation", "share_with_provider": True}
        a = post(client, f"{root}/evidence", dict(common, id=first, scene="estufa", audience=[amora, visitor],
                 text="Na estufa, Nara encontrou um broche de cobre sob o vidro."))
        core.clock.advance(timedelta(days=3))
        b = post(client, f"{root}/evidence", dict(common, id=next_, scene="mercado", audience=[amora],
                 text="No mercado, Nara entregou o broche de cobre à dona."))
        for index in range(8):
            core.clock.advance(timedelta(hours=1))
            post(client, f"{root}/evidence", dict(common, id=identifier(260 + index),
                 subject=visitor, scene=f"corredor-{index}", audience=[amora],
                 text=f"A luz da passagem {index} ficou acesa."))
        assert a["effect"] == b["effect"] == "none"
        assert not prompt.casefold().count("broche") and not prompt.casefold().count("nara")
    finally:
        client.close()
        core.close()

    core, client = open_core(storage=storage)
    try:
        core.clock.advance(timedelta(days=4))
        model.write("participant", "Eu respiro fundo e recuo antes de avançar.")
        single = web(client, prompt, campaign=campaign, actor=visitor)
        assert single["state"] == "fiction_draft" and single["inference"] is None
        assert single["causal_status"] == "insufficient"
        assert {row["id"] for row in model.evidence()["evidence"]} == {first}
        model.write("participant", "Eu hesito um instante e ajusto o casaco.")
        double = web(client, prompt, campaign=campaign, actor=amora)
        assert len(model.moves) == 1 and "confiança" not in model.moves[0]["text"]
        assert double["causal_status"] == "supported"
        assert double["inference"]["relationship"] == "confiança"
        assert set(double["inference"]["sources"]) == {first, next_}
        assert double["text"].startswith("Eu hesito")
        attitude = post(client, f"{root}/characters/{amora}/drafts/{double['id']}/accept")
        assert attitude["relationship"] == "confiança"

        post(client, f"{root}/evidence", dict(common, id=third, scene="pátio", audience=[amora],
                 text="Nara escondeu o broche de cobre atrás da estátua."))
        model.write("participant", "Eu olho o chão por um instante e volto a respirar.")
        conflicting = web(client, prompt, campaign=campaign, actor=amora)
        assert conflicting["causal_status"] == "contradictory" and conflicting["inference"] is None
        assert client.get(f"{root}/characters/{amora}/inferred-attitudes", headers=ADMIN).json() == []
        assert client.post(f"{root}/characters/{amora}/drafts/{double['id']}/accept",
                           headers=ADMIN).status_code == 409
        model.moves = [{"kind": "select_evidence", "text": '{"evidence":"falso"}'}]
        calls = len(model.payloads)
        conflict = post(client, f"{root}/characters/{amora}/recall",
                        {"query": "O que você lembra?", "provider": "inferway", "allow_processing": True})
        assert "se contradizem" in conflict["reply"] and first not in conflict["reply"]
        assert len(model.payloads) == calls and conflict["provider_selection"] == "not_needed"

        post(client, f"{root}/evidence", dict(common, id=withdraw, kind="withdrawal", scene="mercado",
                 parents=[next_], audience=[amora], text="Retirada da afirmação anterior."))
        assert client.get(f"{root}/characters/{amora}/inferred-attitudes", headers=ADMIN).json() == []
        model.write("participant", "Eu presto atenção ao silêncio no pátio.")
        revised = web(client, prompt, campaign=campaign, actor=amora)
        assert revised["inference"]["relationship"] == "dúvida"
        assert set(revised["inference"]["sources"]) == {first, third}
        assert next_ not in json.dumps(model.evidence())
    finally:
        client.close()
        core.close()


@pytest.mark.parametrize("bad", [
    "Eu vejo a chave na caixa de segurança.",
    "Eu observo. Eva disse que a chave está no cofre.",
    "Eu sinto medo, porque Amora conta que conhecia o segredo.",
    "Eu vejo que Lia mentiu sobre a família.",
])
def test_semantic_boundary_rejects_material_fact_and_wrong_attribution(enabled, monkeypatch, bad):
    model = Model(monkeypatch)
    core, client = open_core()
    try:
        model.write("participant", bad)
        failure = web(client, "Crie uma cena em que Amora visita uma torre.")
        assert failure["state"] == "fiction_output_rejected"
        assert bad not in failure["text"]
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()


def test_scene_rejects_omniscience_and_preserves_natural_narration_without_echo(enabled, monkeypatch):
    model = Model(monkeypatch)
    campaign, actor, other = (identifier(i) for i in range(251, 254))
    root = f"{PREFIX}/campaigns/{campaign}"
    core, client = open_core()
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Estação", "characters": [
            {"id": actor, "name": "Amora"}, {"id": other, "name": "Lia"},
        ]})
        post(client, f"{root}/control", {"scene": "estação", "role": "narrator", "expected_revision": 0})
        model.write("narrator", "A luz vacila enquanto Lia esconde o que sente.")
        assert web(client, "Narre a chegada.", campaign=campaign, actor=actor)["state"] == "fiction_output_rejected"
        model.write("narrator", "A luz estreita vacila perto do alto batente.")
        seen = web(client, "Narre a chegada.", campaign=campaign, actor=actor)
        assert seen["state"] == "fiction_draft"
        model.write("narrator", "A luz estreita vacila perto do alto batente, quase apagando.")
        assert web(client, "Continua.", campaign=campaign, actor=actor)["state"] == "fiction_output_rejected"
        model.write("narrator", "O eco dos passos ressoa pelo corredor vazio.")
        latest = web(client, "Continua.", campaign=campaign, actor=actor)
        assert latest["state"] == "fiction_draft" and latest["text"].startswith("O eco")
        assert model.evidence()["previous_drafts"] == [seen["text"]]
        assert model.evidence()["evidence"] == []
        literal = json.loads(model.payloads[-1]["messages"][-1]["content"].split("\n", 1)[1])["literal_text"]
        assert literal == "Continua."
    finally:
        client.close()
        core.close()
