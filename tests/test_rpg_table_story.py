"""Regression for the manual-to-auto boundary through both real HTTP routes."""
from types import SimpleNamespace

from amora.continuity import table
from amora.continuity.table_actor import _payload as actor_payload
from amora.continuity.table_director import realize_table_director
from test_rpg_table_contract import CLOCK, _actor, _create, lab  # shared ASGI fixture; noqa: F401


def test_manual_progress_becomes_authoritative_in_continue_and_auto(lab, monkeypatch):
    path = _create(lab, "Mesa da reunião")
    king = _actor(lab, path, template="king")
    amora = _actor(lab, path, template="amora", goal="Levar os convites até a reunião.")
    opening = "A oficina está vazia e a bicicleta continua desmontada."
    lab.owner("POST", path + "/turn", json={"text": opening})
    # As in the live report, manually play enough turns to fill the old window.
    for count in range(12):
        lab.owner("POST", path + "/turn", json={
            "speaker_id": king["id"], "kind": "dialogue", "text": f"O número do recibo é {count}."})
    reset = "Agora a reunião é na cozinha; a oficina ficou para trás. " + (
        "O cardápio planejado precisa caber na mesa. " * 27
    ) + "Os convites vermelhos já chegaram pela janela."
    lab.owner("POST", path + "/turn", json={"text": reset})
    last_action = "Eu separo os convites vermelhos em dois grupos."
    last_dialogue = "O primeiro grupo fica no fundo da bandeja."
    for kind, value in [("action", last_action), ("dialogue", last_dialogue)]:
        lab.owner("POST", path + "/turn", json={
            "speaker_id": king["id"], "kind": kind, "text": value})

    evidence = []
    beats = iter(("O clipe da bandeja se solta e libera uma etiqueta azul.",
                  "O lado azul da etiqueta revela a lista de endereços."))
    generated_actor = iter(("Eu examino a etiqueta azul pela borda.", "Eu comparo a lista com os convites."))

    class SimulatedDirector:
        descriptor = SimpleNamespace(available=True)

        async def realize(self, context):
            evidence.append(context._continuity_evidence)
            return {"moves": [{"kind":"direction", "text": next(beats)}], "closing":"statement"}

    director_core = SimpleNamespace(clock=CLOCK, cognition=SimpleNamespace(
        _providers={"inferway": SimulatedDirector()}))

    async def run_director(_core, **ctx):
        return await realize_table_director(director_core, **ctx)

    actor_context = []

    async def actor(_core, **ctx):
        actor_context.append(actor_payload(ctx["actor"], ctx["visible_turns"], ctx["known_places"],
            ctx["known_links"], continuing=ctx["continuing"], world=ctx["world"]))
        return [("action", next(generated_actor))]

    monkeypatch.setattr(table, "realize_table_director", run_director)
    monkeypatch.setattr(table, "realize_table_actor", actor)
    request = {"auto": True, "scene_director": True, "remote_processing_allowed": True}
    first = lab.owner("POST", path + "/turn", json=request)
    second = lab.owner("POST", path + "/turn", json=request)
    assert first["warnings"] == second["warnings"] == []
    assert evidence[0]["premise"].startswith("Agora a reunião é na cozinha")
    assert evidence[0]["premise"].endswith("Os convites vermelhos já chegaram pela janela.")
    assert opening not in evidence[0]["premise"]
    assert [row["text"] for row in evidence[0]["recent_turns"][-2:]] == [last_action, last_dialogue]
    assert evidence[1]["recent_turns"][-1]["text"] == "Eu examino a etiqueta azul pela borda."
    assert actor_context[0]["actor"]["name"] == amora["name"]
    assert actor_context[0]["latest_direction"].endswith("Os convites vermelhos já chegaram pela janela.")
    assert actor_context[0]["observed_turns"][-1]["text"] == "O clipe da bandeja se solta e libera uma etiqueta azul."
    assert all("memories" not in row for row in actor_context[0]["observed_turns"])
    assert [row["origin"] for row in second["campaign"]["transcript"][-4:]] == [
        "director", "actor", "director", "actor"]


def test_actor_payload_keeps_recall_separate_from_live_timeline():
    actor = {"id":"a", "name":"Amora", "control":"ai", "goal":"Encontrar o caderno."}
    old = {"speaker_id":"a", "name":"Amora", "kind":"action", "text":"Eu fecho o caderno.", "phase":"recall"}
    guide = {"speaker_id":None, "name":"Mestre", "kind":"direction",
             "text":"A sala fica perto do jardim.", "phase":"premise", "origin":"human"}
    current = {"speaker_id":"b", "name":"Bia", "kind":"dialogue",
               "text":"Abri o caderno na última página.", "phase":"live", "origin":"human"}
    payload = actor_payload(actor, [old, guide, current], [], [], continuing=True,
                            world={"tone": "Ficção cotidiana", "rules":["Não há telepatia."]})
    assert [row["text"] for row in payload["memories"]] == [old["text"]]
    assert [row["text"] for row in payload["observed_turns"]] == [current["text"]]
    assert payload["latest_direction"] == guide["text"]
    assert payload["world"]["rules"] == ["Não há telepatia."]
