"""Matched offline A/B of envelope work only; no remote requests."""
import json
import statistics
from time import perf_counter_ns, thread_time_ns

import pytest

from amora.cognition.context_budget import fit_adaptive_dialogue, fit_provider_payload, measure_envelope
from amora.cognition.prompt_frame import render_trusted_protocol, render_current_turn
from amora.cognition.realization import realization_instruction
from amora.latency_trace import bind_latency_trace
from test_cpgi_run02 import context


@pytest.mark.parametrize("provider,target", [("numes", 12000), ("groq", 7200), ("gemini", 12288)])
def test_matched_envelope_ab(provider, target, monkeypatch, capsys):
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_INPUT_LIMIT", raising=False)
    monkeypatch.delenv("AMORA_CPGI_" + provider.upper() + "_BODY_LIMIT", raising=False)
    ctx = context()
    ctx.web_research = {"sources": [{"text": "Synthetic evidence. " * 12}]}
    ctx.token_budget = 16384
    before = ctx.model_copy(deep=True)
    rows = {"baseline": [], "candidate": []}
    payloads = {}
    for i in range(13):
        for label in (("baseline", "candidate") if i % 2 == 0 else ("candidate", "baseline")):
            calls = 0
            def build(c):
                nonlocal calls
                calls += 1
                return {"messages": [
                    {"role": "system", "content": render_trusted_protocol(c, compact_acir=True)
                     + "\n\n" + realization_instruction(c, compact_support=True)},
                    {"role": "user", "content": render_current_turn(c)}],
                    "max_tokens": 1200}
            with bind_latency_trace() as trace:
                start, cpu = perf_counter_ns(), thread_time_ns()
                if label == "baseline":
                    # Reproduce the redundant pre-fast-path projection, not an
                    # entire previous release. Same renderer and schema.
                    original = build(ctx)
                    measure_envelope(ctx, original, ceiling=target)
                    projected, result = fit_provider_payload(ctx, build, ceiling=target,
                        strict=True, preserve_evidence=True)
                    measure_envelope(projected, result, ceiling=target)
                else:
                    projected, result = fit_adaptive_dialogue(ctx, build, descriptor=None, provider=provider)
                elapsed = (perf_counter_ns() - start) / 1e6
                cpu_ms = (thread_time_ns() - cpu) / 1e6
            payloads[label] = result
            if i:
                rows[label].append({"renders": calls, "measurements": trace["provider_envelope_measurements"],
                                    "wall_ms": elapsed, "cpu_ms": cpu_ms})
        assert payloads["baseline"] == payloads["candidate"]
        assert ctx == before
    assert all(r["renders"] == 2 for r in rows["baseline"])
    assert all(r["renders"] == 1 for r in rows["candidate"])
    assert all(r["measurements"] == 3 for r in rows["baseline"])
    assert all(r["measurements"] == 1 for r in rows["candidate"])
    summary = {k: {field: statistics.median(r[field] for r in values)
                   for field in ("renders", "measurements", "wall_ms", "cpu_ms")}
               for k, values in rows.items()}
    with capsys.disabled():
        print("CPGI_AB_JSON=" + json.dumps({"provider": provider, "samples_per_arm": 12,
              "summary": summary, "equal_payload": True}), flush=True)
