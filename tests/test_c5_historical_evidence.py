from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts/probes"))
from c5_historical_evidence import MODEL, parse_time, reconcile


@pytest.fixture
def row():
    return dict(request_ref="REQ-1", binding_ref="KEY-1", model=MODEL,
                started_at="2026-12-19T20:01:13.012Z", final=True, cost="0.000", unit="USD", cost_exact=True)


def capture_metadata(expected_rows=1):
    return dict(source="requests_manual", captured_at="19/12/2026 20:02:00 UTC",
                window_start="19/12/2026 17:01:00,159 BRT",
                window_stop="2026-12-19T20:01:23.106Z", cost_unit="USD",
                complete=True, expected_rows=expected_rows, reported_total=None, decimal_separator=".")


def run(rows, attributed="REQ-1", capture=None):
    return reconcile(dict(capture=capture_metadata(len(rows)) if capture is None else capture,
                          test_binding_ref="KEY-1", attributed_request_ref=attributed, rows=rows))


def test_equivalent_zones_and_decimal_do_not_hide_duplicate_capture(row):
    dup = dict(row, started_at="19/12/2026 17:01:13,012 BRT", cost="0.00")
    first = run([dup, row])
    assert first == run([row, dup])
    assert first["reason"] == "captura_duplicada" and first["exact_duplicates"] == 1
    assert first["decision"] == "inconclusivo" and first["released"] is False
    assert "REQ-" not in str(first) and "KEY-" not in str(first)


def test_mixed_capture_with_outside_row_never_assigns_cost(row):
    outside = dict(row, request_ref="REQ-2", started_at="19/12/2026 17:01:24 BRT")
    result = run([outside, row])
    assert result == run([row, outside])
    assert result["reason"] == "fora_da_janela" and "total" not in result
    assert result["decision"] == "inconclusivo" and result["released"] is False


def test_only_unambiguous_capture_of_explicit_zero_assigns_zero(row):
    result = run([row])
    assert result["decision"] == "zero" and result["total"] == "0"
    assert result["released"] is False


@pytest.mark.parametrize("value", ["2026-12-19 17:01:13", "20:01:13 UTC", "19/12/2026 17:01 BRT"])
def test_missing_timezone_or_precision_is_not_guessed(value):
    with pytest.raises(ValueError):
        parse_time(value)


@pytest.mark.parametrize("value", ["2026-12-19 17:01:00.158-03:00", "2026-12-19 20:01:23.107Z"])
def test_subsecond_boundaries_do_not_expand(row, value):
    assert run([dict(row, started_at=value)])["reason"] == "fora_da_janela"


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
    result = run([dict(row, cost="0,00000001")], capture=capture_metadata() | {"decimal_separator": ","})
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
    correct = json.dumps(dict(capture=capture_metadata(), test_binding_ref="KEY-1", attributed_request_ref="REQ-1", rows=[row]))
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
    assert reconcile(template)["reason"] == "metadados_nao_confirmados"
    assert reconcile({**template, "capture": capture_metadata(0)})["reason"] == "sem_linha"
    assert reconcile({**template, "capture": capture_metadata(),
                      "rows": [example]})["reason"] == "atribuicao_nao_confirmada"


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


@pytest.mark.parametrize("field", ["source", "captured_at", "window_start", "window_stop", "cost_unit"])
def test_capture_with_missing_origin_or_window_field_is_inconclusive(row, field):
    capture = capture_metadata()
    capture.pop(field)
    result = run([row], capture=capture)
    assert result == {"released": False, "decision": "inconclusivo", "reason": "metadados_invalidos"}


@pytest.mark.parametrize("change", [
    {"source": "unverified"},
    {"window_start": "2026-12-19T20:01:00Z"},
    {"window_stop": "2026-12-19T20:02:00Z"},
    {"captured_at": "2026-12-19T20:01:00Z"},
])
def test_wrong_source_or_declared_window_never_attributes_cost(row, change):
    result = run([row], capture=capture_metadata() | change)
    assert result["reason"] == "metadados_invalidos"
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


@pytest.mark.parametrize(("override", "reason"), [
    ({"unit": None}, "custo_final_nao_confirmado"),
    ({"unit": "BRL"}, "unidade_divergente"),
    ({"request_ref": None}, "entrada_invalida"),
    ({"request_ref": ""}, "entrada_invalida"),
])
def test_explicit_zero_without_matching_unit_and_unique_identifier_is_not_assigned(row, override, reason):
    result = run([row | override])
    assert result["reason"] == reason
    assert result["released"] is False and result["decision"] == "inconclusivo"
    assert "total" not in result


@pytest.mark.parametrize("change,rows_mode", [
    ({"complete": False}, "one"),
    ({"expected_rows": None}, "one"),
    ({"expected_rows": 2}, "one"),
    ({"expected_rows": 0}, "one"),
    ({"expected_rows": 1}, "empty"),
])
def test_partial_pagination_or_truncation_cannot_assign_cost(row, change, rows_mode):
    result = run([row] if rows_mode == "one" else [], capture=capture_metadata() | change)
    assert result == {"released": False, "decision": "inconclusivo", "reason": "captura_incompleta"}


def test_empty_complete_capture_is_still_not_zero():
    result = run([], capture=capture_metadata(0))
    assert result["reason"] == "sem_linha"
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


@pytest.mark.parametrize(("individual", "total"), [("0", "0.001"), ("0.001", "0")])
def test_divergent_reported_total_never_assigns_cost(row, individual, total):
    result = run([dict(row, cost=individual)], capture=capture_metadata() | {"reported_total": total})
    assert result["reason"] == "total_divergente"
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


def test_matching_total_does_not_replace_the_individual_receipt(row):
    capture = capture_metadata() | {"reported_total": "0.0000"}
    missing = run([dict(row, cost=None)], capture=capture)
    complete = run([row], capture=capture)
    assert missing["reason"] == "custo_final_nao_confirmado"
    assert complete["decision"] == "zero" and complete["released"] is False


@pytest.mark.parametrize("total", ["-0.001", "NaN", "Infinity"])
def test_invalid_declared_total_is_not_decoded(row, total):
    result = run([row], capture=capture_metadata() | {"reported_total": total})
    assert result == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}


@pytest.mark.parametrize("change", [
    {"binding_ref": "KEY-2"},
    {"model": "inferway/modelo-ficticio"},
    {"binding_ref": "KEY-2", "model": "inferway/modelo-ficticio"},
])
def test_mixed_key_or_model_capture_cannot_erase_other_rows(row, change):
    other = dict(row, request_ref="REQ-2", cost="0.01") | change
    result = run([row, other], capture=capture_metadata(2) | {"reported_total": "0"})
    assert result == run([other, row], capture=capture_metadata(2) | {"reported_total": "0"})
    assert result["reason"] == "escopo_divergente"
    assert result["candidates"] == 1
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result and "unit" not in result


def test_attribution_cannot_override_mismatched_test_binding(row):
    result = run([dict(row, binding_ref="KEY-2")])
    assert result["reason"] == "escopo_divergente" and result["candidates"] == 0
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


@pytest.mark.parametrize("kind", ["oversized", "deeply_nested", "invalid_utf8", "non_json_constant", "limit"])
def test_cli_bounds_capture_and_returns_structured_inconclusive(tmp_path, row, kind):
    import json
    import subprocess

    from c5_historical_evidence import MAX_CAPTURE_BYTES

    correct = json.dumps(dict(capture=capture_metadata(), test_binding_ref="KEY-1",
                              attributed_request_ref="REQ-1", rows=[row])).encode("utf-8")
    if kind == "oversized":
        raw = correct.ljust(MAX_CAPTURE_BYTES + 1)
    elif kind == "deeply_nested":
        raw = b"[" * 2000 + b'"fixture-hidden-marker"' + b"]" * 2000
    elif kind == "invalid_utf8":
        raw = correct + b"\xff"
    elif kind == "non_json_constant":
        raw = correct.replace(b'"0.000"', b'NaN')
    else:
        raw = correct.ljust(MAX_CAPTURE_BYTES)
    source = tmp_path / "capture.json"
    source.write_bytes(raw)
    path = Path(__file__).parents[1] / "scripts/probes/c5_historical_evidence.py"
    result = subprocess.run([sys.executable, str(path), str(source)], check=True,
                            text=True, capture_output=True)
    assert not result.stderr
    verdict = json.loads(result.stdout)
    if kind == "limit":
        assert verdict["decision"] == "zero" and verdict["released"] is False
    else:
        assert verdict == {"released": False, "decision": "inconclusivo",
                           "reason": "entrada_invalida"}


@pytest.mark.parametrize("started_at", [
    "2026-12-19T17:01:13-02:60",
    "2026-12-19T20:01:13-00:00",
    "2026-12-19T20:01:13+24:00",
])
def test_invalid_or_unknown_iso_offset_cannot_assign_cost(row, started_at):
    result = run([dict(row, started_at=started_at)])
    assert result == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}


@pytest.mark.parametrize("started_at", [
    "2026-12-19T20:01:23Z",
    "19/12/2026 17:01:23,10 BRT",
    "2026-12-19T20:01:23.106+00:00",
])
def test_coarse_timestamp_at_stop_cannot_prove_it_is_inside_window(row, started_at):
    result = run([dict(row, started_at=started_at)])
    assert result["reason"] == "precisao_insuficiente_na_borda"
    assert result["released"] is False and result["decision"] == "inconclusivo"
    assert "total" not in result


@pytest.mark.parametrize("started_at", [
    "2026-12-19T17:01:22-03:00",
    "19/12/2026 17:01:23,105 BRT",
    "2026-12-19T20:01:23.106000Z",
])
def test_timestamp_fully_inside_window_preserves_explicit_cost(row, started_at):
    result = run([dict(row, started_at=started_at, cost="0.01")])
    assert result["decision"] == "cobranca" and result["total"] == "0.01"
    assert result["released"] is False



@pytest.mark.parametrize(("cost", "cost_exact"), [
    ("0.00", False),
    ("0.00", None),
    ("0.01", False),
])
def test_displayed_cost_is_not_exact_without_individual_precision(row, cost, cost_exact):
    capture = capture_metadata() | {"reported_total": cost}
    result = run([dict(row, cost=cost, cost_exact=cost_exact)], capture=capture)
    assert result["reason"] == "precisao_do_custo_nao_confirmada"
    assert result["released"] is False and result["decision"] == "inconclusivo"
    assert "total" not in result and "unit" not in result


@pytest.mark.parametrize("invalid", ["true", 1])
def test_cost_exact_requires_boolean_not_truthy_value(row, invalid):
    result = run([dict(row, cost_exact=invalid)])
    assert result == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}


def test_old_row_without_cost_precision_cannot_prove_zero(row):
    del row["cost_exact"]
    assert run([row]) == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}



@pytest.mark.parametrize(("individual", "reported", "decision", "total"), [
    ("0.000000000001", None, "cobranca", "0.000000000001"),
    ("0.000000000001", "0", "inconclusivo", None),
    ("123456789012.123456789012", "123456789012.123456789013", "inconclusivo", None),
    ("123456789012.123456789012", "123456789012.123456789012", "cobranca", "123456789012.123456789012"),
    ("0.000000000000", "0.000", "zero", "0"),
])
def test_cost_comparison_does_not_use_callers_decimal_precision(row, individual, reported, decision, total):
    from decimal import Inexact, Rounded, Underflow, localcontext

    with localcontext() as context:
        context.prec = 1
        context.Emin = -2
        context.traps[Inexact] = True
        context.traps[Rounded] = True
        context.traps[Underflow] = True
        result = run([dict(row, cost=individual)], capture=capture_metadata() | {"reported_total": reported})

    assert result["decision"] == decision and result["released"] is False
    if total is None:
        assert result["reason"] == "total_divergente"
        assert "total" not in result
    else:
        assert result["total"] == total



@pytest.mark.parametrize(("separator", "individual", "total"), [
    (".", "1,234", None),
    (",", "1.234", None),
    (".", "1,234.00", None),
    (",", "1.234,00", None),
    (".", "1 234.00", None),
    (".", "1\u202f234.00", None),
    (".", "0e-9", None),
    (".", "０.００", None),
    (".", "0.00", "0,000"),
    (",", "0,00", "0.000"),
])
def test_ambiguous_or_grouped_cost_does_not_conciliate(row, separator, individual, total):
    capture = capture_metadata() | {"decimal_separator": separator, "reported_total": total}
    result = run([dict(row, cost=individual)], capture=capture)
    assert result == {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}


@pytest.mark.parametrize("separator", [None, "?", ["."], 1])
def test_missing_or_invalid_decimal_convention_never_guesses(row, separator):
    result = run([row], capture=capture_metadata() | {"decimal_separator": separator})
    assert result["decision"] == "inconclusivo" and result["released"] is False
    assert "total" not in result


@pytest.mark.parametrize("separator", [".", ","])
def test_confirmed_ungrouped_decimal_is_exact_in_both_supported_conventions(row, separator):
    amount = f"1234{separator}000001"
    result = run([dict(row, cost=amount)], capture=capture_metadata() | {
        "decimal_separator": separator, "reported_total": amount,
    })
    assert result["decision"] == "cobranca" and result["total"] == "1234.000001"
    assert result["released"] is False
