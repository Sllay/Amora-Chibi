import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from amora.continuity import pilot_gateway, table
from amora.operator_auth import issue_operator_token

MASTER = "synthetic-owner-master-xxxxxxxxxxxxxxxxxxxxxxxxxxx"
ADMIN = "synthetic-admin-yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy"
LOOP = "synthetic-loopback-zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"
CLOCK = SimpleNamespace(now=lambda: datetime(2026, 12, 8, tzinfo=timezone.utc))
ROOT = "/v1/operator/rpg-pilot/v1/table/campaigns"
REFERENCE = "/v1/operator/rpg-pilot/v1/table/reference"


@dataclass
class Lab:
    client: TestClient
    calls: list
    child: FastAPI

    def untrusted(self, method, path, **kw):
        return self.client.request(method, path, **kw)

    def owner(self, method, path, **kw):
        res = self.client.request(method, path, headers={"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK)}, **kw)
        assert res.status_code < 300, res.text
        return res.json()


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("AMORA_MODE", "local")
    monkeypatch.setenv("AMORA_RPG_PILOT_TABLE_CHILD", "1")
    child = FastAPI()
    table.register_rpg_table(child, object())
    @child.middleware("http")
    async def authenticate_internal(request: Request, next_handler):
        if request.headers.get("authorization") == f"Bearer {LOOP}":
            request.state.security_role = "admin"
        return await next_handler(request)

    main = FastAPI()
    monkeypatch.setenv("AMORA_MODE", "cloud")
    monkeypatch.setenv("AMORA_RPG_PILOT_INTERNAL_TOKEN", LOOP)
    monkeypatch.setenv("AMORA_DEV_MASTER_KEY", MASTER)
    pilot_gateway.register_pilot_gateway(main, lambda: ADMIN, CLOCK,
        table_reference=lambda template: ("King" if template == "king" else "Amora", "Perfil canônico em leitura."),
        public_recall=lambda topic: ([{"text": f"Referência autorizada sobre {topic}."}], True))
    @main.middleware("http")
    async def operator_fixture(request: Request, next_handler):
        request.state.security_role = "operator"
        return await next_handler(request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(pilot_gateway.httpx, "AsyncClient", lambda **kwargs: real_client(
        transport=httpx.ASGITransport(app=child), **kwargs))
    calls = []
    async def actor_fixture(core, **context):
        calls.append(context)
        return [("dialogue", "Eu vejo um caminho entre as árvores."), ("action", "Eu paro para escutar.")]
    monkeypatch.setattr(table, "realize_table_actor", actor_fixture)
    with TestClient(main) as client:
        yield Lab(client, calls, child)


def _create(lab, name):
    c = lab.owner("POST", ROOT, json={"name": name})["campaign"]
    assert str(UUID(c["id"])) == c["id"]
    return ROOT + "/" + c["id"]


def _actor(lab, path, **data):
    return lab.owner("POST", path + "/characters", json=data)["campaign"]["characters"][-1]


def test_cards_map_and_scoped_actor_dialogue(lab):
    url = _create(lab, "Vila na mata")
    king = _actor(lab, url, template="king")
    amora = _actor(lab, url, template="amora", history="Guia fictícia da vila")
    assert king["control"] == "master"
    assert "Perfil" in amora["reference"]
    cap = lab.owner("POST", url + "/turn", json={
        "kind": "direction", "text": "A casa fica um pouco longe do trabalho. Tem uma floresta perto de casa.",
        "auto": True, "remote_processing_allowed": False})
    assert cap["warnings"] == ["RPG_TABLE_REMOTE_CONSENT_REQUIRED"]
    assert not lab.calls
    c = cap["campaign"]
    places = {x["name"].casefold(): x["id"] for x in c["places"]}
    assert set(places) == {"casa", "trabalho", "floresta"}
    assert {x["distance"] for x in c["links"]} == {"far", "near"}
    assert all(x["evidence_id"] == c["transcript"][0]["id"] for x in c["links"])
    for a, place in [(king, "trabalho"), (amora, "casa")]:
        lab.owner("PUT", url + "/characters/" + a["id"], json={
            "name": a["name"], "control": a["control"], "history": a["history"],
            "location_id": places[place]})
    lab.owner("POST", url + "/turn", json={"kind": "dialogue", "speaker_id": king["id"],
              "text": "Esta fala ocorre somente no trabalho."})
    cap = lab.owner("POST", url + "/turn", json={"auto": True, "remote_processing_allowed": True})
    assert cap["warnings"] == []
    [own] = lab.calls
    assert own["actor"]["id"] == amora["id"] and "reference" not in own["actor"]
    assert len(own["known_links"]) == 2
    assert all(x["speaker_id"] != king["id"] for x in own["visible_turns"])
    trail = cap["campaign"]["transcript"]
    assert [x["speaker_id"] for x in trail] == [None, king["id"], amora["id"], amora["id"]]
    assert [x["kind"] for x in trail] == ["direction", "dialogue", "dialogue", "action"]
    assert not any("_location" in x for x in trail)
    other = _create(lab, "Campanha isolada")
    assert lab.owner("GET", other)["campaign"]["transcript"] == []
    assert len(lab.owner("GET", ROOT)["campaigns"]) == 2
    assert lab.owner("DELETE", other)["deleted"]


def test_only_master_signed_gateway_and_read_only_references(lab):
    assert lab.untrusted("GET", ROOT).status_code == 403
    paired = issue_operator_token(ADMIN, CLOCK)
    assert lab.untrusted("GET", ROOT, headers={"Authorization": "Bearer " + paired}).status_code == 403
    assert TestClient(lab.child).get("/v1/table/campaigns").status_code == 403
    found = lab.owner("POST", REFERENCE, json={"topic": "floresta"})
    assert found["references"] == [{"text": "Referência autorizada sobre floresta."}]
    assert lab.calls == []
    url = _create(lab, "Privada")
    r = lab.untrusted("POST", url + "/characters", json={
        "name": "Teste", "template": "amora", "reference": "Injection"},
        headers={"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK)})
    assert r.status_code == 422
    assert lab.owner("GET", url)["campaign"]["characters"] == []


def test_provider_failures_do_not_fake_narration(lab, monkeypatch):
    url = _create(lab, "Cena")
    _actor(lab, url, name="Amora")
    async def failed(*args, **kwargs):
        raise table.TableActorError("RPG_ACTOR_TIMEOUT")
    monkeypatch.setattr(table, "realize_table_actor", failed)
    result = lab.owner("POST", url + "/turn", json={"text": "O sol subiu.", "auto": True,
                      "remote_processing_allowed": True})
    assert result["warnings"] == ["RPG_ACTOR_TIMEOUT"]
    assert [row["name"] for row in result["campaign"]["transcript"]] == ["Mestre"]


def test_older_relevant_fiction_recalled_without_crossing_perspectives():
    c = table.Campaign("mesa", "Mesa", 0, {}, {}, {}, [])
    amora = {"id": "a", "name": "Amora", "location_id": "casa", "goal": "Encontrar a lanterna azul"}
    other = {"id": "b", "name": "Nara", "location_id": "trabalho"}
    old = "A trilha passa perto da lanterna azul."
    hidden = "A luz da lanterna azul entregou o segredo de Nara."
    table._append(c, None, "direction", old)
    table._append(c, other, "dialogue", hidden)
    for text in ["A tarde chegou.", "O vento virou.", "A fumaça subiu.", "O vidro tremeu.", "O barulho passou.",
                 "Vamos procurar a lanterna."]:
        table._append(c, None, "direction", text)
    visible, _, _ = table._model_scope(c, amora)
    assert old in [row["text"] for row in visible]
    assert hidden not in [row["text"] for row in visible]
    assert len(visible) <= 8

def test_auto_director_advances_then_actors_share_the_unplaced_stage(lab, monkeypatch):
    url = _create(lab, "Cena da estação")
    king = _actor(lab, url, template="king")
    amora = _actor(lab, url, template="amora")
    c = lab.owner("PUT", url + "/characters/" + king["id"], json={
        "name": "King", "control": "ai", "goal": "Descobrir o que houve."})["campaign"]
    assert c["characters"][0]["control"] == "ai"
    # A different fictional campaign must not be sent to this director.
    other = _create(lab, "Outra campanha")
    lab.owner("POST", other + "/turn", json={"text": "O submarino desligou."})
    director_calls = []
    async def director(_core, **ctx):
        director_calls.append(ctx)
        return "A energia caiu e a luz de emergência acendeu na plataforma."
    monkeypatch.setattr(table, "realize_table_director", director)
    opening = "A estação está aberta até o último trem."
    initial = lab.owner("POST", url + "/turn", json={
        "text": opening, "auto": True, "remote_processing_allowed": True, "scene_director": True})
    assert [x["name"] for x in initial["campaign"]["transcript"]] == ["Mestre", "King", "King", "Amora", "Amora"]
    assert not director_calls
    assert any(x["speaker_id"] == king["id"] for x in lab.calls[-1]["visible_turns"])
    denied = lab.owner("POST", url + "/turn", json={
        "auto": True, "scene_director": True, "remote_processing_allowed": False})
    assert denied["warnings"] == ["RPG_TABLE_REMOTE_CONSENT_REQUIRED"]
    assert not director_calls
    result = lab.owner("POST", url + "/turn", json={
        "auto": True, "scene_director": True, "remote_processing_allowed": True})
    [evidence] = director_calls
    assert evidence["premise"] == opening
    assert len(evidence["turns"]) == 5
    assert not any("submarino" in row["text"] for row in evidence["turns"])
    trail = result["campaign"]["transcript"]
    assert trail[5]["name"] == "Mestre" and trail[5]["origin"] == "director"
    assert "energia" in trail[5]["text"]
    assert [row["speaker_id"] for row in trail[6:]] == [amora["id"], amora["id"], king["id"], king["id"]]
    for call in lab.calls[-2:]:
        assert any(row["origin"] == "director" and "energia" in row["text"]
                   for row in call["visible_turns"])
    assert result["warnings"] == []


def test_auto_director_rejection_does_not_repeat_stalled_cast(lab, monkeypatch):
    url = _create(lab, "Cena bloqueada")
    _actor(lab, url, name="Bia")
    lab.owner("POST", url + "/turn", json={"text": "Começa a chover."})
    async def failed(*args, **kwargs):
        raise table.TableDirectorError("RPG_DIRECTOR_UNAVAILABLE")
    monkeypatch.setattr(table, "realize_table_director", failed)
    result = lab.owner("POST", url + "/turn", json={"auto": True, "remote_processing_allowed": True,
                                                  "scene_director": True})
    assert result["warnings"] == ["RPG_DIRECTOR_UNAVAILABLE"]
    assert not lab.calls
    assert [r["text"] for r in result["campaign"]["transcript"]] == ["Começa a chover."]

def test_actor_deadline_does_not_drop_other_turn_and_credits_correct_origin(lab, monkeypatch):
    url = _create(lab, "Cena limitada")
    amora = _actor(lab, url, name="Amora")
    king = _actor(lab, url, template="king", control="ai")
    npc = _actor(lab, url, name="Bia", control="master")
    assert king["control"] == "ai"
    lab.owner("POST", url + "/turn", json={"text": "O corredor está escuro."})
    order = []

    async def actors(_core, *, actor, **ctx):
        order.append(actor["id"])
        if actor["id"] == amora["id"]:
            await asyncio.sleep(1)
        return [("dialogue", "Ouvi o relógio no corredor.")]

    async def director(_core, **ctx):
        await asyncio.sleep(.006)
        return "A lâmpada do corredor acende."

    monkeypatch.setattr(table, "ACTOR_STAGE_SECONDS", .035)
    monkeypatch.setattr(table, "realize_table_actor", actors)
    monkeypatch.setattr(table, "realize_table_director", director)
    for _ in range(2):
        result = lab.owner("POST", url + "/turn", json={
            "auto":True, "scene_director":True, "remote_processing_allowed":True})
        assert result["actor_errors"] == [{"speaker_id":amora["id"], "code":"RPG_ACTOR_TIMEOUT"}]
        assert {row["speaker_id"]: row["status"] for row in result["round_cast"]} == {
            npc["id"]:"human", amora["id"]:"failed", king["id"]:"recorded",
        }
        assert result["campaign"]["transcript"][-1]["speaker_id"] == king["id"]
        assert result["campaign"]["transcript"][-2]["origin"] == "director"
    assert order == [amora["id"], king["id"], king["id"], amora["id"]]


def test_gateway_waits_for_round_but_not_other_routes(lab, monkeypatch):
    sent = []
    async def timeout_middleware(request):
        sent.append((request.url.path, request.extensions["timeout"]["read"]))
        raise httpx.ReadTimeout("synthetic", request=request)

    # The existing fixture replaces AsyncClient with an ASGI transport. Use
    # httpx's exported original class here without touching real services.
    from httpx._client import AsyncClient
    monkeypatch.setattr(pilot_gateway.httpx, "AsyncClient", lambda **opt: AsyncClient(
                        transport=httpx.MockTransport(timeout_middleware), **opt))
    headers = {"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK)}
    url = ROOT + "/10000000-0000-4000-8000-000000000001"
    r = lab.client.post(url + "/turn", headers=headers, json={"auto":True})
    assert r.status_code == 504 and r.json()["detail"] == "RPG_TABLE_GATEWAY_TIMEOUT"
    r = lab.client.get(url, headers=headers)
    assert r.status_code == 503 and r.json()["detail"] == "RPG_PILOT_OFFLINE"
    assert [entry[1] for entry in sent] == [29, 20]
