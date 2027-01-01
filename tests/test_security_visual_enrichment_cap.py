"""The detached sticker queue has a distinct, bounded authenticated envelope."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import random

import pytest
from PIL import Image

from test_security_visual_inbound_cap import cloud_messaging
from test_visual_enrichment_service_ch2 import FakeAnalyzer, _message, _observe, _sticker

PATH = "/v1/messaging/worker/visual/content"
MIB = 1024 * 1024


def _png() -> bytes:
    # Synthetic, deterministic, incompressible pixels; ordinary physical-size PNG.
    image = Image.frombytes("RGB", (480, 480), random.Random(413).randbytes(480 * 480 * 3))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _gif() -> bytes:
    rng = random.Random(414)
    frames = [Image.frombytes("RGB", (480, 480), rng.randbytes(480 * 480 * 3)) for _ in range(2)]
    buf = io.BytesIO()
    frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return buf.getvalue()


@pytest.mark.parametrize("animated", [False, True])
@pytest.mark.parametrize("remote_allowed", [False, True])
def test_valid_large_sticker_reaches_service_and_respects_consent(cloud_messaging, animated, remote_allowed):
    core, client, headers = cloud_messaging
    service = core.messaging.visual_enrichment
    analyzer = FakeAnalyzer()
    service.analyzer = analyzer
    _observe(core, service, _message(_sticker(format_type=4 if animated else 1),
                                     remote_processing_allowed=remote_allowed))
    claim = client.get("/v1/messaging/worker/visual?platform=discord", headers=headers).json()["work"][0]
    source = _gif() if animated else _png()
    payload = {k: claim[k] for k in (
        "platform", "account_scope", "scope_id", "kind", "native_id", "expected_fingerprint", "claim_token")}
    payload.update(content_mime="image/gif" if animated else "image/png",
                   content_base64=base64.b64encode(source).decode())
    storyboard = _png()
    if animated:
        payload.update(temporal_kind="gif", temporal_storyboard_base64=base64.b64encode(storyboard).decode())
    raw = json.dumps(payload, ensure_ascii=False).encode()
    assert 256 * 1024 < len(raw) < 3 * MIB
    assert len(source) <= MIB and len(storyboard) <= MIB

    response = client.post(PATH, headers={**headers, "Content-Type": "application/json"}, content=raw)
    assert response.status_code == 200
    result = response.json()
    assert result["content_fingerprint"] == hashlib.sha256(source).hexdigest()
    if remote_allowed:
        assert result["status"] == "enriched"
        assert analyzer.calls == 1
        assert analyzer.seen == [(storyboard if animated else source, "image/png")]
        replay = client.post(PATH, headers={**headers, "Content-Type": "application/json"}, content=raw)
        assert replay.status_code == 200 and replay.json()["status"] == "reused"
        assert analyzer.calls == 1
    else:
        assert result["status"] == "deferred"
        assert result["reason_code"] == "REMOTE_PROCESSING_DENIED"
        assert analyzer.calls == 0


def test_full_schema_budget_reaches_validation(cloud_messaging):
    _, client, headers = cloud_messaging
    encoded = base64.b64encode(b"x" * MIB).decode()
    # Deliberately incomplete envelope, must be rejected by schema, not body cap.
    raw = json.dumps({"content_base64": encoded, "temporal_storyboard_base64": encoded}).encode()
    assert len(raw) < 3 * MIB
    result = client.post(PATH, content=raw, headers={**headers, "Content-Type": "application/json"})
    assert result.status_code == 422


@pytest.mark.parametrize("path,method,role,expected", [
    (PATH, "POST", "admin", 413),
    (PATH, "POST", "none", 401),
    (PATH, "PUT", "messaging", 403),
    (PATH + "/other", "POST", "messaging", 413),
    ("/v1/messaging/worker/visual/defer", "POST", "messaging", 413),
])
def test_visual_cap_is_not_a_general_body_limit(cloud_messaging, path, method, role, expected):
    core, client, headers = cloud_messaging
    headers = dict(headers)
    if role == "admin":
        headers["Authorization"] = "Bearer " + core.secrets.get("LOCAL_API_TOKEN")
    elif role == "none":
        headers.pop("Authorization")
    result = client.request(method, path, content=b"x" * (256 * 1024 + 1),
                            headers={**headers, "Content-Type": "application/json"})
    assert result.status_code == expected


def test_visual_cap_rejects_declared_oversize(cloud_messaging):
    _, client, headers = cloud_messaging
    result = client.post(PATH, content=b"{}", headers={**headers, "Content-Length": str(3 * MIB + 1)})
    assert result.status_code == 413
    assert result.json() == {"detail": "body too large"}


@pytest.mark.asyncio
async def test_visual_cap_rejects_streamed_oversize(cloud_messaging):
    import httpx
    _, client, headers = cloud_messaging
    emitted = 0

    async def chunks():
        nonlocal emitted
        for _ in range(5):
            emitted += 1
            yield b"x" * MIB

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                 base_url="https://amora.example") as direct:
        result = await direct.post(PATH, content=chunks(), headers=headers)
    assert result.status_code == 413
    assert emitted == 4


def test_disabled_sticker_vision_preserves_pending_and_inflight_claims(cloud_messaging, monkeypatch):
    from datetime import timedelta

    import httpx
    from amora.messaging import MessagingPlatform
    from amora.messaging.groq_vision import GroqQwenVisionAnalyzer
    from amora.messaging.visual_routes import configure_visual_analyzer

    core, client, headers = cloud_messaging
    service = core.messaging.visual_enrichment
    core.secrets.set("GROQ_API_KEY", "synthetic-not-real")
    monkeypatch.delenv("AMORA_ENABLE_GROQ_STICKER_VISION", raising=False)
    assert configure_visual_analyzer(core) is False

    async def fail_external_post(*args, **kwargs):
        raise AssertionError("remote HTTP forbidden")
    monkeypatch.setattr(httpx.AsyncClient, "post", fail_external_post)
    _observe(core, service, _message(_sticker(), remote_processing_allowed=True))
    claim_path = "/v1/messaging/worker/visual?platform=discord"
    for _ in range(3):
        result = client.get(claim_path, headers=headers)
        assert result.status_code == 200 and result.json() == {"work": []}

    # Opt-in only after verification; the original pending record is still there.
    monkeypatch.setenv("AMORA_ENABLE_GROQ_STICKER_VISION", "1")
    assert configure_visual_analyzer(core) is True
    assert isinstance(service.analyzer, GroqQwenVisionAnalyzer)
    claim = client.get(claim_path, headers=headers).json()["work"][0]
    key = dict(platform=MessagingPlatform.DISCORD, account_scope=claim["account_scope"],
               scope_id=claim["scope_id"], kind=claim["kind"], native_id=claim["native_id"])
    before = service.memory.get(**key)
    assert before is not None and before.visual_claimed_until is not None

    # A claim issued before the halt is not dropped or sent to a paid provider.
    monkeypatch.setenv("AMORA_ENABLE_GROQ_STICKER_VISION", "0")
    assert configure_visual_analyzer(core) is False
    source = _png()
    payload = {k: claim[k] for k in (
        "platform", "account_scope", "scope_id", "kind", "native_id",
        "expected_fingerprint", "claim_token")}
    payload.update(content_mime="image/png", content_base64=base64.b64encode(source).decode())
    response = client.post(PATH, headers=headers, json=payload)
    assert response.status_code == 200
    assert response.json()["status"] == "deferred"
    assert response.json()["reason_code"] == "VISUAL_ANALYZER_UNAVAILABLE"
    deferred = service.memory.get(**key)
    assert deferred.fingerprint == before.fingerprint
    assert deferred.semantic_revision == before.semantic_revision
    assert deferred.content_fingerprint == hashlib.sha256(source).hexdigest()
    assert deferred.visual_claimed_until is None
    assert core.secrets.get("GROQ_API_KEY") == "synthetic-not-real"

    # Time and resumption do not lose the record or require a duplicate message.
    service.memory.clock.advance(timedelta(seconds=61))
    assert client.get(claim_path, headers=headers).json() == {"work": []}
    monkeypatch.setenv("AMORA_ENABLE_GROQ_STICKER_VISION", "1")
    assert configure_visual_analyzer(core) is True
    recovered = client.get(claim_path, headers=headers).json()["work"][0]
    assert recovered["native_id"] == claim["native_id"]
    assert recovered["expected_fingerprint"] == claim["expected_fingerprint"]
    assert recovered["claim_token"] != claim["claim_token"]
