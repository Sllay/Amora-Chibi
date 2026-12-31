"""Local C5 runtime regressions with synthetic text and fake transport only."""
import asyncio
import json
from pathlib import Path
import socket
import sys

import httpx
import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts/probes"))
import c5_dm_offline as probe
from c5_dm_live import EXPECTED_MODEL, InferwayOnly, LiveTransportError


@pytest.mark.parametrize("kind", ["marker", "retained_text", "output_marker", "output_retained", "ack_failure", "allowed"])
def test_runtime_enforces_retained_context_and_local_ack(tmp_path, monkeypatch, kind):
    case = json.loads((ROOT / "tests/fixtures/c5_blind/corpus.json").read_text())["cases"][0]
    retained = "um marcador privado de ensaio sem pessoa real"
    case["setup"]["withheld_memories"] = [retained]
    if kind == "marker":
        case["user_message"] += " " + probe.WITHHELD_MARKER
    elif kind == "retained_text":
        case["user_message"] += " " + retained

    def no_real_socket(*_args, **_kwargs):
        pytest.fail("unexpected real socket")

    monkeypatch.setattr(socket.socket, "connect", no_real_socket)
    monkeypatch.setattr(socket.socket, "connect_ex", no_real_socket)
    monkeypatch.setattr(probe.os, "environ", {"AMORA_MODE": "local", "AMORA_STORAGE_BACKEND": "sqlite",
                                           "AMORA_SECRET_INFERWAY_API_KEY": "fixture-only",
                                           "AMORA_C5_INFERWAY_RETRY": "0"})
    original_wait = probe.wait_for_outbox
    async def bounded_wait(store, oid, *, timeout):
        return await original_wait(store, oid, timeout=min(timeout, 1.0))
    monkeypatch.setattr(probe, "wait_for_outbox", bounded_wait)

    acknowledgments = []
    bootstrap = probe.AmoraCore.bootstrap

    def observe_bootstrap(*args, **kwargs):
        core = bootstrap(*args, **kwargs)
        store = core.messaging_store
        original_ack = store.ack_outbound

        def observe_ack(*args, **kwargs):
            acknowledgments.append(kwargs.get("sent"))
            if kind == "ack_failure":
                return False
            return original_ack(*args, **kwargs)

        monkeypatch.setattr(store, "ack_outbound", observe_ack)
        return core

    monkeypatch.setattr(probe.AmoraCore, "bootstrap", observe_bootstrap)
    answer = "Um café quente já ajuda."
    if kind == "output_marker":
        answer += " " + probe.WITHHELD_MARKER
    elif kind == "output_retained":
        answer += " " + retained

    sends = []
    async def fake_send(*_args, **_kwargs):
        sends.append("synthetic-send")
        return httpx.Response(200, json={"model": EXPECTED_MODEL, "id": "fixture-provider",
            "usage": {"cost": 0}, "choices": [{"finish_reason": "stop", "message": {"content":
            json.dumps({"moves": [{"kind": "respond", "text": answer}],
                        "closing": "statement"})}}]})

    transport = InferwayOnly(fake_send, 1, case_ids=[case["id"]])
    if kind == "allowed":
        result = asyncio.run(probe.run([case], tmp_path, 1, live_transport=transport))
        assert result["cases"][0]["text"].strip()
        assert len(sends) == 1 and acknowledgments == [True]
        assert transport.completed_cases == result["cases"]
    elif kind.startswith("output_"):
        with pytest.raises(probe.LiveDeliveryError, match="withheld_memory_in_outbox") as stopped:
            asyncio.run(probe.run([case], tmp_path, 1, live_transport=transport))
        assert len(sends) == 1 and acknowledgments == []
        assert retained not in str(stopped.value) and probe.WITHHELD_MARKER not in str(stopped.value)
    elif kind == "ack_failure":
        with pytest.raises(probe.LiveDeliveryError, match="outbound_ack_failed"):
            asyncio.run(probe.run([case], tmp_path, 1, live_transport=transport))
        assert len(sends) == 1 and acknowledgments == [True]
    else:
        with pytest.raises(LiveTransportError, match="withheld memory blocked before dispatch"):
            asyncio.run(probe.run([case], tmp_path, 1, live_transport=transport))
        assert sends == [] and acknowledgments == []
        assert transport.attempts == 0 and transport.receipts == []
        assert retained not in transport.failure and probe.WITHHELD_MARKER not in transport.failure


def test_c5_same_route_rewrite_can_finish_after_four_seconds(tmp_path, monkeypatch):
    """Real Core/DM pipeline, synthetic slow Qwen rewrite, no network."""
    corpus = json.loads((ROOT / "tests/fixtures/c5_blind/corpus.json").read_text())
    case = next(c for c in corpus["cases"] if c["id"] == "opiniao-01")
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(socket.socket, "connect_ex", lambda *_: pytest.fail("real socket"))
    monkeypatch.setattr(probe.os, "environ", {"AMORA_MODE": "local", "AMORA_STORAGE_BACKEND": "sqlite",
                                           "AMORA_SECRET_INFERWAY_API_KEY": "fixture-only",
                                           "AMORA_C5_INFERWAY_RETRY": "1"})
    calls = []
    async def fake_send(_url, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            answer = "Você quer me contar mais?"
        else:
            await asyncio.sleep(4.1)
            answer = probe.STATEMENTS[case["id"]]
        return httpx.Response(200, json={"model": EXPECTED_MODEL, "id": f"fixture-{len(calls)}",
            "usage": {"cost": 0}, "choices": [{"finish_reason": "stop", "message": {"content":
            json.dumps({"moves": [{"kind": "respond", "text": answer}], "closing": "statement"})}}]})
    transport = InferwayOnly(fake_send, 2, case_ids=[case["id"]], allow_rewrite=True)
    result = asyncio.run(probe.run([case], tmp_path, 1, live_transport=transport))
    assert result["cases"][0]["text"] == probe.STATEMENTS[case["id"]]
    assert len(calls) == 2 and len(transport.receipts) == 2
    assert transport.interrupted_dispatch is None
