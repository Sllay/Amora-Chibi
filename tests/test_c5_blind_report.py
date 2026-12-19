from copy import deepcopy
import importlib.util
from pathlib import Path
from random import Random

import pytest

spec = importlib.util.spec_from_file_location(
    "c5_blind_report", Path(__file__).parents[1] / "scripts/probes/c5_blind_report.py"
)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def fixture(prefix):
    return {
        "run": {"model": "stub", "transport": "fake", "concurrency": 3, "delivery_boundary": "fake_ack"},
        "cases": [
            {"id": str(i), "input": f"turno {i}", "text": f"{prefix} {i}",
             "latency_ms": i + 1, "input_tokens": 2, "output_tokens": 3}
            for i in range(20)
        ],
    }


def test_blind_labels_stay_separate_and_metrics_use_observed_samples():
    pairs, key = report.comparison(fixture("um"), fixture("outro"), random=Random(5))
    assert {frozenset(p) for p in pairs} == {frozenset(("id", "input", "A", "B"))}
    assert key["base"] == {"n": 20, "p50_ms": 10.5, "p95_ms": 19,
                           "input_tokens": 40, "output_tokens": 60}
    for pair in pairs:
        i = pair["id"]
        assert {pair["A"], pair["B"]} == {f"um {i}", f"outro {i}"}
        assert pair["A"] == f"um {i}" if key["labels"][i]["A"] == "base" else pair["A"] == f"outro {i}"


@pytest.mark.parametrize("field, value", [("concurrency", 1), ("model", "other"), ("transport", "real"),
                                          ("delivery_boundary", "enqueue")])
def test_requires_same_run_conditions(field, value):
    base = fixture("um")
    candidate = deepcopy(base)
    candidate["run"][field] = value
    with pytest.raises(ValueError, match="same model"):
        report.comparison(base, candidate)


def test_does_not_score_missing_response_or_treat_missing_tokens_as_zero():
    base, candidate = fixture("um"), fixture("dois")
    candidate["cases"][0]["output_tokens"] = None
    _, key = report.comparison(base, candidate)
    assert key["candidate"]["output_tokens"] is None
    candidate["cases"][0]["input"] = "outro turno"
    with pytest.raises(ValueError, match="inputs differ"):
        report.comparison(base, candidate)
    candidate["cases"][0]["text"] = ""
    with pytest.raises(ValueError, match="completed response"):
        report.comparison(base, candidate)
