import asyncio
from types import SimpleNamespace

import pytest

from amora.cognition.provider_resilience import ResilientProviderProxy
from amora.cognition.realization import RealizationError, RealizationValidator


@pytest.mark.asyncio
@pytest.mark.parametrize("reject", [False, True])
async def test_cpgi_validation_retry_observable(monkeypatch, caplog, reject):
    context = object()
    calls = []
    private = "synthetic-private-content"

    class Provider:
        descriptor = SimpleNamespace(name="numes")

        async def realize(self, ctx):
            calls.append(ctx)
            if len(calls) == 2:
                raise asyncio.CancelledError()
            return {"synthetic": private}

    def validate(ctx, raw, **kwargs):
        assert ctx is context
        if reject:
            raise RealizationError("SYNTHETIC_REJECTION", private)

    monkeypatch.setattr(RealizationValidator, "parse_and_validate", staticmethod(validate))
    proxy = ResilientProviderProxy(Provider(), max_retries=0,
                                   max_validation_retries=1, base_delay_seconds=0)
    if reject:
        with pytest.raises(asyncio.CancelledError):
            await proxy.realize(context)
        assert calls == [context, context]
        assert "code=SYNTHETIC_REJECTION attempt=1 retry=True" in caplog.text
    else:
        assert await proxy.realize(context) == {"synthetic": private}
        assert calls == [context]
        assert "structured_validation_rejected" not in caplog.text
    assert private not in caplog.text
