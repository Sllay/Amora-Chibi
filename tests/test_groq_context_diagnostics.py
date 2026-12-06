import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from amora.cognition.context_budget import ContextBudgetExceeded, fit_provider_payload
from amora.cognition.models import CognitiveContext
from amora.cognition.provider_prompt import ProviderPrompt

def _context(**kwargs):
    return CognitiveContext(turn_id=uuid4(), created_at=datetime.now(UTC),
        speaker_id="PERSON_BK", target_id="ENTITY_AMORA", user_text="Cena sintética",
        token_budget=256, **kwargs)


@pytest.mark.parametrize("ceiling, byte_cap, input_hit, body_hit", [
    (80, 10000, True, False), (200, 300, False, True), (80, 300, True, True),
])
def test_overflow_measurements_distinguish_tokens_and_bytes(ceiling, byte_cap, input_hit, body_hit):
    ctx = _context()
    with pytest.raises(ContextBudgetExceeded) as info:
        fit_provider_payload(ctx, lambda _: {"input": "mangabá" * 60, "max_output_tokens": 42},
                             ceiling=ceiling, body_ceiling=byte_cap, strict=True,
                             preserve_evidence=True)
    observed = info.value.measurements()
    assert observed["input_limit_hit"] is input_hit
    assert observed["body_limit_hit"] is body_hit
    assert observed["input_limit_tokens"] == ceiling
    assert observed["body_limit_bytes"] == byte_cap
    assert observed["output_reserve_tokens"] == 42
    assert "mangabá" not in json.dumps(observed)


def test_compact_routes_remove_only_redundant_entries_without_losing_words_or_speakers():
    rows = [
        {"speaker_id":"ENTITY_AMORA", "addressee_id":"PERSON_BK", "turn_id":"previous",
         "status":"spoken", "source":"cognitive", "text":f"Parte {i}"} for i in range(8)
    ]
    rows.append({**rows[-1], "status":"interrupted", "text":"Último trecho"})
    ctx = _context(recent_messages=rows)
    full = ProviderPrompt.from_context(ctx)
    compact = ProviderPrompt.from_context(ctx, compact_acir=True)
    marker = "AMORA TURN FRAME — TRUSTED CORE DATA\n"
    def routes(prompt):
        return json.loads(prompt.context.split(marker, 1)[1])["social_scene"]["recent_turn_routes"]
    assert len(routes(full)) == 9
    assert [row["status"] for row in routes(compact)] == ["spoken", "interrupted"]
    assert compact.dialogue == full.dialogue
    assert len(full.system_text.encode()) - len(compact.system_text.encode()) > 500
    assert len(ctx.recent_messages) == 9

@pytest.mark.parametrize("value, expected", [
    ("7.66s", 7.66), ("2m59.56s", 179.56), ("1h22m4s", 4924),
    ("500ms", 1), ("0s", 1), ("99999999999999999999999999h", None), ("tomorrow", None), (None, None),
])
def test_groq_reset_headers_are_bounded_durations(value, expected):
    from amora.cognition.provider_quota import groq_reset_seconds
    assert groq_reset_seconds(value) == expected


def test_section_keeps_source_clock_but_ignores_wait_for_non_temporal_work():
    from amora.cognition.detail_sections import _section_context
    temporal = {"now_local":"04:00","now_utc":"07:00","weekday_pt_br":"sábado",
                "current_observed_at":"03:59","seconds_since_previous_user_message": 3,
                "recent_user_messages":[{"turn_id":"old","at":"03:10","seconds_ago":3000}]}
    ctx = _context(temporal_context=temporal)
    after = _section_context(ctx)
    assert "now_local" not in after.temporal_context
    assert after.temporal_context["current_observed_at"] == "03:59"
    assert after.temporal_context["recent_user_messages"] == [{"turn_id":"old","at":"03:10"}]
    assert ctx.temporal_context == temporal
    timely = ctx.model_copy(update={"user_text":"Explique as regras atualizadas hoje."})
    assert _section_context(timely) is timely


def test_overflow_log_exposes_numbers_but_not_user_payload(caplog):
    from amora.cognition.models import JournalStage
    from amora.cognition.structured_runtime import CognitiveEngine
    with caplog.at_level("INFO", logger="amora.cognition.generation"):
        CognitiveEngine._log_generation_journal(_context(), JournalStage.ERROR,
            provider="groq", error_code="CONTEXT_ENVELOPE_OVERFLOW",
            payload={"body_bytes":40001,"body_limit_bytes":40000,"body_limit_hit":True,
                     "estimated_input_tokens":1234,"input_limit_hit":False,
                     "input_limit_tokens":7200,"user_text":"never log this"})
    record, = caplog.records
    assert record.body_bytes == 40001 and record.body_limit_hit is True
    assert record.estimated_input_tokens == 1234 and record.input_limit_hit is False
    assert not hasattr(record, "user_text")
