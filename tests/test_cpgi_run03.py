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


@pytest.mark.parametrize("field", ["closing", "self_choices"])
def test_optional_null_recovery_preserves_words_and_input(field):
    ctx = SimpleNamespace(temporal_opportunity=None, reason_codes=[],
                          dialogue_plan={"response_moves": ["answer"]})
    raw = {"moves": [{"kind": "answer", "text": "Conteúdo original."}], field: None}
    validated = RealizationValidator.validate_with_local_recovery(
        ctx, raw, enforce_dialogue_plan=False)
    assert validated.text == "Conteúdo original."
    assert raw[field] is None
    assert "REALIZATION_OPTIONAL_NULL_RECOVERED" in validated.reason_codes


@pytest.mark.parametrize("invalid", [
    {"moves": [{"kind": "answer", "text": ""}], "closing": None},
    {"moves": [{"kind": "answer", "text": "ok", "action": "unknown"}], "closing": None},
    {"moves": [{"kind": "answer", "text": "ok"}], "self_choices": [{"key": "x"}]},
    {"moves": [{"kind": "unknown", "text": "ok"}], "closing": None},
])
def test_local_recovery_does_not_relax_contract(invalid):
    ctx = SimpleNamespace(temporal_opportunity=None, reason_codes=[],
                          dialogue_plan={"response_moves": ["answer"]})
    with pytest.raises(RealizationError):
        RealizationValidator.validate_with_local_recovery(ctx, invalid)


@pytest.mark.parametrize("temporal,reasons", [(True, []), (None, ["SCHEDULED_REMINDER"])])
def test_local_recovery_does_not_modify_temporal_decisions(temporal, reasons):
    ctx = SimpleNamespace(temporal_opportunity=temporal, reason_codes=reasons)
    raw = {"moves": [{"kind": "answer", "text": "ok"}], "closing": None}
    with pytest.raises(RealizationError):
        RealizationValidator.validate_with_local_recovery(ctx, raw)


@pytest.mark.asyncio
async def test_interactive_grace_rejects_heartbeat_only():
    from amora.cognition.numes_stream_diagnostics import ACTIVE_NUMES_LIVENESS
    from amora.cognition.structured_runtime import _await_numes_adaptive
    stopped = asyncio.Event()

    async def provider():
        watch = ACTIVE_NUMES_LIVENESS.get()
        watch.headers(200)
        try:
            while True:
                watch.keepalive()
                await asyncio.sleep(0.005)
        finally:
            stopped.set()

    with pytest.raises(asyncio.TimeoutError):
        await _await_numes_adaptive(provider(), timeout=0.03, available_seconds=0.5,
            reserve_seconds=0, require_progress_for_grace=True)
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_interactive_grace_does_not_consume_reserved_window():
    from amora.cognition.numes_stream_diagnostics import ACTIVE_NUMES_LIVENESS
    from amora.cognition.structured_runtime import _await_numes_adaptive
    stopped = asyncio.Event()

    async def provider():
        watch = ACTIVE_NUMES_LIVENESS.get()
        watch.headers(200)
        try:
            while True:
                watch.progress()
                await asyncio.sleep(0.005)
        finally:
            stopped.set()

    with pytest.raises(asyncio.TimeoutError):
        await _await_numes_adaptive(provider(), timeout=0.03, available_seconds=0.06,
            reserve_seconds=0, require_progress_for_grace=True)
    assert stopped.is_set()


def test_core_rejection_revokes_completed_candidate_in_order():
    import json
    from amora.cognition.realtime_candidates import (
        CANDIDATE_SINK, CandidateEmitter, invalidate_completed_attempt)
    from amora.messaging.realtime_projection import CandidateAudit
    audit = CandidateAudit()
    events = []
    def sink(event):
        events.append(event)
        audit(event)
    token = CANDIDATE_SINK.set(sink)
    try:
        emitter = CandidateEmitter(sink, "first", ["answer"])
        raw = {"moves": [{"kind": "answer", "text": "synthetic"}]}
        emitter.feed(json.dumps(raw))
        emitter.complete(raw)
        assert emitter.transport_completed
        invalidate_completed_attempt("first", emitter.seq)
        assert [e.status for e in events] == ["candidate", "transport_complete", "invalidated"]
        assert [e.seq for e in events] == [1, 2, 3]
        assert audit.finish()["protocol_errors"] == 0
    finally:
        CANDIDATE_SINK.reset(token)


def test_draft_never_keeps_previous_provider_text_under_new_attempt():
    from amora.cognition.realtime_candidates import CandidateEvent
    from amora.messaging.realtime_bridge import Draft
    draft = Draft("turn", "primary", "channel", "source", 1, "binding", "session", None)
    draft(CandidateEvent("first", 1, "candidate", "original"))
    assert draft.status == "writing" and draft.text.startswith("original")
    draft(CandidateEvent("second", 1, "candidate", "x" * 2000))
    assert draft.status == "retrying" and "original" not in draft.text
    draft(CandidateEvent("second", 2, "candidate", "replacement"))
    draft(CandidateEvent("first", 3, "invalidated"))
    assert draft.status == "writing" and draft.text.startswith("replacement")
    draft(CandidateEvent("second", 3, "invalidated"))
    assert draft.status == "retrying" and "replacement" not in draft.text


@pytest.mark.asyncio
async def test_durable_lag_sampler_records_and_stops():
    from amora.latency_trace import bind_latency_trace, sample_durable_loop_lag
    with bind_latency_trace() as trace:
        with sample_durable_loop_lag(interval=0.005):
            await asyncio.sleep(0.035)
        assert trace["event_loop_samples"] >= 1
        assert trace["event_loop_lag_max_ms"] >= 0
        count = sum(v for k, v in trace.items() if k.startswith("event_loop_lag_le_")
                    or k == "event_loop_lag_gt_5000_ms")
        assert count == trace["event_loop_samples"]
        saved = dict(trace)
        await asyncio.sleep(0.015)
        assert trace == saved
