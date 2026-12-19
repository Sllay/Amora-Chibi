from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts/probes"))
from c5_historical_evidence import MODEL, parse_time, reconcile


@pytest.fixture
def row():
    return dict(request_ref="REQ-1", binding_ref="KEY-1", model=MODEL,
                started_at="2026-12-19T20:01:13.012Z", final=True, cost="0.000", unit="USD")


def run(rows, attributed="REQ-1"):
    return reconcile(dict(test_binding_ref="KEY-1", attributed_request_ref=attributed, rows=rows))


def test_equivalent_zones_decimal_and_reordered_deduplication(row):
    dup = dict(row, started_at="19/12/2026 17:01:13,012 BRT", cost="0,00")
    before = dict(row, request_ref="REQ-2", started_at="19/12/2026 20:00:59 UTC")
    after = dict(row, request_ref="REQ-3", started_at="2026-12-19 17:01:24-03:00")
    first = run([after, dup, before, row])
    assert first == run([row, before, dup, after])
    assert first["decision"] == "zero" and first["exact_duplicates"] == 1
    assert first["released"] is False
    assert "REQ-" not in str(first) and "KEY-" not in str(first)


@pytest.mark.parametrize("value", ["2026-12-19 17:01:13", "20:01:13 UTC", "19/12/2026 17:01 BRT"])
def test_missing_timezone_or_precision_is_not_guessed(value):
    with pytest.raises(ValueError):
        parse_time(value)


@pytest.mark.parametrize("value", ["2026-12-19 17:01:00.158-03:00", "2026-12-19 20:01:23.107Z"])
def test_subsecond_boundaries_do_not_expand(row, value):
    assert run([dict(row, started_at=value)])["reason"] == "sem_linha"


def test_conflicting_duplicate_outside_window_blocks(row):
    outside_conflict = dict(row, started_at="2026-12-19T20:01:26Z")
    assert run([row, outside_conflict])["reason"] == "duplicata_conflitante"


def test_candidate_requires_manual_attribution(row):
    assert run([row], attributed=None)["reason"] == "atribuicao_nao_confirmada"


@pytest.mark.parametrize("extra", [{"payload": "fixture"}, {"request_ref": "not-an-alias"}, {"cost": 0}])
def test_private_or_ambiguous_input_is_rejected_without_echo(row, extra):
    result = run([row | extra])
    assert result == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}


def test_positive_finer_than_display_precision_stops(row):
    result = run([dict(row, cost="0,00000001")])
    assert result["decision"] == "cobranca" and result["total"] == "0.00000001"
    assert result["released"] is False


@pytest.mark.parametrize("bad", ["-0.01", "-0", "não informado", "NaN", "Infinity"])
def test_negative_or_nonnumeric_cost_is_not_zero(row, bad):
    assert run([dict(row, cost=bad)]) == {
        "released": False, "decision": "inconclusivo", "reason": "entrada_invalida",
    }


def test_same_request_with_conflicting_costs_fails_both_orders(row):
    charged = dict(row, cost="0.01")
    result = run([row, charged])
    assert result == run([charged, row])
    assert result["reason"] == "duplicata_conflitante"
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


def test_timestamp_without_zone_stays_inconclusive_at_reconcile(row):
    result = run([dict(row, started_at="2026-12-19T17:01:13")])
    assert result["decision"] == "inconclusivo" and result["released"] is False


@pytest.mark.parametrize("degenerate", ["reverse", "equal"])
def test_fixed_window_cannot_be_inverted_or_empty(row, monkeypatch, degenerate):
    import c5_historical_evidence as reader

    old_start, old_stop = reader.START, reader.STOP
    monkeypatch.setattr(reader, "START", old_stop)
    monkeypatch.setattr(reader, "STOP", old_start if degenerate == "reverse" else old_stop)
    assert run([row]) == {
        "released": False, "decision": "inconclusivo", "reason": "janela_invalida",
    }


@pytest.mark.parametrize("kind", ["malformed", "duplicate_top_level", "duplicate_cost"])
def test_cli_rejects_corrupt_json_and_duplicate_fields_without_echo(tmp_path, row, kind):
    import json
    import subprocess

    private_marker = "fixture-hidden-marker"
    correct = json.dumps(dict(test_binding_ref="KEY-1", attributed_request_ref="REQ-1", rows=[row]))
    if kind == "malformed":
        raw = '{"rows": [ "' + private_marker
    elif kind == "duplicate_top_level":
        raw = '{"rows": [], ' + correct[1:]
    else:
        raw = correct.replace('"cost": "0.000"', '"cost": "0.01", "cost": "0.000"')
    source = tmp_path / "evidence.json"
    source.write_text(raw)
    path = Path(__file__).parents[1] / "scripts/probes/c5_historical_evidence.py"
    result = subprocess.run([sys.executable, str(path), str(source)], check=True,
                            text=True, capture_output=True)
    assert json.loads(result.stdout) == {
        "released": False, "decision": "inconclusivo", "reason": "entrada_invalida",
    }
    assert private_marker not in result.stdout + result.stderr


def test_documented_template_and_example_match_parser_schema():
    import json
    import re
    import c5_historical_evidence as reader

    root = Path(__file__).parents[1]
    template = json.loads((root / "tests/fixtures/c5_blind/historical_evidence_template.json").read_text())
    doc = (root / "docs/engineering/AMORA_C5_CONCILIACAO_E_RETOMADA.md").read_text()
    example = json.loads(re.search(r"```json\n([^\n]+)\n```", doc)[1])
    assert set(example) == reader.ROW_FIELDS
    assert run([example])["decision"] == "zero"
    assert reconcile(template)["reason"] == "sem_linha"
    assert reconcile({**template, "rows": [example]})["reason"] == "atribuicao_nao_confirmada"


def test_capture_runbook_sample_and_empty_template_cannot_admit_batch(tmp_path):
    import json
    import re
    import subprocess

    from c5_dm_live import require_control_verdict

    root = Path(__file__).parents[1]
    capture = (root / "docs/engineering/AMORA_C5_CAPTURA_REQUESTS.md").read_text()
    sample = json.loads(re.search(r"```json\n([^\n]+)\n```", capture)[1])
    empty = json.loads((root / "tests/fixtures/c5_blind/historical_evidence_template.json").read_text())
    reader = root / "scripts/probes/c5_historical_evidence.py"
    for name, data, expected in (("empty", empty, "inconclusivo"), ("sample", sample, "zero")):
        raw, verdict = (tmp_path / (name + suffix) for suffix in (".input.json", ".verdict.json"))
        raw.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run([sys.executable, str(reader), str(raw)], check=True,
                                capture_output=True, text=True)
        parsed = json.loads(result.stdout)
        assert parsed["decision"] == expected and parsed["released"] is False
        assert "KEY-" not in result.stdout and "REQ-" not in result.stdout
        verdict.write_text(result.stdout, encoding="utf-8")
        with pytest.raises(ValueError, match="live batch not admitted"):
            require_control_verdict(verdict, {"cases": [{"id": "casual-01"}]}, "540c8b8")
