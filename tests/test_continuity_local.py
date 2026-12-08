from datetime import datetime, timezone
import sqlite3
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore
from amora.time import SimulatedClock


PREFIX = "/v1/continuity"
ADMIN = {"Authorization": "Bearer continuity-fixture-admin-token-123"}
MESSAGING = {"Authorization": "Bearer continuity-fixture-worker-token-123"}
CLOCK = datetime(2026, 12, 1, tzinfo=timezone.utc)


def identifier(number):
    return str(UUID(int=number))


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    monkeypatch.setenv("AMORA_MODE", "local")
    monkeypatch.setenv("AMORA_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("AMORA_SECRET_LOCAL_API_TOKEN", ADMIN["Authorization"].split()[-1])
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", MESSAGING["Authorization"].split()[-1])
    monkeypatch.delenv("AMORA_CONTINUITY_LOCAL_V1", raising=False)
    return tmp_path


def open_core(*, storage=None):
    core = AmoraCore.bootstrap(clock=SimulatedClock(CLOCK), storage=storage)
    return core, TestClient(create_api(core), client=("127.0.0.1", 1234))


def post(client, path, payload=None):
    result = client.post(path, json=payload, headers=ADMIN)
    assert result.status_code == 200, result.text
    return result.json()


def save_memory(client, text):
    data = post(client, "/v1/memory/remember", {
        "kind": "episodic", "owner_entity_id": "PERSON_BK", "content": text,
        "privacy_scope": "PERSONAL", "remote_processing_allowed": False,
        "provenance": {"kind": "user_assertion", "source": "fixture"},
        "importance": 1, "novelty": 1, "future_consequence": 1, "goal_relevance": 1,
    })
    return data["memory"]["id"]


def test_local_ingestion_authority_and_revisions(config, monkeypatch):
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    a, b, actor, other = (identifier(i) for i in range(1, 5))
    try:
        payload = {"title": "Arquivo", "characters": [{"id": actor, "name": "Nina"}, {"id": other, "name": "Nina"}]}
        assert client.post(f"{PREFIX}/campaigns", headers=MESSAGING, json=dict(payload, id=a)).status_code == 403
        assert post(client, f"{PREFIX}/campaigns", dict(payload, id=a))["created"]
        assert not post(client, f"{PREFIX}/campaigns", dict(payload, id=a))["created"]
        post(client, f"{PREFIX}/campaigns", dict(payload, id=b))
        url = f"{PREFIX}/campaigns/{a}/evidence"
        evidence = {"id": identifier(5), "scene": "entrada", "kind": "observation",
                    "subject": actor, "text": "A porta estava aberta.", "audience": [actor]}
        observed = post(client, url, evidence)
        assert observed["happened_at"] is None and observed["learned_at"] == observed["stored_at"]
        assert post(client, url, evidence) == observed
        expanded = dict(evidence, id=identifier(6), kind="relationship", parents=[observed["id"]],
                        audience=[actor, other])
        assert client.post(url, headers=ADMIN, json=expanded).status_code == 409
        assert client.post(f"{PREFIX}/campaigns/{b}/evidence", headers=ADMIN,
                           json=dict(expanded, audience=[actor])).status_code == 409
        inferred = post(client, url, dict(expanded, audience=[actor]))
        post(client, url, dict(evidence, id=identifier(7), kind="question", text="Será?"))
        correction = post(client, url, dict(evidence, id=identifier(8), kind="correction",
                                             parents=[observed["id"]], text="Era uma janela."))
        view = f"{PREFIX}/campaigns/{a}/characters/{actor}/evidence"
        assert [item["id"] for item in client.get(view, headers=ADMIN).json()] == [correction["id"]]
        assert client.get(view.replace(actor, other), headers=ADMIN).json() == []
        assert client.get(f"{PREFIX}/campaigns/{b}/characters/{actor}/evidence", headers=ADMIN).json() == []
        assert inferred["id"] != correction["id"]
        post(client, url, dict(evidence, id=identifier(9), kind="withdrawal", parents=[correction["id"]]))
        assert client.get(view, headers=ADMIN).json() == []
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()


def test_rebuild_resume_copy_and_off(config, monkeypatch, tmp_path):
    core, client = open_core()
    canonical_path = core.paths.database
    try:
        assert client.get(f"{PREFIX}/legacy/{identifier(1)}", headers=ADMIN).status_code == 404
        ids = {save_memory(client, "Lia abriu a ponte."), save_memory(client, "Íris chegou ao farol.")}
        assert not (config / "continuity-v1.sqlite3").exists()
    finally:
        client.close()
        core.close()

    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    try:
        first = post(client, f"{PREFIX}/legacy/rebuild?limit=1")
        assert first["processed"] == 1 and first["next"] in ids
        pending = next(iter(ids - {first["next"]}))
        assert not client.get(f"{PREFIX}/legacy/{pending}", headers=ADMIN).json()["indexed"]
    finally:
        client.close()
        core.close()

    restored = tmp_path / "restored"
    restored.mkdir()
    monkeypatch.setenv("AMORA_HOME", str(restored))
    for name in (canonical_path.relative_to(config), "continuity-v1.sqlite3"):
        (restored / name).parent.mkdir(parents=True, exist_ok=True)
        src, dest = sqlite3.connect(config / name), sqlite3.connect(restored / name)
        try:
            src.backup(dest)
        finally:
            src.close()
            dest.close()
    core, client = open_core()
    try:
        assert post(client, f"{PREFIX}/legacy/rebuild?limit=1&after={first['next']}")["next"] is None
        for _ in range(2):
            assert post(client, f"{PREFIX}/legacy/rebuild")["processed"] == 2
        for id_ in ids:
            item = client.get(f"{PREFIX}/legacy/{id_}", headers=ADMIN).json()
            assert item["indexed"] and item["memory_id"] == id_ and item["happened_at"] is None
        forgotten = post(client, f"/v1/memory/{pending}/forget?factor=0")
        assert 0 < forgotten["retrievability"] < 1
        assert not client.get(f"{PREFIX}/legacy/{pending}", headers=ADMIN).json()["indexed"]
        assert core.memory.archive(pending)
        assert client.get(f"{PREFIX}/legacy/{pending}", headers=ADMIN).status_code == 404
        assert post(client, f"{PREFIX}/legacy/rebuild")["processed"] == 2
    finally:
        client.close()
        core.close()


def test_recall_uses_real_provider_wire_and_limited_open(config, monkeypatch):
    import json
    import re
    import httpx
    from amora.cognition.providers_inferway import InferwayCognitiveProvider

    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    monkeypatch.setenv("AMORA_SECRET_INFERWAY_API_KEY", "synthetic-provider-only")
    captured = []
    campaign, actor, other, first, second, local = (identifier(i) for i in range(11, 17))

    def handler(request):
        assert str(request.url) == InferwayCognitiveProvider.API_URL
        payload = json.loads(request.content)
        captured.append(payload)
        return httpx.Response(200, json={"model": payload["model"], "choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps({
                "moves": [{"kind": "select_evidence", "text": json.dumps({"sources": [first, second]})}],
                "closing": "statement",
            })},
        }]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *args, **kwargs:
                        real(*args, **kwargs, transport=httpx.MockTransport(handler)))
    core, client = open_core()
    try:
        root = f"{PREFIX}/campaigns/{campaign}"
        path = f"{root}/characters/{actor}"
        post(client, f"{PREFIX}/campaigns", {
            "id": campaign, "title": "Luz", "characters": [{"id": actor, "name": "Lia"}, {"id": other, "name": "Lia"}],
        })
        common = {"subject": actor, "audience": [actor], "kind": "observation", "share_with_provider": True}
        for id_, scene, text in ((first, "rua", "Farol dourado aceso."), (second, "praça", "Porta metálica fechada.")):
            post(client, f"{root}/evidence", dict(common, id=id_, scene=scene, text=text))
        post(client, f"{root}/evidence", dict(common, id=local, scene="corredor",
                                             text="SINAL_LOCAL", share_with_provider=False))
        query = "O que você lembra?"
        local_result = post(client, f"{path}/recall", {"query": query})
        assert {row["id"] for row in local_result["catalog"]} == {first, second, local}
        assert local_result["reply"] is None
        assert post(client, f"{path}/recall", {"query": "Lia?"})["state"] == "ambiguous_subject"
        assert [row["id"] for row in post(client, f"{path}/open", {"ids": [second, first]})] == [second, first]
        assert client.post(f"{root}/characters/{other}/open", headers=ADMIN, json={"ids": [first]}).status_code == 404
        request = {"query": query, "provider": "inferway", "allow_processing": True}
        assert client.post(f"{path}/recall", headers=ADMIN, json=request).status_code == 403
        assert not captured
        monkeypatch.setenv("AMORA_CONTINUITY_PROVIDER_V1", "1")
        result = post(client, f"{path}/recall", request)
        assert {row["id"] for row in result["catalog"]} == {first, second}
        assert all(id_ not in result["reply"] for id_ in (first, second))
        assert "outra cena" in result["reply"]
        assert result["budget"]["tokens_estimated"] <= 8000
        assert result["provider_selection"] == "not_needed"
        assert not captured
        # Inspect the adapter wire offline. The actual recall route has no use
        # for a provider proposal when it already needs another scene.
        import asyncio
        from uuid import uuid4
        from amora.continuity.models import Recall
        from amora.continuity.selection import context_for

        selection = client.app.state.continuity_fiction.selector.select(
            campaign, actor, Recall(**request), remote=True,
        )
        context = context_for(query, actor, selection, uuid4(), core.clock.now())
        context._continuity_evidence["compact_realization"] = True
        context.dialogue_plan["response_moves"] = ["select_evidence"]
        asyncio.run(core.cognition._providers["inferway"].realize(context))
        messages = captured[0]["messages"]
        assert [item["role"] for item in messages] == ["system", "user"]
        assert "SINAL_LOCAL" not in json.dumps(messages)
        assert "AMORA CORE EVIDENCE" in messages[0]["content"]
        assert all(re.search(id_, messages[0]["content"]) for id_ in (first, second))
        assert json.loads(messages[1]["content"].split("\n", 1)[1])["literal_text"] == query
    finally:
        client.close()
        core.close()


def test_campaign_controls_two_source_decision_and_retcon_after_restart(config, monkeypatch):
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    campaign, amora, other, king, courier, clue_a, clue_b, retcon = (identifier(i) for i in range(20, 28))
    path = f"{PREFIX}/campaigns/{campaign}"
    other_path = f"{PREFIX}/campaigns/{identifier(34)}"
    roster = [{"id": who, "name": name} for who, name in
              ((amora, "Amora"), (other, "Iara"), (king, "King"), (courier, "Iara"))]
    roster[2]["human_only"] = True
    try:
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Vigília", "characters": roster})
        post(client, f"{PREFIX}/campaigns", {"id": identifier(34), "title": "Vigília", "characters": roster})
        state = post(client, f"{path}/control", {
            "expected_revision": 0, "scene": "porto", "role": "character", "controlled": king, "paused": True,
        })
        post(client, f"{path}/act", {
            "id": identifier(35), "kind": "report", "scene": "porto", "subject": king, "audience": [king, amora],
            "text": "Eu bato na porta do cais.",
        })
        wrong_actor = client.post(f"{path}/act", headers=ADMIN, json={
            "id": identifier(36), "kind": "report", "scene": "porto", "subject": amora, "audience": [amora],
            "text": "Eu decido pelo King.",
        })
        assert wrong_actor.status_code == 409
        post(client, f"{path}/evidence", {
            "id": clue_a, "kind": "observation", "scene": "porto", "subject": courier, "audience": [amora, other, king],
            "text": "A mensageira carrega o selo turquesa da guarda.",
        })
        state = post(client, f"{path}/control", {
            "expected_revision": state["revision"], "scene": "torre", "role": "narrator", "paused": True,
        })
        post(client, f"{path}/evidence", {
            "id": clue_b, "kind": "report", "scene": "torre", "subject": courier, "audience": [amora, king],
            "text": "A mensageira anunciou que abriu o portão lunar.",
        })
        world = client.get(f"{path}/world", headers=ADMIN).json()
        assert world["world"] == []
        world_id = identifier(37)
        post(client, f"{path}/evidence", {
            "id": world_id, "kind": "observation", "scene": "torre", "subject": courier, "audience": [],
            "text": "Começou a chover na praça.", "world_visible": True,
        })
        assert {row["id"] for row in client.get(f"{path}/world", headers=ADMIN).json()["world"]} == {world_id}
        for no, character in enumerate((amora, other, king), start=28):
            post(client, f"{path}/rules", {
                "id": identifier(no), "character": character, "target": courier,
                "clues": ["selo turquesa", "portão lunar"], "decision": "Confiar à mensageira a cópia do mapa",
                "emotion": "alívio", "relationship": "confiança",
            })
        post(client, f"{path}/rules", {
            "id": identifier(31), "character": amora, "target": courier,
            "clues": ["selo turquesa", "portão fechado"], "decision": "Guardar o mapa e enviar uma mensageira diferente",
            "emotion": "cautela", "relationship": "dúvida",
        })
        assert client.post(f"{path}/advance", headers=ADMIN,
                           json={"id": identifier(32), "expected_revision": state["revision"]}).status_code == 409
        state = post(client, f"{path}/control", {
            "expected_revision": state["revision"], "scene": "refúgio", "role": "narrator", "paused": False,
        })
    finally:
        client.close()
        core.close()

    core, client = open_core()
    try:
        for who, expected in ((amora, {clue_a, clue_b}), (other, {clue_a})):
            result = post(client, f"{path}/characters/{who}/recall", {"query": "O que você lembra?"})
            assert {row["id"] for row in result["catalog"]} & {clue_a, clue_b} == expected
        assert post(client, f"{other_path}/characters/{amora}/recall",
                    {"query": "O que você lembra?"})["catalog"] == []
        step = {"id": identifier(32), "expected_revision": state["revision"], "count": 3}
        result = post(client, f"{path}/advance", step)
        decision, = result["decisions"]
        assert decision["character"] == amora and decision["kind"] == "inference"
        assert set(decision["evidence_ids"]) == {clue_a, clue_b}
        assert post(client, f"{path}/advance", step) == result
        assert client.get(f"{path}/characters/{other}/decisions", headers=ADMIN).json() == []
        assert client.get(f"{path}/characters/{king}/decisions", headers=ADMIN).json() == []
        post(client, f"{path}/evidence", {
            "id": retcon, "kind": "correction", "scene": "torre", "subject": courier, "audience": [amora, king],
            "text": "A mensageira encontrou o portão fechado.", "parents": [clue_b],
        })
        assert post(client, f"{path}/advance", step)["decisions"] == []
        assert client.get(f"{path}/characters/{amora}/decisions", headers=ADMIN).json() == []
        new_step = {"id": identifier(33), "expected_revision": result["state"]["revision"], "count": 3}
        revised, = post(client, f"{path}/advance", new_step)["decisions"]
        assert revised["relationship"] == "dúvida" and revised["emotion"] == "cautela"
        assert set(revised["evidence_ids"]) == {clue_a, retcon}
        assert core.memory.store.count() == 0
    finally:
        client.close()
        core.close()


def test_compaction_explains_selection_and_revalidates_sources(config, monkeypatch):
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    campaign, actor, other, clue, snapshot, correction = (identifier(i) for i in range(50, 56))
    root = f"{PREFIX}/campaigns/{campaign}"
    pov = f"{root}/characters/{actor}"
    summary = f"{pov}/compact/{snapshot}"
    try:
        screen = client.get("/web/continuity.html")
        assert screen.status_code == 200 and "continuity.js" in screen.text
        assert client.get("/web/continuity.js").status_code == 200
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Mapa",
             "characters": [{"id": actor, "name": "Cris"}, {"id": other, "name": "Cris"}]})
        source = {"id": clue, "scene": "oficina", "kind": "observation", "subject": actor,
                  "text": "O ponteiro azul ficou parado.", "audience": [actor]}
        post(client, f"{root}/evidence", source)
        result = post(client, f"{pov}/recall", {"query": "Ponteiro?"})
        assert result["catalog"][0]["selection_reason"] == "TOPIC_SCENE"
        assert "text" not in result["catalog"][0]
        assert client.put(summary, headers=MESSAGING, json={"query": "Ponteiro?"}).status_code == 403
        initial = client.put(summary, headers=ADMIN, json={"query": "Ponteiro?"})
        assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
        snapshot_record = initial.json()
        assert snapshot_record["format"] == 1
        assert snapshot_record["references"][0]["id"] == clue
        assert source["text"] not in initial.text
        assert client.get(summary.replace(actor, other), headers=ADMIN).status_code == 404
        assert client.get(summary, headers=ADMIN).json() == snapshot_record
        post(client, f"{root}/evidence", dict(source, id=correction, kind="correction", parents=[clue],
                                             text="O ponteiro azul voltou a andar."))
        assert client.get(summary, headers=ADMIN).status_code == 404
        assert client.post(f"{pov}/open", headers=ADMIN, json={"ids": [clue]}).status_code == 404
        updated = client.put(summary, headers=ADMIN, json={"query": "Ponteiro?"}).json()
        assert updated["references"][0]["id"] == correction
        assert client.delete(summary, headers=ADMIN).json() == {"discarded": True}
        assert post(client, f"{pov}/open", {"ids": [correction]})[0]["id"] == correction
    finally:
        client.close()
        core.close()


def test_disabling_flag_keeps_canonical_data_and_journal(config, monkeypatch):
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    campaign, character = identifier(61), identifier(62)
    path = f"{PREFIX}/campaigns/{campaign}/state"
    try:
        memory_id = save_memory(client, "Lia passou pelo mirante.")
        post(client, f"{PREFIX}/campaigns", {"id": campaign, "title": "Mirante",
             "characters": [{"id": character, "name": "Lia"}]})
        assert client.get(path, headers=ADMIN).status_code == 200
    finally:
        client.close()
        core.close()
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "0")
    core, client = open_core()
    try:
        assert client.get(path, headers=ADMIN).status_code == 404
        assert client.get(f"/v1/memory/{memory_id}", headers=ADMIN).status_code == 200
        assert (config / "continuity-v1.sqlite3").exists()
    finally:
        client.close()
        core.close()
    monkeypatch.setenv("AMORA_CONTINUITY_LOCAL_V1", "1")
    core, client = open_core()
    try:
        assert client.get(path, headers=ADMIN).json()["campaign_id"] == campaign
    finally:
        client.close()
        core.close()
