"""C3 operator People request → canonical graph → private Discord DM (offline)."""
from __future__ import annotations

import asyncio
import json
import socket

import pytest
from fastapi.testclient import TestClient

from amora.app import AmoraCore
from amora.api import create_api
from amora.cognition import CognitiveRequest
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.events import PrivacyScope
from amora.messaging import ChannelType, MessagingPlatform
from amora.time import SimulatedClock
from test_operator_people_web import _cloud, _operator_headers, _web_headers
from test_platform_messaging_step2 import _bind_bk, _message

PATH = "/v1/operator/relationships"
OLD = {"source_id": "ENTITY_CHATGPT", "relation_type": "mother_of", "target_id": "ENTITY_AMORA"}
NEW = {**OLD, "source_id": "PERSON_URIEL"}


def _seed_fixture(core, client, headers):
    result = client.put("/v1/operator/people/PERSON_URIEL", headers=headers,
                        json={"profile": {"entity_id": "PERSON_URIEL", "canonical_name": "Uriel"}})
    assert result.status_code == 200, result.text
    active = client.get(PATH, headers=headers).json()["relationships"]
    old = next(x for x in active if all(x[k] == v for k, v in OLD.items()))
    return {**NEW, "observed_revision": old["revision"], "replaces": OLD,
            "confirm_revision": True, "mirror": False}


def _assert_active(client, headers, identifier):
    body = client.get(PATH, headers=headers).json()
    assert "history" not in body
    active = [x for x in body["relationships"]
              if x["relation_type"] == "mother_of" and x["target_id"] == "ENTITY_AMORA"]
    assert [x["source_id"] for x in active] == [identifier]
    return active[0]


@pytest.mark.asyncio
async def test_people_swap_survives_restart_and_reaches_only_private_dm(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        pytest.fail("real network call in synthetic DM")
    monkeypatch.setattr(socket.socket, "connect", no_network)
    core, client = _cloud(tmp_path, monkeypatch)
    try:
        _bind_bk(core)
        operator = _operator_headers(core, client)
        attempt = _seed_fixture(core, client, operator)
        assert client.put(PATH, headers=operator, json={**attempt, "confirm_revision": False}).status_code == 409
        assert client.put(PATH, headers=operator, json={**attempt, "observed_revision": "stale"}).status_code == 409
        _assert_active(client, operator, "ENTITY_CHATGPT")
        result = client.put(PATH, headers=operator, json=attempt)
        assert result.status_code == 200, result.text
        assert result.json()["relationship"]["supersedes_id"] == attempt["observed_revision"]
        assert client.put(PATH, headers=operator, json=attempt).status_code == 409
        _assert_active(client, operator, "PERSON_URIEL")
        history = client.get(f"{PATH}?include_history=true", headers=operator).json()["history"]
        assert any(x["source_id"] == "ENTITY_CHATGPT" and x["history_authorized"] for x in history)
        assert client.get(f"{PATH}?include_history=true", headers=_web_headers(core, client)).status_code == 403
    finally:
        client.close()
        core.close()

    again = AmoraCore.bootstrap(clock=SimulatedClock())
    assert again.identities.relationship("ENTITY_CHATGPT", "mother_of", "ENTITY_AMORA") is None
    assert again.identities.relationship("PERSON_URIEL", "mother_of", "ENTITY_AMORA") is not None
    captured = []

    class FakeProvider(InferwayCognitiveProvider):
        async def realize(self, context):
            mothers = [r for r in context.relationships if r["target"] == "ENTITY_AMORA"
                       and r["relation_type"] == "mother_of"]
            assert [(r["source"], r.get("source_name")) for r in mothers] == [("PERSON_URIEL", "Uriel")]
            assert "ENTITY_CHATGPT" not in json.dumps(context.relationships)
            captured.append(mothers)
            reply = f"Minha mãe é a {mothers[0]['source_name']}."
            return {"moves": [{"kind": context.dialogue_plan["response_moves"][0], "text": reply}],
                    "closing": "statement"}

    provider = FakeProvider({"INFERWAY_API_KEY": "synthetic"})
    again.cognition.register_provider(provider)
    rank = again.cognition.router.ranked_candidates
    monkeypatch.setattr(again.cognition.router, "ranked_candidates",
                        lambda *a, **kw: tuple(x for x in rank(*a, **kw)
                                               if x.name == provider.descriptor.name))
    group = again.cognition.compiler.compile(CognitiveRequest(
        text="Quem é a sua mãe?", speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
        session_id="c3-group", privacy_scope=PrivacyScope.PUBLIC, remote_processing_allowed=True,
        metadata={"surface": "platform_messaging", "platform": "discord", "channel_type": "group"},
    ))
    assert not any(r["source"] in {"PERSON_URIEL", "ENTITY_CHATGPT"} and r["relation_type"] == "mother_of"
                   for r in group.relationships)
    event = _message(again, actor_id="111111111111111111", message_id="c3-private",
                     channel_type=ChannelType.DM, conversation_id="c3",
                     text="Quem é a sua mãe?").model_copy(update={
                         "privacy_scope": PrivacyScope.PERSONAL, "remote_processing_allowed": True})
    app = create_api(again)
    async with app.router.lifespan_context(app):
        await again.messaging.receive(event)
        store = again.messaging_store
        oid = again.messaging._outbound_id(event)
        for _ in range(500):
            row = store.get_outbound(oid)
            if row is not None:
                break
            await asyncio.sleep(.002)
        assert row is not None and row.text == "Minha mãe é a Uriel."
        assert len(captured) == 1
        claimed, = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
        assert claimed.id == oid
        assert store.ack_outbound(oid, sent=True, external_message_id="999999999999999999")
        assert store.get_outbound(oid).status.value == "sent"


def test_swap_rolls_back_if_new_revision_cannot_be_written(tmp_path, monkeypatch):
    core, client = _cloud(tmp_path, monkeypatch)
    try:
        operator = _operator_headers(core, client)
        attempt = _seed_fixture(core, client, operator)
        with core.database._lock, core.database._conn:
            core.database._conn.execute("""
                CREATE TEMP TRIGGER c3_write_fault BEFORE INSERT ON relationship_revisions
                WHEN NEW.source_id = 'PERSON_URIEL'
                BEGIN SELECT RAISE(ABORT, 'synthetic C3 write failure'); END
            """)
        fault_client = TestClient(client.app, base_url="https://amora.example", raise_server_exceptions=False)
        try:
            assert fault_client.put(PATH, headers=operator, json=attempt).status_code == 500
        finally:
            fault_client.close()
        active = _assert_active(client, operator, "ENTITY_CHATGPT")
        assert active["revision"] == attempt["observed_revision"]
        assert not client.get(f"{PATH}?include_history=true", headers=operator).json()["history"]
    finally:
        client.close()
        core.close()
