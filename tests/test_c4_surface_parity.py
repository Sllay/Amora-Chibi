"""Same Core-owned plan across paired Web and verified Discord DM."""
from __future__ import annotations

import asyncio
import socket

import pytest
from fastapi.testclient import TestClient

from amora import __version__
from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition import CognitiveRequest
from amora.cognition.providers_inferway import InferwayCognitiveProvider
from amora.events import PrivacyScope
from amora.messaging import ChannelType, MessagingPlatform
from amora.time import SimulatedClock
from test_c3_canonical_relationship import PATH, _seed_fixture
from test_operator_people_web import _cloud, _operator_headers, _web_headers
from test_platform_messaging_step2 import _bind_bk, _message


def _slot(context):
    return [(r["source"], r.get("source_name")) for r in context.relationships
            if r["target"] == "ENTITY_AMORA" and r["relation_type"] == "mother_of"]


def test_pair_web_and_discord_use_one_plan_after_relationship_edit(tmp_path, monkeypatch):
    def forbid_network(*args, **kwargs):
        pytest.fail("unexpected network call in parity fixture")
    monkeypatch.setattr(socket.socket, "connect", forbid_network)
    monkeypatch.setenv("AMORA_SOCIAL_EXPRESSION_PROFILE", "core-v1")
    core, client = _cloud(tmp_path, monkeypatch)
    try:
        _bind_bk(core)
        operator = _operator_headers(core, client)
        change = _seed_fixture(core, client, operator)
        assert client.put(PATH, headers=operator, json=change).status_code == 200
    finally:
        client.close()
        core.close()

    core = AmoraCore.bootstrap(clock=SimulatedClock())
    observed = []
    text = "Quem é a sua mãe?"
    actor = "111111111111111111"

    class FakeInferway(InferwayCognitiveProvider):
        async def realize(self, context):
            plan = context.dialogue_plan
            slot = _slot(context)
            observed.append((context.expression_profile, context.speaker_id, context.target_id,
                             plan["act"], plan["ask_followup"], plan["response_moves"], slot))
            assert slot == [("PERSON_URIEL", "Uriel")]
            return {"moves": [{"kind": plan["response_moves"][0], "text": f"Minha mãe é a {slot[0][1]}."}],
                    "closing": "statement"}

    provider = FakeInferway({"INFERWAY_API_KEY": "synthetic"})
    core.cognition.register_provider(provider)
    rank = core.cognition.router.ranked_candidates
    monkeypatch.setattr(core.cognition.router, "ranked_candidates",
                        lambda *args, **kwargs: tuple(
                            item for item in rank(*args, **kwargs)
                            if item.name == provider.descriptor.name))
    app = create_api(core)
    with TestClient(app, base_url="https://amora.example") as client:
        headers = _web_headers(core, client)
        assert client.get("/v1/web/state").status_code == 401
        state = client.get("/v1/web/state", headers=headers).json()["experience"]
        assert state == {"core_version": __version__, "expression_profile": "core-v1",
                         "people_catalog_revision": core.profiles.catalog_revision}
        data = {"text": text, "session_id": "c4-web", "remote_processing_allowed": True, "test_mode": True}
        for endpoint in ("/v1/web/utterance", "/v1/web/utterance/stream"):
            assert client.post(endpoint, headers=headers, json={**data, "speaker_id": "PERSON_LUCAS"}).status_code == 403
        raw = client.post("/v1/web/utterance", headers=headers, json=data)
        assert raw.status_code == 200, raw.text
        web = raw.json()["reply_queued"]
        assert web["display_text"] == "Minha mãe é a Uriel."
        assert web["metadata"]["speech_delivery_unit"] == "cognitive_turn"
        turn = web["metadata"]["cognitive_turn_id"]
        path = f"/v1/conversation/next?device_id=WEB_SAFARI&cognitive_turn_id={turn}"
        claimed = client.get(path, headers=headers).json()["utterance"]
        assert claimed["id"] == web["id"]
        failure = client.post(f"/v1/conversation/utterances/{web['id']}/ack", headers=headers,
                              json={"spoken": False, "reason": "tts_fixture_failed"}).json()
        assert failure["delivery_failed"]
        assert failure["utterance"]["display_text"] == web["display_text"]
        assert client.get(path, headers=headers).json()["utterance"] is None

        async def dm():
            event = _message(core, actor_id=actor, message_id="c4-dm", channel_type=ChannelType.DM,
                             conversation_id="c4-dm", text=text).model_copy(update={
                                 "privacy_scope": PrivacyScope.PERSONAL, "remote_processing_allowed": True})
            await core.messaging.receive(event)
            store = core.messaging_store
            oid = core.messaging._outbound_id(event)
            for _ in range(500):
                row = store.get_outbound(oid)
                if row is not None:
                    break
                await asyncio.sleep(.002)
            assert row is not None and row.text == web["display_text"]
            claimed, = store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary")
            assert claimed.id == oid
            assert store.ack_outbound(oid, sent=True, external_message_id="999999999999999999")
            await core.messaging.receive(event)
            assert store.claim_outbound(platform=MessagingPlatform.DISCORD, account_scope="primary") == ()

        client.portal.call(dm)
        assert len(observed) == 2 and observed[0] == observed[1]
        # Client-provided metadata is not the route-verified private Web authority.
        unbound = core.cognition.compiler.compile(CognitiveRequest(
            text=text, speaker_id="PERSON_BK", target_id="ENTITY_AMORA",
            session_id="unbound", metadata={"speech_device_id": "WEB_SAFARI", "web_text_authority": "paired_owner"},
        ))
        assert _slot(unbound) == []
