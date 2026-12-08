"""Regression: authenticated image transport must not be blocked by the 256 KiB gate.

Privacy boundaries are preserved: only messaging service POST inbound gains a
5 MiB JSON envelope; every other route and principal retains existing caps.
"""
from __future__ import annotations

from base64 import b64encode
import json

import pytest
from fastapi.testclient import TestClient

from amora.app import AmoraCore
from amora.api import create_api
from amora.time import SimulatedClock


@pytest.fixture
def cloud_messaging(tmp_path, monkeypatch):
    monkeypatch.setenv("AMORA_HOME", str(tmp_path))
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    monkeypatch.setenv("AMORA_MODE", "cloud")
    monkeypatch.setenv("AMORA_PUBLIC_ORIGINS", "https://amora.example")
    token = "messaging-worker-private-test-token-" + "x" * 40
    monkeypatch.setenv("AMORA_MESSAGING_SERVICE_TOKEN", token)
    app = create_api(core)
    with TestClient(app, base_url="https://amora.example") as client:
        yield core, client, {"Authorization": "Bearer " + token}
    core.close()


def test_2_8mb_safe_base64_preview_reaches_schema_validation(cloud_messaging):
    _, client, service = cloud_messaging
    path = "/v1/messaging/worker/inbound"
    # Represents an image-bearing worker request; avoid recording actual art.
    # Large original images go by URL; only <=2.8 MB preview goes via Base64.
    image_base64 = b64encode(b"\x00" * 2_800_000)
    payload = (
        b'{"incoming_image":{"attachment_id":"123456789012345678",'
        b'"content_mime":"image/png","content_base64":"'
        + image_base64 + b'"}}'
    )
    assert 3_733_336 < len(payload) < 5 * 1024 * 1024

    # The incomplete model must be rejected by Pydantic (422), not by the
    # pre-routing size guard (413). No perception API call is made.
    response = client.post(
        path, content=payload,
        headers={**service, "Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "invalid request"}


def test_core_rejects_ineligible_original_url_but_accepts_bound_webp_preview(cloud_messaging):
    _, client, worker_headers = cloud_messaging
    path = "/v1/messaging/worker/inbound"
    channel = "123456789012345678"
    attachment = "987654321098765432"
    # Benign 1x1 WebP preview; the test sender is unknown, so perception
    # cannot contact a provider. This tests the actual authenticated API.
    preview = "UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA"
    inbound = {
        "platform": "discord", "account_scope": "primary",
        "conversation_id": channel, "message_id": "111111111111111111",
        "channel_type": "dm",
        "sender_identifiers": [{"identifier_type": "discord_user_id",
                                "external_actor_id": "222222222222222222"}],
        "text": "Describe a synthetic image.",
        "timestamp": "2026-11-16T10:00:00Z", "remote_processing_allowed": True,
        "attachments": [{"attachment_id": attachment, "media_type": "image/png",
                         "filename": "synthetic.png", "size_bytes": 4 * 1024 * 1024}],
        "incoming_image": {
            "attachment_id": attachment, "content_mime": "image/webp",
            "content_base64": preview,
            "source_url": f"https://cdn.discordapp.com/attachments/{channel}/{attachment}/"
                          "synthetic.png?ex=aaaa&is=bbbb&hm=cccc&format=webp",
        },
    }
    bad = client.post(path, headers=worker_headers, json=inbound)
    assert bad.status_code == 422
    assert bad.json() == {"detail": "invalid request"}
    del inbound["incoming_image"]["source_url"]
    good = client.post(path, headers=worker_headers, json=inbound)
    assert good.status_code == 200
    assert good.json()["decision"]["action"] == "quarantine"


@pytest.mark.parametrize("kind", ["wrong_role", "wrong_path", "wrong_method", "no_auth"])
def test_large_body_not_granted_to_other_routes_or_roles(cloud_messaging, kind):
    core, client, service = cloud_messaging
    headers = dict(service)
    path, method = "/v1/messaging/worker/inbound", "POST"
    if kind == "wrong_role":
        headers["Authorization"] = "Bearer " + core.secrets.get("LOCAL_API_TOKEN")
    elif kind == "wrong_path":
        path = "/v1/messaging/worker/inbound/other"
    elif kind == "wrong_method":
        method = "PUT"
    elif kind == "no_auth":
        headers.pop("Authorization")
    response = client.request(
        method, path,
        content=b"\x00" * (256 * 1024 + 1),
        headers={**headers, "Content-Type": "application/json"},
    )
    assert response.status_code == {"no_auth": 401, "wrong_method": 403}.get(kind, 413)


def test_messaging_inbound_has_finite_5_mib_cap(cloud_messaging):
    _, client, service = cloud_messaging
    response = client.post(
        "/v1/messaging/worker/inbound",
        content=b"{}",
        headers={**service, "Content-Length": str(5 * 1024 * 1024 + 1)},
    )
    assert response.status_code == 413
    assert response.json() == {"detail": "body too large"}


@pytest.mark.asyncio
async def test_chunked_image_payload_still_stops_on_5_mib(cloud_messaging):
    import httpx

    _, client, service = cloud_messaging
    emitted = 0

    async def chunks():
        nonlocal emitted
        for _ in range(7):
            emitted += 1
            yield b"z" * (1024 * 1024)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app),
        base_url="https://amora.example",
    ) as direct:
        result = await direct.post(
            "/v1/messaging/worker/inbound", content=chunks(), headers=service,
        )
    assert result.status_code == 413
    assert emitted == 6  # the sixth MiB crosses the 5 MiB cap


def test_other_endpoints_retain_original_256_kib_limit(cloud_messaging):
    core, client, _ = cloud_messaging
    admin = {"Authorization": "Bearer " + core.secrets.get("LOCAL_API_TOKEN")}
    response = client.post(
        "/v1/web/utterance",
        content=b"\x00" * (256 * 1024 + 1),
        headers=admin,
    )
    assert response.status_code == 413



def test_downstream_vision_413_is_observation_unavailable_not_inbound_http_413(
    cloud_messaging, monkeypatch,
):
    from amora.cognition.models import CognitiveResponsePlan
    from amora.messaging import ChannelType
    from amora.messaging.groq_vision import GroqVisionError
    from amora.messaging.models import AttachmentRef, InboundImageContent
    from test_platform_messaging_step2 import _bind_bk, _message

    core, client, service = cloud_messaging
    _bind_bk(core)
    calls = []

    class RejectingVision:
        available = True

        async def analyze(self, image, text):
            calls.append("vision")
            raise GroqVisionError("INCOMING_VISION_HTTP_413", "fixture", status_code=413)

    async def respond(request, **kwargs):
        observation = request.metadata["visual_observation"]
        calls.append((observation["status"], observation["failure_reason"]))
        return CognitiveResponsePlan(
            turn_id=request.turn_id, display_text="Imagem indisponível.",
            speech_text="Imagem indisponível.", provider="fixture", model="fixture",
        )

    core.messaging.incoming_vision = RejectingVision()
    monkeypatch.setattr(core.cognition, "respond_observed", respond)
    message = _message(
        core, message_id="worker-to-core-413-fixture", actor_id="111111111111111111",
        channel_type=ChannelType.DM, text="O que aparece na imagem?",
    ).model_copy(update={
        "remote_processing_allowed": True,
        "attachments": [AttachmentRef(attachment_id="987654321098765432", media_type="image/png")],
        "incoming_image": InboundImageContent(
            attachment_id="987654321098765432", content_mime="image/png",
            content_base64="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC3sAAAAASUVORK5CYII=",
        ),
    })
    path = "/v1/messaging/worker/inbound"
    body = message.model_dump(mode="json")
    first = client.post(path, headers=service, json=body)
    second = client.post(path, headers=service, json=body)
    assert first.status_code == second.status_code == 200
    assert first.json()["decision"]["action"] == "respond"
    assert second.json()["duplicate"] is True
    assert calls == ["vision", ("unavailable", "too_large")]
