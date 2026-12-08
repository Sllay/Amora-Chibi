"""Playwright smoke against the real local API and an automatically removed SQLite DB."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

import uvicorn

from amora.api import create_api
from amora.app import AmoraCore
from amora.cognition.providers_inferway import InferwayCognitiveProvider

TOKEN = "fixture-browser-local-continuity-token"
provider_calls = []


async def run(home, phase):
    flag = "0" if phase == "disabled" else "1"
    os.environ.update(AMORA_HOME=home, AMORA_MODE="local", AMORA_STORAGE_BACKEND="sqlite",
                      AMORA_CONTINUITY_LOCAL_V1=flag, AMORA_CONTINUITY_PROVIDER_V1=flag,
                      AMORA_CONTINUITY_WEB_V1=flag, AMORA_SECRET_INFERWAY_API_KEY="fixture-browser-only",
                      AMORA_SECRET_LOCAL_API_TOKEN=TOKEN)
    core = AmoraCore.bootstrap()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_api(core), log_config=None, access_log=False))
        service = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started and not service.done():
                    await asyncio.sleep(.02)
                assert server.started
            proc = await asyncio.create_subprocess_exec(
                "node", str(Path(__file__).with_suffix(".cjs")), origin, TOKEN, phase,
            )
            try:
                return await asyncio.wait_for(proc.wait(), 50)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
        finally:
            server.should_exit = True
            await service
            core.close()


def provider_fixture(request):
    assert str(request.url) == InferwayCognitiveProvider.API_URL
    payload = json.loads(request.content)
    provider_calls.append(payload["model"])
    assert "AMORA CORE EVIDENCE" in payload["messages"][0]["content"]
    current = payload["messages"][-1]["content"]
    if "Como você reage" in current or "Como voc\\u00ea reage" in current:
        text = "Eu respiro fundo e permaneço quieta."
    else:
        text = "Eu observo a lanterna no corredor."
    response = {"moves": [{"kind": "narrate_scene", "text": json.dumps(
        {"voice": "participant", "text": text})}], "closing": "statement"}
    return httpx.Response(200, json={"model": payload["model"], "choices": [
        {"finish_reason": "stop", "message": {"content": json.dumps(response)}}]})


async def replay(home):
    phases = ("seed", "story", "restart", "action-recall", "threat-seed", "threat-recall",
              "threat-recovery", "disabled")
    for phase in phases:
        previous_calls = len(provider_calls)
        result = await run(home, phase)
        if result:
            return result
        if phase in {"action-recall", "threat-recall", "threat-recovery", "disabled"}:
            assert len(provider_calls) == previous_calls, phase
    return 0


if __name__ == "__main__":
    client = httpx.AsyncClient
    with TemporaryDirectory(prefix="amora-continuity-browser-") as home, patch.object(
        httpx, "AsyncClient", lambda *args, **kwargs: client(
            *args, **kwargs, transport=httpx.MockTransport(provider_fixture),
        ),
    ):
        raise SystemExit(asyncio.run(replay(home)))
