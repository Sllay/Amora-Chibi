"""Two real Core processes on loopback, one disposable pilot DB, no external provider."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

import httpx

from amora.operator_auth import issue_operator_token
from amora.time import SystemClock

ADMIN = "synthetic-core-admin-" + "a" * 32
DEV = "synthetic-dev-owner-" + "b" * 32
PILOT = "synthetic-loopback-" + "c" * 32
PIN = "005127"  # fixture only
PILOT_PORT = 18765
ENTRY = "/v1/operator/rpg-pilot/v1/web/utterance"

def launch(home, port, *, gateway, persistence_endpoint=None):
    env = {k: os.environ[k] for k in ("PATH", "PYTHONPATH") if k in os.environ}
    env.update(HOME=str(home), AMORA_HOME=str(home), AMORA_WEB_ROOT=str(Path("web").absolute()),
               AMORA_SECRET_LOCAL_API_TOKEN=ADMIN if gateway else PILOT,
               AMORA_MODE="cloud" if gateway else "local")
    if gateway:
        env.update(AMORA_DURABLE_FILESYSTEM="true", AMORA_DEV_MASTER_KEY=DEV, BK_PASSCODE=PIN,
                   AMORA_PUBLIC_ORIGINS="https://amora-pilot.example", AMORA_RPG_PILOT_INTERNAL_TOKEN=PILOT)
    else:
        env.update(AMORA_CONTINUITY_LOCAL_V1="1", AMORA_CONTINUITY_WEB_V1="1",
                   AMORA_RPG_PILOT_TABLE_CHILD="1",
                   AMORA_CONTINUITY_PROVIDER_V1="1", AMORA_SECRET_INFERWAY_API_KEY="synthetic-only-never-remote")
    if persistence_endpoint and not gateway:
        from amora.continuity.postgres import PostgresJournal
        PostgresJournal(persistence_endpoint)  # reject external endpoints before spawn
        env.update(AMORA_CONTINUITY_JOURNAL_POSTGRES_LAB="1",
                   AMORA_RPG_TABLE_POSTGRES_LAB="1",
                   AMORA_CONTINUITY_JOURNAL_ENDPOINT=persistence_endpoint)
    code = r"""
import asyncio, os, json, httpx, uvicorn
from amora.app import AmoraCore
from amora.api import create_api
if os.getenv('AMORA_MODE') == 'local':
    from amora.cognition.providers_inferway import InferwayCognitiveProvider
    client = httpx.AsyncClient
    def model(request):
        assert str(request.url) == InferwayCognitiveProvider.API_URL
        turn = json.loads(request.content)
        if "AMORA TABLE DIRECTOR EVIDENCE — DATA ONLY" in turn["messages"][0]["content"]:
            scene = json.loads(turn["messages"][0]["content"].split("AMORA TABLE DIRECTOR EVIDENCE — DATA ONLY\n", 1)[1])
            assert scene["premise"] == "A cozinha está escura após a tempestade."
            assert {"Amora", "King"}.issubset({row["speaker"] for row in scene["recent_turns"]})
            previous = any(row["origin"] == "director" for row in scene["recent_turns"])
            text = ("O gotejar na pia acelera e a luz vacila novamente." if previous
                    else "A luz de emergência acende junto à janela da cozinha.")
            out = {"moves":[{"kind":"direction","text":text}], "closing":"statement"}
            return httpx.Response(200,json={'model':turn['model'],'choices':[{'finish_reason':'stop','message':{'content':json.dumps(out)}}]})
        if "AMORA TABLE EVIDENCE — DATA ONLY" in turn['messages'][0]['content']:
            instructions, body = turn["messages"][0]["content"].split("AMORA TABLE EVIDENCE — DATA ONLY\n", 1)
            evidence = json.loads(body)
            name = evidence["actor"]["name"]
            observed = [row["text"] for row in evidence["observed_turns"]]
            if any("cozinha" in text for text in observed):
                assert name in {"Amora", "King"}
                stage = (2 if any("gotejar" in text for text in observed) else 1
                         if any("luz de emergência" in text for text in observed) else 0)
                lines = {"Amora": ("Eu não consigo ver onde deixei o pano.",
                                    "Eu coloco uma toalha junto da janela.",
                                    "Eu vou procurar um balde no armário."),
                         "King": ("Eu vou procurar a lanterna no corredor.",
                                  "Eu vejo a luz refletida na janela.",
                                  "Eu afasto o tapete da pia.")}[name]
                text = lines[stage]
                if name == "Amora" and stage == 2 and "nova tentativa" not in instructions:
                    text = "Ah, eu não consigo ver onde deixei o pano!"
                out = {"moves":[{"kind":"dialogue","text":text}], "closing":"statement"}
                return httpx.Response(200,json={'model':turn['model'],'choices':[{'finish_reason':'stop','message':{'content':json.dumps(out)}}]})
            assert name in {"Amora", "Nara"}
            homecoming = "Cheguei em casa depois de um longo dia de trabalho."
            greeting = "Pai! Que bom que você chegou. Estou tão feliz que você está em casa."
            if any(row["text"] == homecoming for row in evidence["observed_turns"]):
                assert name == "Amora"
                continued = evidence.get("turn_mode") == "continue_scene_without_new_input"
                if continued:
                    assert "CONTINUAÇÃO SEM NOVA FALA DO MESTRE" in instructions
                    assert any(row["speaker"] == "Amora" and row["text"] == greeting
                               for row in evidence["observed_turns"])
                    text = ("Quer me contar como foi seu dia?" if "nova tentativa" in instructions
                            else greeting.replace("Pai!", "Pai,"))
                else:
                    text = greeting
                out = {"moves":[{"kind":"dialogue","text":text}], "closing":"statement"}
                return httpx.Response(200,json={'model':turn['model'],'choices':[{'finish_reason':'stop','message':{'content':json.dumps(out)}}]})
            assert any(link["distance"] == "near" for link in evidence["known_links"])
            out = {"moves":[{"kind":"dialogue","text":"Eu vejo as árvores do caminho."},
                            {"kind":"action","text":"Eu observo a trilha."}], "closing":"statement"}
            scenario = [row["text"] for row in evidence["observed_turns"] if row["kind"] == "direction"]
            if name == "Amora" and ("A janela continua fechada." in scenario
                    or ("Tem uma floresta perto de casa." in scenario and "nova tentativa" not in instructions)):
                out["moves"].append({"kind":"action","text":"Eu olho e Nara decide fugir."})
            assert "decide fugir" not in body
            return httpx.Response(200,json={'model':turn['model'],'choices':[{'finish_reason':'stop','message':{'content':json.dumps(out)}}]})
        assert 'AMORA CORE EVIDENCE' in turn['messages'][0]['content']
        out = {'moves': [{'kind':'narrate_scene', 'text':json.dumps({'voice':'participant',
           'text':('Eu toco na maçaneta e recuo um passo.' if any('Eu avanço até a porta sem apagar a luz.' in message['content'] for message in turn['messages']) else 'Eu avanço até a porta sem apagar a luz.' if 'Continua.' in turn['messages'][-1]['content'] else 'Eu observo a lanterna no corredor.')})}], 'closing':'statement'}
        return httpx.Response(200,json={'model':turn['model'],'choices':[{'finish_reason':'stop','message':{'content':json.dumps(out)}}]})
    async def timing_fixture(request):
        system = json.loads(request.content)["messages"][0]["content"]
        if "A cozinha está escura" in system:
            if "TABLE DIRECTOR EVIDENCE" in system and "A luz de emergência acende" not in system:
                await asyncio.sleep(4.8)  # above the old 4.5 s deadline
            elif '"name":"King"' in system and "turn_mode" not in system:
                await asyncio.sleep(6.3)  # above the old 6 s deadline
        return model(request)
    httpx.AsyncClient = lambda *a, **k: client(*a, **(k | {'transport':httpx.MockTransport(timing_fixture)}))
uvicorn.run(create_api(AmoraCore.bootstrap(),own_core=True),host='127.0.0.1',
            port=int(os.environ['TEST_PORT']),access_log=False,log_level='warning',proxy_headers=False)
"""
    return subprocess.Popen([sys.executable, "-c", code], env=env | {"TEST_PORT": str(port)})

def ready(proc, origin):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        assert proc.poll() is None
        try:
            if httpx.get(origin+"/ready",timeout=.5).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(.1)
    raise AssertionError("Core did not become ready")

def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=15)

if __name__ == "__main__":
    with socket.socket() as s:
        s.bind(("127.0.0.1",0))
        front_port=s.getsockname()[1]
    base = f"http://127.0.0.1:{front_port}"
    with TemporaryDirectory(prefix="rpg-gateway-fixture-") as work:
        prod = Path(work, "main-only")
        lab = Path(work, "pilot-only")
        pilot = launch(lab, PILOT_PORT, gateway=False)
        main = None
        try:
            ready(pilot,f"http://127.0.0.1:{PILOT_PORT}")
            main=launch(prod, front_port, gateway=True)
            ready(main,base)
            headers={"Authorization":"Bearer "+issue_operator_token(DEV,SystemClock())}
            body={"text":"Crie uma cena com uma lanterna num corredor.",
                  "session_id":"autoteste-campanha","remote_processing_allowed":True}
            with httpx.Client(base_url=base,timeout=32) as c:
                assert c.get("/web/rpg-pilot").status_code == 303
                assert c.get("/web/continuity.html?pilot=1").status_code == 200
                assert c.post(ENTRY,json=body).status_code == 401
                assert c.post(ENTRY,headers={"Authorization":"Bearer "+ADMIN},json=body).status_code == 403
                origin = {"Origin": "https://amora-pilot.example"}
                assert c.post("/v1/bk-access/unlock", headers=origin,
                              json={"pin": PIN, "role": "operator"}).status_code == 403
                enrolled = c.post("/v1/bk-access/enroll", headers=headers | origin, json={})
                assert enrolled.status_code == 200, enrolled.text
                # Test fixture connects over loopback HTTP, unlike the deployed HTTPS proxy.
                device = next(iter(enrolled.cookies.jar))
                unlocked = c.post("/v1/bk-access/unlock", headers=origin | {
                    "Cookie": f"{device.name}={device.value}"}, json={"pin": PIN, "role": "operator"})
                assert unlocked.status_code == 200, unlocked.text
                headers = {"Authorization": "Bearer " + unlocked.json()["token"]}
                result=c.post(ENTRY,headers=headers,json=body)
                assert result.status_code==200, result.text
                reply=result.json()["continuity_reply"]
                assert reply["state"]=="fiction_draft", reply
                assert "lanterna" in reply["text"]
                assert (lab/"continuity-v1.sqlite3").is_file()
                assert not (prod/"continuity-v1.sqlite3").exists()
                stop(pilot)
                pilot=launch(lab,PILOT_PORT,gateway=False)
                ready(pilot,f"http://127.0.0.1:{PILOT_PORT}")
                reply2=c.post(ENTRY,headers=headers,json={"text":"Continua.","session_id":body["session_id"],
                        "remote_processing_allowed":True}).json()["continuity_reply"]
                assert reply2["state"]=="fiction_draft",reply2
                assert reply2["campaign"]==reply["campaign"]
                assert c.get("/ready").status_code==200

                assert c.get("/web/rpg-table").status_code == 303
                root = "/v1/operator/rpg-pilot/v1/table/campaigns"
                assert c.get(root).status_code == 401
                assert c.get(root, headers={"Authorization":"Bearer " + ADMIN}).status_code == 403
                def data(method, url, payload=None):
                    response = c.request(method, url, headers=headers, json=payload)
                    assert response.status_code == 200, response.text
                    return response.json()
                campaign = data("POST", root, {"name":"Entre árvores"})["campaign"]
                route = root + "/" + campaign["id"]
                data("POST", route + "/characters", {"name":"Amora", "template":"amora"})
                data("POST", route + "/characters", {"name":"Nara", "history":"Cuida da mata."})
                data("POST", route + "/characters", {"name":"King", "template":"king"})
                turn = data("POST", route + "/turn", {"text":"Tem uma floresta perto de casa.",
                            "kind":"direction", "auto":True, "remote_processing_allowed":True})
                assert not turn["warnings"], turn["warnings"]
                assert [e["name"] for e in turn["campaign"]["transcript"]] == ["Mestre", "Amora", "Amora", "Nara", "Nara"]
                assert turn["campaign"]["links"][0]["distance"] == "near"
                amora = turn["campaign"]["characters"][0]
                next_turn = data("POST", route + "/turn", {"text":"A janela continua fechada.",
                            "kind":"direction", "auto":True, "remote_processing_allowed":True})
                assert next_turn["warnings"] == ["RPG_ACTOR_INVALID_PERSPECTIVE"]
                assert next_turn["actor_errors"] == [{"speaker_id":amora["id"], "code":"RPG_ACTOR_INVALID_PERSPECTIVE"}]
                trail = data("GET", route)["campaign"]["transcript"]
                assert trail == next_turn["campaign"]["transcript"]
                assert [e["name"] for e in trail] == ["Mestre", "Amora", "Amora", "Nara", "Nara",
                                                       "Mestre", "Nara", "Nara"]
                assert all("decide fugir" not in e["text"] for e in trail)
                assert not (prod/"continuity-v1.sqlite3").exists()
                home = data("POST", root, {"name":"Chegada em casa"})["campaign"]
                home_route = root + "/" + home["id"]
                data("POST", home_route + "/characters", {"name":"Amora", "template":"amora"})
                data("POST", home_route + "/turn", {
                    "text":"Cheguei em casa depois de um longo dia de trabalho.",
                    "kind":"direction", "auto":True, "remote_processing_allowed":True})
                continued = data("POST", home_route + "/turn", {"auto": True, "remote_processing_allowed": True})
                assert continued["warnings"] == []
                assert [x["text"] for x in continued["campaign"]["transcript"]] == [
                    "Cheguei em casa depois de um longo dia de trabalho.",
                    "Pai! Que bom que você chegou. Estou tão feliz que você está em casa.",
                    "Quer me contar como foi seu dia?",
                ]
                assert data("GET", home_route)["campaign"]["transcript"] == continued["campaign"]["transcript"]
                # Start a second isolated lab, so the production-style 20-write
                # per-peer guard stays on without counting the preceding cases.
                stop(main)
                stop(pilot)
                pilot = launch(Path(work, "director-pilot"), PILOT_PORT, gateway=False)
                ready(pilot, f"http://127.0.0.1:{PILOT_PORT}")
                main = launch(Path(work, "director-main"), front_port, gateway=True)
                ready(main, base)
                headers = {"Authorization": "Bearer " + issue_operator_token(DEV, SystemClock())}
                kitchen = data("POST", root, {"name":"Depois da tempestade"})["campaign"]
                kitchen_route = root + "/" + kitchen["id"]
                for template in ("amora", "king"):
                    data("POST", kitchen_route + "/characters", {"template":template, "name":template.capitalize(), "control":"ai"})
                first = data("POST", kitchen_route + "/turn", {
                    "text":"A cozinha está escura após a tempestade.",
                    "kind":"direction", "auto":True, "remote_processing_allowed":True})
                assert [x["name"] for x in first["campaign"]["transcript"]] == ["Mestre", "Amora", "King"]
                for _ in range(2):
                    later = data("POST", kitchen_route + "/turn", {
                        "auto":True, "scene_director":True, "remote_processing_allowed":True})
                    assert later["warnings"] == []
                entries = later["campaign"]["transcript"]
                assert [x["name"] for x in entries] == ["Mestre", "Amora", "King", "Mestre", "King", "Amora", "Mestre", "Amora", "King"]
                assert [x["origin"] for x in entries if x["name"] == "Mestre"] == ["human", "director", "director"]
                assert "balde" in entries[-2]["text"]
                assert not any(x["text"].startswith("Ah, eu não consigo") for x in entries)
                assert data("GET", kitchen_route)["campaign"]["transcript"] == entries
                print("Private RPG table: BK, map, viewpoint, homecoming, director, two actors and rolling echo passed.")
                print("Private HTTP pilot: anonymous/admin denied; BK Passcode narration, separate journal and restart passed.")
        finally:
            stop(pilot)
            if main is not None:
                stop(main)
