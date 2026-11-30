import asyncio
from types import SimpleNamespace

import pytest

from amora.cognition.provider_resilience import (
    CORE_OWNS_REALIZATION_VALIDATION, ResilientProviderProxy,
)
from amora.cognition.realization import RealizationError, RealizationValidator


@pytest.mark.asyncio
async def test_core_owned_validation_does_not_regenerate(monkeypatch):
    calls = []
    raw = {"moves": [{"kind": "answer", "text": "synthetic"}]}
    validations = []

    class Provider:
        descriptor = SimpleNamespace(name="numes")
        async def realize(self, context):
            calls.append(context)
            return raw

    def validate(context, result, **kwargs):
        validations.append(result)
        raise RealizationError("SYNTHETIC_REJECTION", "invalid")

    monkeypatch.setattr(RealizationValidator, "parse_and_validate", staticmethod(validate))
    proxy = ResilientProviderProxy(Provider(), max_validation_retries=1, base_delay_seconds=0)
    ctx = object()
    marker = CORE_OWNS_REALIZATION_VALIDATION.set(True)
    try:
        result = await proxy.realize(ctx)
        assert result is raw
        assert len(calls) == 1
        assert not validations
        with pytest.raises(RealizationError):
            RealizationValidator.parse_and_validate(ctx, result)
        assert len(validations) == 1
    finally:
        CORE_OWNS_REALIZATION_VALIDATION.reset(marker)
    assert not CORE_OWNS_REALIZATION_VALIDATION.get()


@pytest.mark.asyncio
async def test_validation_ownership_is_task_local():
    started = asyncio.Event()
    release = asyncio.Event()

    async def owned():
        marker = CORE_OWNS_REALIZATION_VALIDATION.set(True)
        try:
            started.set()
            await release.wait()
            assert CORE_OWNS_REALIZATION_VALIDATION.get()
        finally:
            CORE_OWNS_REALIZATION_VALIDATION.reset(marker)

    task = asyncio.create_task(owned())
    await started.wait()
    assert not CORE_OWNS_REALIZATION_VALIDATION.get()
    release.set()
    await task
    assert not CORE_OWNS_REALIZATION_VALIDATION.get()
