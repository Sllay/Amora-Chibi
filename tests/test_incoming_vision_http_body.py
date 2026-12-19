"""Measure the inline request on loopback, including base64 and JSON."""
from __future__ import annotations

import base64
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from random import Random
from threading import Thread

import pytest
from PIL import Image, ImageDraw

from amora.messaging.groq_vision import GroqVisionError
from amora.messaging.incoming_vision import GroqIncomingImageVision, visual_failure_reason
from amora.messaging.models import InboundImageContent
from amora.messaging.nvidia_incoming_vision import NvidiaMistralIncomingImageVision
from amora.messaging.visual_authorization import VISUAL_AUTHORIZATION


@pytest.fixture
def limited_server():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            declared = int(self.headers["Content-Length"])
            wire = self.rfile.read(declared)
            payload = json.loads(wire)
            url = payload["messages"][0]["content"][1]["image_url"]["url"]
            # Simulate a CDN URL rejection separately from the inline body cap.
            status = 413 if declared > 3_500_000 or not url.startswith("data:") else 200
            received.append((declared, len(wire), status, url))
            reply = json.dumps({"choices": [{"message": {"content": json.dumps({
                "description": "Uma forma branca sobre fundo colorido.",
                "visible_text": [], "uncertainties": [], "confidence": 0.9,
            })}}]}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/vision", received
        finally:
            server.shutdown()
            thread.join()


def image_input(data, mime, *, source_url=None):
    return InboundImageContent(
        attachment_id="987654321098765432", content_mime=mime,
        content_base64=base64.b64encode(data).decode("ascii"), source_url=source_url,
    )


def noisy_photo(fmt):
    mode, size = ("RGBA", (845, 845)) if fmt != "JPEG" else ("RGB", (1820, 1200))
    photo = Image.frombytes(mode, size, Random(413).randbytes(size[0] * size[1] * len(mode)))
    # Visible high-contrast landmarks over real high-entropy image data.
    draw = ImageDraw.Draw(photo)
    draw.rectangle((0, 0, 100, 155), fill="white")
    draw.rectangle((0, size[1] - 155, 100, size[1] - 1), fill="black")
    with BytesIO() as buf:
        if fmt == "JPEG":
            photo.getexif()[274] = 6
            photo.save(buf, fmt, quality=96, exif=photo.getexif())
        elif fmt == "WEBP":
            photo.save(buf, fmt, lossless=True, method=1)
        else:
            photo.save(buf, fmt)
        return buf.getvalue()


@pytest.mark.asyncio
@pytest.mark.parametrize(("adapter", "fmt", "uses_url"), [
    (GroqIncomingImageVision, "PNG", False),
    (GroqIncomingImageVision, "JPEG", False),
    (GroqIncomingImageVision, "WEBP", False),
    (GroqIncomingImageVision, "PNG", True),
    (NvidiaMistralIncomingImageVision, "JPEG", False),
])
async def test_large_photo_fits_strict_http_body(limited_server, adapter, fmt, uses_url):
    endpoint, received = limited_server
    vision = adapter({"GROQ_API_KEY": "fixture", "NVIDIA_API_KEY": "fixture"})
    vision.endpoint = endpoint
    mime = "image/" + fmt.lower()
    data = noisy_photo(fmt)
    assert 2_630_000 < len(data) <= 2_800_000
    image = image_input(data, mime, source_url="https://cdn.example.invalid/synthetic" if uses_url else None)
    try:
        result = await vision.analyze(image, "O que você vê na foto?")
    finally:
        print(fmt, adapter.__name__, "binary", len(data),
              "wire (declared, actual, status)", [row[:3] for row in received])
    assert result["status"] == "analyzed"
    assert [row[2] for row in received] == ([413, 200] if uses_url else [200])
    declared, actual, _, url = received[-1]
    assert declared == actual <= 3_500_000
    assert url.startswith(f"data:{mime};base64,")
    sent = base64.b64decode(url.split(",", 1)[1])
    with Image.open(BytesIO(sent)) as resized:
        assert resized.format == fmt
        if fmt != "JPEG":
            assert resized.mode == "RGBA"
            assert 640 <= resized.width <= 845 and resized.width == resized.height
            assert sent != data
            assert resized.getchannel("A").getextrema()[0] < 180
            assert resized.getpixel((20, 20)) == (255, 255, 255, 255)
        else:
            assert resized.height > resized.width
            assert resized.getexif().get(274, 1) == 1
            assert resized.getpixel((20, 20))[0] < 20
            assert resized.getpixel((resized.width - 20, 20))[0] > 230


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_small_photo_is_transmitted_byte_for_byte(limited_server, fmt):
    endpoint, received = limited_server
    vision = GroqIncomingImageVision({"GROQ_API_KEY": "fixture"})
    vision.endpoint = endpoint
    with BytesIO() as buf:
        Image.new("RGB", (32, 24), "blue").save(buf, fmt)
        data = buf.getvalue()
    mime = f"image/{fmt.lower()}"
    image = image_input(data, mime)
    assert (await vision.analyze(image))["status"] == "analyzed"
    assert [row[3] for row in received] == [f"data:{mime};base64,{image.content_base64}"]


@pytest.mark.asyncio
async def test_revocation_during_resize_prevents_http_send(limited_server):
    endpoint, received = limited_server
    vision = GroqIncomingImageVision({"GROQ_API_KEY": "fixture"})
    vision.endpoint = endpoint
    checks = iter((True, False))

    async def guard():
        return next(checks)

    token = VISUAL_AUTHORIZATION.set(guard)
    try:
        with pytest.raises(GroqVisionError) as error:
            await vision.analyze(image_input(noisy_photo("PNG"), "image/png"))
        assert error.value.code == "INCOMING_VISION_AUTHORIZATION_LOST"
        assert received == []
    finally:
        VISUAL_AUTHORIZATION.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("cap_kind", ["decoded_pixels", "animated"])
async def test_impossible_inline_photo_stops_before_http(limited_server, monkeypatch, cap_kind):
    from amora.messaging import visual_http_body

    endpoint, received = limited_server
    vision = GroqIncomingImageVision({"GROQ_API_KEY": "fixture"})
    vision.endpoint = endpoint
    if cap_kind == "decoded_pixels":
        monkeypatch.setattr(visual_http_body, "MAX_RESIZE_PIXELS", 600_000)
        data = noisy_photo("PNG")
    else:
        size = (670, 670)
        rand = Random(413)
        frames = [Image.frombytes("RGB", size, rand.randbytes(670 * 670 * 3)) for _ in range(2)]
        with BytesIO() as buf:
            frames[0].save(buf, "PNG", save_all=True, append_images=frames[1:], duration=100)
            data = buf.getvalue()
    assert 2_630_000 < len(data) <= 2_800_000
    with pytest.raises(GroqVisionError) as error:
        await vision.analyze(image_input(data, "image/png"))
    assert error.value.status_code is None
    assert error.value.code == "INCOMING_VISION_INLINE_BODY_LIMIT"
    assert visual_failure_reason(error.value) == "too_large"
    assert received == []


@pytest.mark.asyncio
@pytest.mark.parametrize("can_fit", [True, False])
async def test_core_owner_dm_projects_only_observation_or_unavailable(
    limited_server, tmp_path, monkeypatch, can_fit,
):
    from amora.app import AmoraCore
    from amora.cognition.models import CognitiveResponsePlan
    from amora.messaging import ChannelType, RoutingAction, visual_http_body
    from amora.messaging.models import AttachmentRef
    from amora.time import SimulatedClock
    from test_platform_messaging_step2 import _bind_bk, _message

    endpoint, received = limited_server
    monkeypatch.setenv("AMORA_HOME", str(tmp_path / "amora"))
    monkeypatch.setenv("AMORA_DISCORD_IMAGE_VISION", "1")
    if not can_fit:
        monkeypatch.setattr(visual_http_body, "MAX_RESIZE_PIXELS", 600_000)
    core = AmoraCore.bootstrap(clock=SimulatedClock())
    try:
        _bind_bk(core)
        vision = GroqIncomingImageVision({"GROQ_API_KEY": "fixture"})
        vision.endpoint = endpoint
        core.messaging.incoming_vision = vision
        seen = []

        async def respond(request, **kwargs):
            seen.append(request)
            return CognitiveResponsePlan(
                turn_id=request.turn_id, display_text="Resposta sintética",
                speech_text="Resposta sintética", provider="fixture", model="fixture",
            )

        monkeypatch.setattr(core.cognition, "respond_observed", respond)
        image = image_input(noisy_photo("PNG"), "image/png")
        original = _message(
            core, message_id="fixture-inline-image", actor_id="111111111111111111",
            channel_type=ChannelType.DM, text="O que você vê na foto?",
        )
        message = original.model_copy(update={
            "remote_processing_allowed": True,
            "attachments": [AttachmentRef(attachment_id=image.attachment_id, media_type="image/png")],
            "incoming_image": image,
        })
        result = await core.messaging.receive(message)
        assert result.decision.action == RoutingAction.RESPOND
        assert len(seen) == 1
        observation = seen[0].metadata["visual_observation"]
        assert image.content_base64 not in str(seen[0].model_dump())
        if can_fit:
            assert [row[2] for row in received] == [200]
            assert observation["status"] == "analyzed"
        else:
            assert received == []
            assert observation["status"] == "unavailable"
            assert observation["failure_reason"] == "too_large"
            assert not observation.get("description")
    finally:
        core.close()
