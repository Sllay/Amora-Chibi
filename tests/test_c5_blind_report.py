from copy import deepcopy
from hashlib import sha256
import json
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


def workbook_corpus(base):
    return {"cases": [
        {"id": row["id"], "user_message": row["input"], "category": "fixture",
         "setup": {"history": [{"role": "user", "text": "Olá, café"}],
                   "memories": ["Memória fictícia"]},
         "must_not": ["Restrição fictícia"]}
        for row in base["cases"]
    ]}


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



@pytest.mark.parametrize("candidate_revision", [None, "fixture-not-a-commit", "540c8b8"])
def test_live_comparison_requires_distinct_known_revisions(candidate_revision):
    base, candidate = fixture("base"), fixture("candidata")
    base["run"].update(transport="inferway_live", revision="540c8b8")
    candidate["run"].update(transport="inferway_live", revision=candidate_revision)
    with pytest.raises(ValueError, match="distinct Git revisions"):
        report.comparison(base, candidate)


def test_live_comparison_retains_revision_only_in_private_summary():
    base, candidate = fixture("base"), fixture("candidata")
    base["run"].update(transport="inferway_live", revision="540c8b8")
    candidate["run"].update(transport="inferway_live", revision="313ea9d")
    raw = json.dumps(workbook_corpus(base), ensure_ascii=False).encode("utf-8")
    fingerprint = sha256(raw).hexdigest()
    for arm, run in (("base", base), ("candidate", candidate)):
        run["run"]["corpus_sha256"] = fingerprint
        run["private_receipts"] = [
            {"request_id": f"fixture-{arm}-{row['id']}", "case_id": row["id"],
             "attempt": "initial", "revision": run["run"]["revision"],
             "status": 200, "model": "fixture"}
            for row in run["cases"]
        ]
    pairs, key = report.comparison(base, candidate, corpus_bytes=raw)
    assert key["run"]["corpus_sha256"] == fingerprint
    assert key["base"]["revision"] == "540c8b8"
    assert key["candidate"]["revision"] == "313ea9d"
    assert {frozenset(pair) for pair in pairs} == {frozenset(("id", "input", "A", "B"))}
    assert "fixture-base-0" not in json.dumps(key)
    module = (Path(__file__).parents[1] / "scripts/probes/c5_receipts_wire.mjs").as_uri()
    import subprocess
    node = f'''        import {{ readFileSync }} from 'node:fs';
        import {{ batchReceiptSetId }} from {json.dumps(module)};
        console.log(batchReceiptSetId('base', JSON.parse(readFileSync(0, 'utf8'))));
    '''
    result = subprocess.run(["node", "--input-type=module", "-e", node], check=True,
                            input=json.dumps(base["private_receipts"]), text=True, capture_output=True)
    assert result.stdout.strip() == key["base"]["receipt_set_id"]


def test_workbook_identity_matches_node_for_exact_utf8_and_ab():
    import json
    import subprocess

    base, candidate = fixture("Olá 👋\nlinha"), fixture("Outro ç: café")
    base["cases"][0]["input"] = candidate["cases"][0]["input"] = 'Você disse "oi"?'
    corpus = workbook_corpus(base)
    pairs, private = report.comparison(base, candidate, random=Random(5),
                                       corpus_bytes=json.dumps(corpus).encode())
    module = (Path(__file__).parents[1] / "scripts/probes/c5_review_identity.mjs").as_uri()
    node = f'''
        import {{ readFileSync }} from 'node:fs';
        import {{ reviewPairSetId, reviewKeyId }} from {json.dumps(module)};
        const fixture = JSON.parse(readFileSync(0, 'utf8'));
        console.log(reviewPairSetId(fixture.pairs, fixture.corpus.cases));
        const labels = Object.entries(fixture.labels).map(([case_id, sides]) => ({{case_id, ...sides}}));
        console.log(reviewKeyId(fixture.pair_set_id, fixture.corpus_sha256, labels));
    '''
    fingerprint = sha256(json.dumps(corpus).encode()).hexdigest()
    out = subprocess.run(["node", "--input-type=module", "-e", node], input=json.dumps({
        "pairs": pairs, "corpus": corpus, "labels": private["labels"],
        "pair_set_id": private["pair_set_id"], "corpus_sha256": fingerprint,
    }), text=True, check=True, capture_output=True)
    assert out.stdout.splitlines() == [private["pair_set_id"], private["review_key_id"]]
    assert all("review_key_id" not in pair for pair in pairs)
    assert report.review_pair_set_id(list(reversed(pairs)), corpus) == private["pair_set_id"]
    pairs[0]["A"], pairs[0]["B"] = pairs[0]["B"], pairs[0]["A"]
    assert report.review_pair_set_id(pairs, corpus) != private["pair_set_id"]


@pytest.mark.parametrize("mismatch", ["one_arm", "changed_context", "missing"])
def test_live_comparison_rejects_a_corpus_different_from_the_one_read_by_either_arm(mismatch):
    base, candidate = fixture("base"), fixture("candidata")
    corpus = workbook_corpus(base)
    raw = json.dumps(corpus, ensure_ascii=False).encode("utf-8")
    fingerprint = sha256(raw).hexdigest()
    base["run"].update(transport="inferway_live", revision="540c8b8", corpus_sha256=fingerprint)
    candidate["run"].update(transport="inferway_live", revision="313ea9d", corpus_sha256=fingerprint)
    if mismatch == "one_arm":
        candidate["run"]["corpus_sha256"] = "f" * 64
    elif mismatch == "missing":
        del candidate["run"]["corpus_sha256"]
    else:
        corpus["cases"][0]["setup"]["memories"] = ["Contexto diferente com a mesma mensagem."]
        raw = json.dumps(corpus, ensure_ascii=False).encode("utf-8")
    with pytest.raises(ValueError, match="same verified corpus"):
        report.comparison(base, candidate, corpus_bytes=raw)


@pytest.fixture
def comparison_cli(tmp_path, monkeypatch):
    import sys

    base, candidate = fixture("base"), fixture("candidata")
    left, right, pairs, key, corpus = (tmp_path / name for name in (
        "base.json", "candidate.json", "pairs.json", "private.json", "corpus.json"))
    for path, data in ((left, base), (right, candidate), (corpus, workbook_corpus(base))):
        path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["c5_blind_report", *map(str, (left, right, pairs, key)),
                                     "--corpus", str(corpus)])
    return pairs, key


def test_existing_private_key_never_exposes_new_pairs(comparison_cli):
    pairs, key = comparison_cli
    key.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        report.main()
    assert not pairs.exists()
    assert key.read_bytes() == b"original"


def test_incomplete_key_write_never_exposes_new_pairs(comparison_cli, monkeypatch):
    pairs, key = comparison_cli
    dump = json.dump

    def fail_private(data, stream, **kwargs):
        if isinstance(data, dict) and "labels" in data:
            stream.write('{"labels":')
            raise OSError("fixture: disk full")
        return dump(data, stream, **kwargs)

    monkeypatch.setattr(report.json, "dump", fail_private)
    with pytest.raises(OSError, match="disk full"):
        report.main()
    assert not pairs.exists()
    assert not key.exists()
    assert not list(pairs.parent.glob("*.tmp"))


def test_emits_blinded_pairs_and_owner_only_private_key(comparison_cli):
    pairs, key = comparison_cli
    report.main()
    public = json.loads(pairs.read_bytes())
    assert set(public) == {"fictional", "pairs"}
    assert public["fictional"] is True
    assert all(set(pair) == {"id", "input", "A", "B"} for pair in public["pairs"])
    assert len(json.loads(key.read_bytes())["labels"]) == 20
    assert key.stat().st_mode & 0o777 == 0o600
    assert not list(pairs.parent.glob("*.tmp"))


def test_pair_publication_does_not_clobber_a_concurrent_output(comparison_cli, monkeypatch):
    pairs, key = comparison_cli
    link = report.os.link

    def collide(source, destination):
        if destination == pairs:
            assert len(json.loads(key.read_bytes())["labels"]) == 20
            destination.write_bytes(b"other execution")
        return link(source, destination)

    monkeypatch.setattr(report.os, "link", collide)
    with pytest.raises(FileExistsError):
        report.main()
    assert pairs.read_bytes() == b"other execution"
    assert not list(pairs.parent.glob("*.tmp"))


@pytest.mark.parametrize(("source", "old", "new"), [
    ("base.json", '"text":', '"\\u0074ext":"resposta fictícia anterior","text":'),
    ("candidate.json", '"latency_ms":', '"latency_ms":999,"latency_ms":'),
    ("corpus.json", '"category":', '"category":"categoria anterior","category":'),
    ("base.json", '"latency_ms": 1,', '"latency_ms": NaN,'),
])
def test_cli_rejects_ambiguous_runtime_artifacts_before_writing_outputs(
    comparison_cli, source, old, new,
):
    pairs, key = comparison_cli
    artifact = pairs.parent / source
    raw = artifact.read_text(encoding="utf-8")
    assert old in raw
    artifact.write_text(raw.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(SystemExit) as result:
        report.main()
    assert result.value.code == 2
    assert not pairs.exists()
    assert not key.exists()


@pytest.mark.parametrize("marker", ["base", "candidate_run", "fake_transport"])
def test_comparison_keeps_simulation_out_of_private_review_evidence(marker):
    base, candidate = fixture("base"), fixture("candidata")
    corpus_raw = json.dumps(workbook_corpus(base), ensure_ascii=False).encode("utf-8")
    if marker != "fake_transport":
        for arm, revision, run in (("base", "540c8b8", base), ("candidate", "313ea9d", candidate)):
            run["run"].update(transport="inferway_live", revision=revision,
                              corpus_sha256=sha256(corpus_raw).hexdigest())
            run["private_receipts"] = [
                {"request_id": f"fixture-{arm}-{row['id']}", "case_id": row["id"],
                 "attempt": "initial", "revision": revision, "status": 200, "model": "stub"}
                for row in run["cases"]
            ]
        if marker == "base":
            base["fictional"] = True
        else:
            candidate["run"]["fictional"] = True
    pairs, private = report.comparison(base, candidate, corpus_bytes=corpus_raw)
    assert private["fictional"] is True
    assert all(set(pair) == {"id", "input", "A", "B"} for pair in pairs)


def test_exact_matching_answers_are_bound_to_the_private_key():
    base, candidate = fixture("base"), fixture("candidata")
    candidate["cases"][0]["text"] = base["cases"][0]["text"]
    raw = json.dumps(workbook_corpus(base)).encode("utf-8")
    pairs, private = report.comparison(base, candidate, random=Random(5), corpus_bytes=raw)
    assert private["identical_pairs"] == ["0"]
    assert not any("identical_pairs" in pair for pair in pairs)
    assert private["review_key_id"] != report.review_key_id(
        private["pair_set_id"], sha256(raw).hexdigest(), private["labels"],
    )
    import subprocess

    module = (Path(__file__).parents[1] / "scripts/probes/c5_review_identity.mjs").as_uri()
    js = f"""
        import {{ readFileSync }} from 'node:fs';
        import {{ reviewKeyId }} from {json.dumps(module)};
        const d = JSON.parse(readFileSync(0, 'utf8'));
        const labels = Object.entries(d.labels).map(([case_id, sides]) => ({{case_id, ...sides}}));
        console.log(reviewKeyId(d.pair_set_id, d.corpus_sha256, labels, d.identical_pairs));
    """
    value = subprocess.run(["node", "--input-type=module", "-e", js], check=True,
                           input=json.dumps({**private, "corpus_sha256": sha256(raw).hexdigest()}),
                           text=True, capture_output=True)
    assert value.stdout.strip() == private["review_key_id"]


@pytest.mark.parametrize(("location", "marker"), [("root", 0), ("run", None), ("run", "false")])
def test_comparison_does_not_discard_malformed_provenance(location, marker):
    base, candidate = fixture("base"), fixture("candidata")
    target = candidate if location == "root" else candidate["run"]
    target["fictional"] = marker
    with pytest.raises(ValueError, match="fictional"):
        report.comparison(base, candidate)
