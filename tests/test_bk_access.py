from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from amora.api import create_api
from amora.app import AmoraCore
from amora.bk_access import COOKIE, LOCK_SECONDS, _attempt
from amora.continuity import pilot_gateway
from amora.operator_auth import issue_operator_token
from amora.time import SimulatedClock


PIN = "009381"  # fixture only; the first zeroes are significant
MASTER = "synthetic-master-for-owner-enrollment-xxxxxxxx"
ADMIN = "synthetic-primary-admin-yyyyyyyyyyyyyyyyyyyy"
ORIGIN = "https://amora.example"
HEADERS = {"Origin": ORIGIN}
PATH = "/v1/bk-access"


def bearer(value):
    return {"Authorization": f"Bearer {value}", **HEADERS}


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    for name, value in {
        "AMORA_HOME": str(tmp_path / "fixture"),
        "AMORA_MODE": "cloud",
        "AMORA_PUBLIC_ORIGINS": ORIGIN,
        "AMORA_DURABLE_FILESYSTEM": "true",
        "AMORA_SECRET_LOCAL_API_TOKEN": ADMIN,
        "AMORA_DEV_MASTER_KEY": MASTER,
        "AMORA_RPG_PILOT_INTERNAL_TOKEN": "synthetic-internal-gateway-" + "b" * 28,
        "BK_PASSCODE": PIN,
    }.items():
        monkeypatch.setenv(name, value)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    app = create_api(core)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            yield core, client, app
    finally:
        core.close()


def enroll(core, client):
    response = client.post(PATH + "/enroll", headers=bearer(issue_operator_token(MASTER, core.clock)), json={})
    assert response.status_code == 200
    cookie = response.headers["set-cookie"].lower()
    assert all(flag in cookie for flag in ("secure", "httponly", "samesite=strict", "path=/v1/bk-access"))
    assert PIN not in response.text
    assert MASTER not in response.text


def unlock(client, role="operator", pin=PIN, headers=HEADERS):
    return client.post(PATH + "/unlock", headers=headers, json={"pin": pin, "role": role})


def test_bk_passcode_web_dev_and_rpg_use_existing_scopes(app_client, monkeypatch):
    core, client, _ = app_client
    calls = []
    def upstream(req):
        calls.append(req)
        return httpx.Response(200, json={"continuity_reply": {"text": "Fixture de RPG"}})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(pilot_gateway.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(upstream), **kwargs))

    assert unlock(client).status_code == 403
    for bad in (PIN, ADMIN, issue_operator_token(ADMIN, core.clock)):
        assert client.post(PATH + "/enroll", json={}, headers=bearer(bad)).status_code == 403
    enroll(core, client)
    assert unlock(client, headers={}).status_code == 403
    assert unlock(client, headers={"Origin": "https://wrong.example"}).status_code == 403
    assert unlock(client, pin=PIN.lstrip("0")).status_code == 401

    web = bearer(unlock(client, role="web").json()["token"])
    operator = bearer(unlock(client).json()["token"])
    path = "/v1/operator/rpg-pilot/v1/web/utterance"
    assert client.get("/v1/web/state", headers=web).status_code == 200
    assert client.get("/v1/operator/people", headers=operator).status_code == 200
    assert client.get("/v1/web/state", headers=operator).status_code == 403
    assert client.get("/v1/operator/people", headers=bearer(PIN)).status_code == 401
    assert client.post(path, json={"text": "Cena"}, headers=web).status_code == 403
    response = client.post(path, json={"text": "Cena"}, headers=operator)
    assert response.status_code == 200
    assert len(calls) == 1
    assert calls[0].headers["authorization"] != operator["Authorization"]
    assert client.post(PATH + "/enroll", json={}, headers=operator).status_code == 403

    monkeypatch.setenv("BK_PASSCODE", "123456789" * 12)
    assert unlock(client).status_code == 403
    assert client.get("/v1/operator/people", headers=operator).status_code == 401
    enroll(core, client)
    assert unlock(client, pin="123456789" * 12).status_code == 200
    assert client.post(PATH + "/forget", json={}, headers=HEADERS).status_code == 200
    assert unlock(client, pin="123456789" * 12).status_code == 403


def test_bk_lockout_survives_store_reopen_and_does_not_disable_master(app_client):
    core, client, _ = app_client
    for _ in range(8):
        assert unlock(client).status_code == 403  # unknown browsers cannot use up the budget
    enroll(core, client)
    for _ in range(5):
        assert unlock(client, pin="123000").status_code == 401
    assert unlock(client).status_code == 429
    now = int(core.clock.now().timestamp())
    path = core.paths.cache / "bk-passcode.sqlite3"
    assert _attempt(path, now + 1, True) == 429
    assert client.get("/v1/operator/people", headers=bearer(issue_operator_token(MASTER, core.clock))).status_code == 200
    assert _attempt(path, now + LOCK_SECONDS + 1, True) == 200


def test_bk_preview_ticket_requires_live_preview_and_is_not_basic(app_client, monkeypatch, tmp_path):
    core, client, app = app_client
    assert unlock(client, role="preview").status_code == 403
    enroll(core, client)
    assert unlock(client, role="preview").status_code == 404
    app.state.visual_preview_status = "ready"
    app.state.visual_preview_root = tmp_path
    monkeypatch.setenv("AMORA_VISUAL_V5_PREVIEW_PASSWORD", "p" * 32)
    headers = {**HEADERS, "X-Amora-Prism": "1"}
    assert client.post("/avatar/v5/prism-link", headers=headers).status_code == 401
    assert unlock(client, role="preview").status_code == 200
    assert client.post("/avatar/v5/prism-link", headers=headers).status_code == 200
    monkeypatch.setenv("BK_PASSCODE", PIN + "1")
    assert client.post("/avatar/v5/prism-link", headers=headers).status_code == 401


def test_invalid_or_missing_pin_does_not_change_master_auth(app_client, monkeypatch):
    core, client, _ = app_client
    token = bearer(issue_operator_token(MASTER, core.clock))
    for malformed in ("", "12345", "１２３４５６", "123456 "):
        monkeypatch.setenv("BK_PASSCODE", malformed)
        assert client.post(PATH + "/enroll", headers=token, json={}).status_code == 404
        assert client.get("/v1/operator/people", headers=token).status_code == 200
