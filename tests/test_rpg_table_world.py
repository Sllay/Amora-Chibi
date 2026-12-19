"""Owner gateway → isolated RPG child: multi-scene world acceptance."""
from fastapi.testclient import TestClient

from amora.operator_auth import issue_operator_token
from test_rpg_table_contract import CLOCK, MASTER, ROOT, lab  # shared ASGI fixture


def _city(lab, name="Cidade de teste"):
    world = lab.owner("POST", ROOT, json={"name": name, "world_preset": "cidade"})["campaign"]
    return ROOT + "/" + world["id"], world


def _scene(lab, path, location, name, *, activate=True):
    result = lab.owner("POST", path + "/scenes", json={
        "name": name, "location_id": location, "activate": activate,
    })["campaign"]
    return result["world"]["scenes"][-1]


def _owner_status(lab, method, path, **kwargs):
    return lab.client.request(method, path, headers={
        "Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK),
    }, **kwargs).status_code


def test_preset_canon_and_world_edits_are_campaign_local(lab):
    one_path, one = _city(lab)
    _, two = _city(lab, "Outra história")
    cast = {x["name"]: x for x in one["characters"]}
    assert set(cast) == {"Amora", "King", "Lucas", "Júlia", "Lucia"}
    assert cast["King"]["control"] == "master"
    assert "Filho adotivo de King" in cast["Lucas"]["history"]
    assert "namora Lucas" in cast["Júlia"]["history"]
    assert "Amiga de Amora" in cast["Lucia"]["history"]
    assert cast["Amora"]["location_id"] == cast["King"]["location_id"]
    assert all(x["scope"] == "global" and not x["reference"] for x in cast.values())
    assert not {x["id"] for x in one["characters"]} & {x["id"] for x in two["characters"]}
    home_lucas = {cast[x]["location_id"] for x in ("Amora", "Lucas")}
    assert any({x["source"], x["target"]} == home_lucas and x["distance"] == "far" for x in one["links"])
    assert {x["asset_key"] for x in one["places"] if x["kind"] == "house"} == {
        "house-01", "house-02", "house-03", "house-04",
    }
    assert sum(x["kind"] == "street" for x in one["places"]) == 4
    assert any(x["kind"] == "forest" for x in one["places"])
    assert one["world"]["tone"].startswith("Tom cotidiano")
    assert one["world"]["active_scene_id"] == one["world"]["scenes"][0]["id"]
    assert "estação" in one["world"]["history"]
    assert "Cada personagem" in one["world"]["rules"][0]

    edit = lab.owner("PUT", one_path + "/world", json={
        "history": "Foi fundada ao redor de uma praça ferroviária.",
        "rules": ["A festa começa ao meio-dia."], "tone": "Mistério sem sobrenatural.",
    })["campaign"]["world"]
    assert edit["tone"] == "Mistério sem sobrenatural."
    assert lab.owner("GET", ROOT + "/" + two["id"])["campaign"]["world"]["history"] == two["world"]["history"]
    edit = lab.owner("PUT", one_path + "/world", json={"history": "História revista."})["campaign"]["world"]
    assert edit["rules"] == ["A festa começa ao meio-dia."]
    assert edit["tone"] == "Mistério sem sobrenatural."
    assert _owner_status(lab, "PUT", one_path + "/world", json={"rules": ["x" * 221]}) == 422
    assert lab.untrusted("GET", one_path + "/export").status_code == 403
    assert lab.untrusted("PUT", one_path + "/world", json={"history": ""}).status_code == 403
    assert TestClient(lab.child).get("/v1/table/campaigns/" + one["id"] + "/export").status_code == 403


def test_traveler_retains_witnessed_events_without_merging_scene_contexts(lab):
    path, campaign = _city(lab)
    cast = {a["name"]: a for a in campaign["characters"]}
    home_scene = campaign["world"]["active_scene_id"]
    forest = next(p["id"] for p in campaign["places"] if p["kind"] == "forest")
    helper = lab.owner("POST", path + "/characters", json={
        "name": "Beto", "scope": "scene", "scene_id": home_scene, "control": "master",
    })["campaign"]["characters"][-1]
    master_label = "A Amora encontrou um recado amarelo ao lado da pia."
    secret_label = "Beto descobriu sozinho um sino escondido na clareira."
    lab.owner("POST", path + "/turn", json={"text": master_label})
    lab.owner("POST", path + "/turn", json={
        "speaker_id": helper["id"], "kind": "dialogue", "text": "Guarde o recado até amanhã.",
    })
    far = _scene(lab, path, forest, "Passeio na floresta")
    lab.owner("POST", path + "/turn", json={"text": secret_label})
    mover = cast["Amora"]["id"]
    card_path = path + "/characters/" + mover
    moved = lab.owner("PUT", card_path, json={"location_id": forest})["campaign"]
    assert next(a for a in moved["characters"] if a["id"] == mover)["history"] == cast["Amora"]["history"]
    present_label = "Amora chegou à entrada da clareira e olha de novo o recado amarelo."
    lab.owner("POST", path + "/turn", json={"text": present_label})
    auto = lab.owner("POST", path + "/turn", json={"auto": True, "remote_processing_allowed": True})
    assert not auto["warnings"]
    assert len(lab.calls) == 1
    model_ctx = lab.calls[0]
    assert model_ctx["actor"]["id"] == mover
    texts = {row["text"] for row in model_ctx["visible_turns"]}
    assert master_label in texts
    assert next(row for row in model_ctx["visible_turns"] if row["text"] == master_label)["phase"] == "recall"
    assert model_ctx["world"]["scene"] == "Passeio na floresta"
    assert secret_label not in texts
    assert present_label in texts
    turns = auto["campaign"]["transcript"]
    assert all("_scene_witnesses" not in row for row in turns)
    assert len(turns) == 4 and {row["scene_id"] for row in turns} == {far["id"]}
    assert _owner_status(lab, "POST", path + "/turn", json={
        "speaker_id": helper["id"], "kind": "dialogue", "text": "Não pode falar fora da cena.",
    }) == 422
    assert _owner_status(lab, "PUT", path + "/characters/" + helper["id"], json={
        "scope": "scene", "scene_id": home_scene, "location_id": forest,
    }) == 422
    back = lab.owner("PUT", path + "/active-scene", json={"scene_id": home_scene})["campaign"]
    assert back["world"]["active_scene_id"] == home_scene
    assert [row["text"] for row in back["transcript"]] == [master_label, "Guarde o recado até amanhã."]
    exported = lab.owner("GET", path + "/export")
    assert {row["id"] for row in exported["scenes"]} == {home_scene, far["id"]}
    assert [row["id"] for row in exported["transcript"]] == [
        row["id"] for row in [*back["transcript"], *turns]
    ]
    assert all("_scene_witnesses" not in row for row in exported["transcript"])


def test_scene_selection_rejects_foreign_ids_and_keeps_scoped_card_home(lab):
    url, campaign = _city(lab)
    _, foreign = _city(lab)
    assert _owner_status(lab, "PUT", url + "/active-scene", json={
        "scene_id": foreign["world"]["active_scene_id"],
    }) == 404
    assert _owner_status(lab, "POST", url + "/scenes", json={
        "name": "Cross-campaign", "location_id": foreign["places"][0]["id"], "activate": True,
    }) == 404
    original = campaign["world"]["scenes"][0]
    second = _scene(lab, url, original["location_id"], "Outra história na mesma casa")
    local = lab.owner("POST", url + "/characters", json={
        "name": "Zé", "scope": "scene", "scene_id": original["id"],
    })["campaign"]["characters"][-1]
    assert local["location_id"] == original["location_id"]
    lab.owner("POST", url + "/turn", json={
        "text": "A porta está entreaberta.", "auto": True, "remote_processing_allowed": True,
    })
    assert {context["actor"]["name"] for context in lab.calls} == {"Amora"}
    assert second["location_id"] == original["location_id"]



def test_global_can_leave_scene_pin_and_keep_card(lab):
    url, campaign = _city(lab)
    home = campaign["world"]["scenes"][0]
    forest = next(p["id"] for p in campaign["places"] if p["kind"] == "forest")
    trail = _scene(lab, url, forest, "Trilha")
    amora = next(actor for actor in campaign["characters"] if actor["name"] == "Amora")
    path = url + "/characters/" + amora["id"]

    def edit(**changes):
        cast = lab.owner("PUT", path, json=changes)["campaign"]["characters"]
        return next(actor for actor in cast if actor["id"] == amora["id"])

    # Moving between scene cards follows their location; explicit null on a
    # global card removes any pin and permits moving to a new place.
    assert edit(scope="scene", scene_id=home["id"])["location_id"] == home["location_id"]
    assert edit(scene_id=trail["id"])["location_id"] == forest
    moved = edit(scope="global", scene_id=None, location_id=home["location_id"])
    assert moved["scope"] == "global" and moved["scene_id"] is None
    assert moved["history"] == amora["history"]


def test_switching_back_preserves_the_old_scene_window_after_over_180_new_turns(lab):
    path, initial = _city(lab)
    home_id = initial["world"]["active_scene_id"]
    old = "As chaves ficaram sobre a mesa de casa."
    lab.owner("POST", path + "/turn", json={"text": old})
    forest = next(place["id"] for place in initial["places"] if place["kind"] == "forest")
    result = lab.owner("POST", path + "/scenes", json={
        "name": "Outra cena", "location_id": forest, "activate": True,
    })
    assert result["campaign"]["transcript"] == []
    for i in range(182):
        lab.owner("POST", path + "/turn", json={"text": f"Parte {i} do passeio."})
    here = lab.owner("GET", path)["campaign"]["transcript"]
    assert len(here) == 180 and all(row["text"] != old for row in here)
    back = lab.owner("PUT", path + "/active-scene", json={"scene_id": home_id})["campaign"]
    assert [row["text"] for row in back["transcript"]] == [old]
    assert len(lab.owner("GET", path + "/export")["transcript"]) == 183
