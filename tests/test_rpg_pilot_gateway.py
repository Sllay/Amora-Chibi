from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx
import pytest

from amora.continuity import pilot_gateway
from amora.operator_auth import issue_operator_token

MASTER = "synthetic-dev-master-" + "a" * 32
ADMIN = "synthetic-primary-admin-" + "b" * 32
INTERNAL = "synthetic-loopback-" + "c" * 32
ID = "8894b926-fc29-4c5f-a3d1-032a3e79a3b4"
PREFIX = "/v1/operator/rpg-pilot"
CLOCK = SimpleNamespace(now=lambda: datetime(2026, 12, 8, tzinfo=timezone.utc))


@pytest.fixture
def gateway(monkeypatch):
    monkeypatch.setenv("AMORA_MODE", "cloud")
    monkeypatch.setenv("AMORA_DEV_MASTER_KEY", MASTER)
    monkeypatch.setenv("AMORA_RPG_PILOT_INTERNAL_TOKEN", INTERNAL)
    app = FastAPI()
    pilot_gateway.register_pilot_gateway(app, lambda: ADMIN, CLOCK)
    @app.middleware("http")
    async def role_for_test(request: Request, call_next):
        request.state.security_role = request.headers.get("x-fixture-role")
        return await call_next(request)

    calls = []
    def upstream(request):
        calls.append(request)
        return httpx.Response(200, json={"continuity_reply": {"text": "fixture"}})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(pilot_gateway.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(upstream), **kwargs))
    owner = {"Authorization": "Bearer " + issue_operator_token(MASTER, CLOCK), "x-fixture-role": "operator"}
    with TestClient(app, follow_redirects=False) as client:
        yield client, owner, calls


def test_owner_only_and_internal_credential_not_forwarded(gateway):
    client, owner, calls = gateway
    path = PREFIX + "/v1/web/utterance"
    assert client.post(path, json={"text":"Oi"}).status_code == 403
    for role, secret in [("operator", ADMIN), ("web", MASTER), ("admin", MASTER), ("messaging", MASTER)]:
        assert client.post(path, headers={"Authorization":"Bearer " + issue_operator_token(secret, CLOCK),
                                         "x-fixture-role":role}, json={"text":"Oi"}).status_code == 403
    assert not calls
    response = client.post(path, headers=owner | {"x-forwarded-for":"203.0.113.7"},
                           json={"text":"Crie uma cena", "continuity_only":False})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    [req] = calls
    assert str(req.url) == "http://127.0.0.1:18765/v1/web/utterance"
    assert req.headers["authorization"] == f"Bearer {INTERNAL}"
    assert "x-forwarded-for" not in req.headers
    assert b'"continuity_only": true' in req.content


def test_exact_allowlist_and_isolated_payload(gateway):
    client, owner, calls = gateway
    for path in ["/v1/memory", "/v1/continuity/legacy/rebuild", "/v1/pairing/redeem",
                 "/v1/web/utterance/stream", "/v1/web/utterance?x=1"]:
        assert client.post(PREFIX + path, headers=owner).status_code == 404
    path = PREFIX + "/v1/web/utterance"
    assert client.post(path, headers=owner, json={"text":"Oi", "speaker_id":"other"}).status_code == 422
    assert client.post(path, headers=owner, content="x" * 16385).status_code == 413
    assert not calls
    assert client.get("/web/rpg-pilot").headers["location"] == "/web/continuity.html?pilot=1"
    assert client.post(PREFIX + f"/v1/continuity/campaigns/{ID}/characters/{ID}/recall",
                       headers=owner, json={"query":"chave"}).status_code == 200


def test_not_registered_without_supervisor(monkeypatch):
    monkeypatch.setenv("AMORA_MODE", "cloud")
    monkeypatch.delenv("AMORA_RPG_PILOT_INTERNAL_TOKEN", raising=False)
    app = FastAPI()
    pilot_gateway.register_pilot_gateway(app, lambda: ADMIN, CLOCK)
    assert TestClient(app).get("/web/rpg-pilot").status_code == 404


def test_cloud_core_real_security_middleware_and_no_main_fallback(tmp_path, monkeypatch):
    from amora.api import create_api
    from amora.app import AmoraCore
    from amora.security import issue_browser_token
    from amora.time import SimulatedClock

    for k, v in {
        "AMORA_HOME": str(tmp_path / "production-fixture"),
        "AMORA_MODE": "cloud",
        "AMORA_PUBLIC_ORIGINS": "https://amora.example",
        "AMORA_DURABLE_FILESYSTEM": "true",
        "AMORA_SECRET_LOCAL_API_TOKEN": ADMIN,
        "AMORA_DEV_MASTER_KEY": MASTER,
        "AMORA_RPG_PILOT_INTERNAL_TOKEN": INTERNAL,
    }.items():
        monkeypatch.setenv(k, v)
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(200, json={"continuity_reply": {"text": "lab"}})
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    make_client = httpx.AsyncClient
    try:
        with TestClient(create_api(core), base_url="https://amora.example", follow_redirects=False) as client:
            monkeypatch.setattr(pilot_gateway.httpx, "AsyncClient",
                lambda **kw: make_client(transport=httpx.MockTransport(handler), **kw))
            path = PREFIX + "/v1/web/utterance"
            def headers(token, origin="https://amora.example"):
                return {"Authorization": "Bearer " + token, "Origin": origin}

            owner = issue_operator_token(MASTER, core.clock)
            paired = issue_operator_token(ADMIN, core.clock)
            web = issue_browser_token(MASTER, core.clock, "web")
            assert client.get("/web/rpg-pilot").status_code == 303
            assert client.post(path, headers={"Origin": "https://amora.example"}, json={"text":"A"}).status_code == 401
            for bad in (paired, web, ADMIN, MASTER):
                assert client.post(path, headers=headers(bad), json={"text":"A"}).status_code in {401, 403}
            assert client.post(path, headers=headers(owner, "https://wrong.example"),
                               json={"text":"A"}).status_code == 403
            direct = client.post("/v1/web/utterance", headers=headers(owner),
                                 json={"text":"A", "continuity_only":True})
            assert direct.status_code == 403
            assert not calls
            assert client.post(path, headers=headers(owner), json={"text":"A"}).json() == {
                "continuity_reply":{"text":"lab"}}
            assert len(calls) == 1
            monkeypatch.setenv("AMORA_DEV_MASTER_KEY", "synthetic-rotated-key-" + "q" * 32)
            assert client.post(path, headers=headers(owner), json={"text":"A"}).status_code == 401
            assert len(calls) == 1
    finally:
        core.close()
