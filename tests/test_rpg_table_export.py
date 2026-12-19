import json

from fastapi.testclient import TestClient

from amora.continuity import table_export
from amora.operator_auth import issue_operator_token
from test_rpg_table_contract import ADMIN, CLOCK, MASTER, ROOT, _actor, _create, lab  # noqa: F401


def test_archive_exports_chronological_history_beyond_browser_window(lab):
    url = _create(lab, "Uma estação fictícia")
    other = _create(lab, "Outro universo")
    amora = _actor(lab, url, template="amora", history="Ficha não entra no arquivo")
    lab.owner("POST", other + "/turn", json={"text": "Cena de outra campanha."})
    for step in range(185):
        lab.owner("POST", url + "/turn", json={
            "speaker_id": amora["id"], "kind": "dialogue", "text": f"Jogada número {step}."})
    view = lab.owner("GET", url)["campaign"]
    assert len(view["transcript"]) == 180
    archive = lab.owner("GET", url + "/export")
    assert archive["schema_version"] == 1
    assert archive["campaign"] == {"id": view["id"], "name": view["name"]}
    assert archive["characters"] == [{"id": amora["id"], "name": "Amora"}]
    assert [r["text"] for r in archive["transcript"]] == [f"Jogada número {i}." for i in range(185)]
    assert len({row["id"] for row in archive["transcript"]}) == 185
    assert all(row["origin"] == "human" and row["speaker_id"] == amora["id"] for row in archive["transcript"])
    exported_text = json.dumps(archive, ensure_ascii=False)
    for excluded in ("Outro universo", "Cena de outra campanha.", "Perfil canônico", "Ficha não entra", "_location"):
        assert excluded not in exported_text
    assert not lab.calls


def test_export_inherits_owner_and_cache_gates_and_disappears_after_delete(lab):
    url = _create(lab, "Um ensaio")
    assert lab.untrusted("GET", url + "/export").status_code == 403
    paired = {"Authorization": "Bearer " + issue_operator_token(ADMIN, CLOCK)}
    assert lab.untrusted("GET", url + "/export", headers=paired).status_code == 403
    assert TestClient(lab.child).get("/v1/table/campaigns/" + url.split("/")[-1] + "/export").status_code == 403
    owner = {"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK)}
    orig = lab.untrusted("GET", url + "/export", headers=owner)
    assert orig.status_code == 200 and orig.headers["cache-control"] == "private, no-store"
    assert lab.untrusted("POST", url + "/export", headers=owner, json={}).status_code == 404
    assert lab.owner("DELETE", url)["deleted"]
    assert lab.untrusted("GET", url + "/export", headers=owner).status_code == 404


def test_archive_refuses_overflow_before_partial_write_or_model_call(lab, monkeypatch):
    url = _create(lab, "Mesa curta")
    _actor(lab, url, name="Iara")
    monkeypatch.setattr(table_export, "HISTORY_ROWS", 3)
    lab.owner("POST", url + "/turn", json={"text": "Primeira direção."})
    owner = {"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK)}
    failed = lab.untrusted("POST", url + "/turn", headers=owner, json={
        "text": "Não entra pela metade.", "auto": True, "remote_processing_allowed": True})
    assert failed.status_code == 409 and failed.json()["detail"] == "RPG_TABLE_HISTORY_FULL"
    assert not lab.calls
    cap = lab.owner("GET", url + "/export")
    assert [r["text"] for r in cap["transcript"]] == ["Primeira direção."]
    monkeypatch.setattr(table_export, "HISTORY_BYTES", len("Primeira direção.áéí".encode("utf-8")))
    lab.owner("POST", url + "/turn", json={"text": "áéí"})
    assert lab.untrusted("POST", url + "/turn", headers=owner, json={"text": "a"}).status_code == 409
    assert [r["text"] for r in lab.owner("GET", url + "/export")["transcript"]] == ["Primeira direção.", "áéí"]
