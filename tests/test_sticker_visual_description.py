"""Sticker-only sensor guidance and sanitized rejection diagnostics."""
import json
import logging
from types import SimpleNamespace

import httpx
import pytest

from amora.messaging.incoming_vision import GroqIncomingImageVision
from amora.messaging.models import InboundMessage
from test_quoted_group_sticker_vision import (
    NO_VIEW, NO_VIEW_CURRENT, PNG, core, current_packet, packet,
)


@pytest.mark.parametrize("current", [False, True], ids=["quoted", "current"])
@pytest.mark.parametrize("description,rejection,policy", [
    ("Uma careta desenhada.", None, None),
    ("Uma forma azul " * 24, "TOO_LONG", None),
    ("Uma forma\nazul.", "CONTROL_CHARACTER", None),
    ("Uma forma em https://example.invalid.", "LINK_OR_MENTION", None),
    ("Uma forma com <@123>.", "LINK_OR_MENTION", None),
    ("Uma forma marcada SIGILO-FICTICIO.", "PUBLIC_POLICY",
     ("AMORA_CONFIDENTIAL_LITERALS_JSON", ["SIGILO-FICTICIO"])),
    ("Uma forma marcada SIGILO-DESTINO.", "AUDIENCE_POLICY",
     ("AMORA_DISCLOSURE_REGISTRY_JSON",
      [{"id": "fixture", "aliases": ["SIGILO-DESTINO"], "audiences": []}])),
    ("Uma forma azul.", None, "disabled"),
])
async def test_sticker_description_contract(core, monkeypatch, caplog, current, description, rejection, policy):
    monkeypatch.setenv("AMORA_DISCORD_QUOTED_STICKER_VISION", "0" if policy == "disabled" else "1")
    monkeypatch.setenv("AMORA_DISCORD_CURRENT_STICKER_VISION", "1")
    monkeypatch.setenv("AMORA_DISCORD_IMAGE_VISION", "1")
    if isinstance(policy, tuple):
        monkeypatch.setenv(policy[0], json.dumps(policy[1]))
    caplog.set_level(logging.INFO, logger="amora.quoted_sticker")
    requests = []

    def sensor(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "description": description, "visible_text": ["OCR-FICTICIO"],
            "uncertainties": [], "confidence": .9,
        })}}]})

    primary = GroqIncomingImageVision({"GROQ_API_KEY": "fixture"}, transport=httpx.MockTransport(sensor))
    core.messaging.incoming_vision = SimpleNamespace(primary=primary)
    data = current_packet(core) if current else packet(core)
    result = await core.messaging.receive(InboundMessage.model_validate(data))
    reply = result.outbound[0].text
    if policy == "disabled":
        assert not requests
        assert reply == (NO_VIEW_CURRENT if current else NO_VIEW)
        return
    assert len(requests) == 1
    content = requests[0]["messages"][0]["content"]
    assert content[1]["image_url"]["url"] == "data:image/png;base64," + PNG
    assert "OCR-FICTICIO" not in reply
    if rejection:
        assert reply == (NO_VIEW_CURRENT if current else NO_VIEW)
        kind = "current" if current else "quoted"
        assert [record.getMessage() for record in caplog.records
                if record.name == "amora.quoted_sticker"] == [
            f"quoted_sticker stage=core kind={kind} reason=DESCRIPTION_BLOCKED detail={rejection}",
        ]
    else:
        assert reply.endswith(description)
    assert "uma única frase de até 220 caracteres" in content[0]["text"]
    assert "visible_text deve ser []" in content[0]["text"]
    assert "Se houver texto legível, transcreva" not in content[0]["text"]
