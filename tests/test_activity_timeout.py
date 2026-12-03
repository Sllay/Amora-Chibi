import asyncio

import pytest

from amora.cognition.activity_timeout import (
    ActivityTimeout, activity_level, activity_settings, await_active_numes,
    next_deadline,
)
from amora.cognition.numes_stream_diagnostics import ACTIVE_NUMES_LIVENESS


def test_deadline_rolls_from_latest_progress_not_original_start():
    assert next_deadline(started=0, last_progress=None, idle_seconds=120, hard_deadline=480) == 120
    assert next_deadline(started=0, last_progress=110, idle_seconds=120, hard_deadline=480) == 230
    assert next_deadline(started=0, last_progress=220, idle_seconds=120, hard_deadline=480) == 340
    assert next_deadline(started=0, last_progress=470, idle_seconds=120, hard_deadline=480) == 480


def test_complexity_and_opt_in(monkeypatch):
    assert activity_level("Oi Amora!") == ("low", 120)
    assert activity_level("Explique a distribuição") == ("medium", 150)
    assert activity_level("Desenvolva um sistema econômico") == ("high", 180)
    monkeypatch.setenv("AMORA_DURABLE_ACTIVITY_TIMEOUT", "0")
    assert activity_settings() is None
    monkeypatch.setenv("AMORA_DURABLE_ACTIVITY_TIMEOUT", "1")
    monkeypatch.delenv("AMORA_DURABLE_ACTIVITY_MAX_SECONDS", raising=False)
    assert activity_settings() == 480
    monkeypatch.setenv("AMORA_DURABLE_ACTIVITY_MAX_SECONDS", "0")
    with pytest.raises(ValueError):
        activity_settings()


@pytest.mark.asyncio
async def test_repeated_progress_survives_initial_idle_and_finishes_once():
    calls = 0
    async def stream():
        nonlocal calls
        calls += 1
        live = ACTIVE_NUMES_LIVENESS.get()
        live.headers(200)
        for _ in range(5):
            await asyncio.sleep(.04)
            live.progress()
        return {"complete": True}
    assert await await_active_numes(stream(), idle_seconds=.15, absolute_seconds=2) == {"complete": True}
    assert calls == 1
    assert ACTIVE_NUMES_LIVENESS.get() is None


@pytest.mark.asyncio
async def test_heartbeat_alone_does_not_renew_and_task_is_joined():
    cleaned = asyncio.Event()
    async def stream():
        try:
            live = ACTIVE_NUMES_LIVENESS.get()
            live.headers(200)
            while True:
                live.keepalive()
                await asyncio.sleep(.01)
        finally:
            cleaned.set()
    with pytest.raises(ActivityTimeout, match="PROVIDER_IDLE_TIMEOUT"):
        await await_active_numes(stream(), idle_seconds=.12, absolute_seconds=2)
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_absolute_cap_even_with_progress():
    cleaned = asyncio.Event()
    async def stream():
        try:
            live = ACTIVE_NUMES_LIVENESS.get()
            live.headers(200)
            while True:
                live.progress()
                await asyncio.sleep(.01)
        finally:
            cleaned.set()
    with pytest.raises(ActivityTimeout, match="PROVIDER_ABSOLUTE_TIMEOUT"):
        await await_active_numes(stream(), idle_seconds=.2, absolute_seconds=.12)
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_caller_cancel_joins_the_stream():
    entered = asyncio.Event()
    cleaned = asyncio.Event()
    async def stream():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cleaned.set()
    task = asyncio.create_task(await_active_numes(stream(), idle_seconds=2, absolute_seconds=3))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()
