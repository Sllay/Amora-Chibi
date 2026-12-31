"""C5 transport admission tests: every HTTP result here is fictional."""
import asyncio
from pathlib import Path
import sys

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts/probes"))
from c5_dm_live import ENDPOINT, EXPECTED_MODEL, InferwayOnly, LiveTransportError, TEST_BINDING, binding_present


def invoke(broker, *, url=ENDPOINT, model=EXPECTED_MODEL):
    return asyncio.run(broker.post(url, headers={}, payload={"model": model}))


def test_never_substitutes_production_binding_or_another_route():
    assert not binding_present({"INFERWAY_API_KEY": "fixture-production"})
    assert binding_present({TEST_BINDING: "fixture-test"})
    async def send(*args, **kwargs):
        pytest.fail("wrong route sent a request")
    with pytest.raises(RuntimeError, match="before dispatch"):
        invoke(InferwayOnly(send, 1), model="different-model")


@pytest.mark.parametrize(("answer", "message"), [
    (httpx.Response(429, headers={"Retry-After": "23"}), r"429; Retry-After 23s"),
    (httpx.Response(402), r"402"),
    (httpx.Response(200, json={"model": "different"}), "model mismatch"),
    (httpx.Response(200, json={"model": EXPECTED_MODEL, "usage": {"cost": "0.01"}}), "cost metadata"),
])
def test_stops_after_one_denial_without_trying_again(answer, message):
    calls = []
    async def send(*args, **kwargs):
        calls.append(args)
        return answer
    transport = InferwayOnly(send, 4)
    for _ in range(2):
        with pytest.raises(RuntimeError, match=message):
            invoke(transport)
    assert len(calls) == 1


def test_collects_only_private_receipt_metadata_and_enforces_ceiling():
    async def send(*args, **kwargs):
        return httpx.Response(200, json={"model": EXPECTED_MODEL, "id": "fixture-receipt",
                                        "usage": {"prompt_tokens": 11, "completion_tokens": 4, "cost": "0"}})
    transport = InferwayOnly(send, 1)
    assert invoke(transport).status_code == 200
    assert transport.receipts == [{"model": EXPECTED_MODEL, "request_id": "fixture-receipt", "status": 200, "cost_signal": 0}]
    with pytest.raises(RuntimeError, match="request ceiling"):
        invoke(transport)


def test_whole_batch_consumes_offline_verdict_without_node_in_runtime(tmp_path, monkeypatch):
    import json
    import subprocess
    from c5_dm_live import require_control_verdict

    corpus = {"cases": [{"id": f"case-{i:02}"} for i in range(28)]}
    rec = [{"case_id": "case-00", "revision": rev, "request_id": f"offline-sample-{rev}",
            "model": EXPECTED_MODEL, "status": 200, "cost_signal": 0}
           for rev in ("540c8b8", "e211501")]
    path = tmp_path / "verdict.json"
    root = Path(__file__).parents[1]
    result = subprocess.run(["node", str(root / "scripts/probes/c5_control_receipts.mjs"), "-"],
        input=json.dumps({"receipts": rec, "expected_case_ids": [c["id"] for c in corpus["cases"]]}),
        text=True, capture_output=True, check=True)
    verdict = json.loads(result.stdout)
    path.write_text(json.dumps(verdict))
    monkeypatch.setenv("PATH", str(tmp_path))  # App has no Node on PATH.
    require_control_verdict(path, corpus, "e211501")
    with pytest.raises(ValueError, match="not admitted"):
        require_control_verdict(path, corpus, "fffffff")
    path.write_text(json.dumps({"fictional": True, **verdict}))
    with pytest.raises(ValueError, match="not admitted"):
        require_control_verdict(path, corpus, "e211501")
    verdict["summary"]["cost_zero_explicit"] = False
    path.write_text(json.dumps(verdict))
    with pytest.raises(ValueError, match="not admitted"):
        require_control_verdict(path, corpus, "e211501")
    del verdict["summary"]
    path.write_text(json.dumps(verdict))
    with pytest.raises(ValueError, match="not admitted"):
        require_control_verdict(path, corpus, "e211501")


def test_live_outbox_wait_accepts_response_after_offline_window(monkeypatch):
    from types import SimpleNamespace
    import c5_dm_offline as probe

    elapsed = 0.0
    row = SimpleNamespace(text="Resposta útil.")
    async def tick(delay):
        nonlocal elapsed
        elapsed += delay
    store = SimpleNamespace(get_outbound=lambda _oid: row if elapsed >= 5 else None)
    monkeypatch.setattr(probe, "perf_counter", lambda: elapsed)
    monkeypatch.setattr(probe.asyncio, "sleep", tick)
    assert asyncio.run(probe.wait_for_outbox(store, "id", timeout=90)) is row
    assert 5 <= elapsed < 5.1


@pytest.mark.parametrize(("body", "calls", "reason"), [
    (None, 0, "no_provider_dispatch"), (None, 1, "outbox_timeout"),
    ("[AMORA:E_FAILURE]", 1, "unusable_outbox_reply"),
])
def test_live_failure_distinguishes_pipeline_stages(body, calls, reason):
    from types import SimpleNamespace
    from c5_dm_offline import LiveDeliveryError, require_live_delivery

    row = None if body is None else SimpleNamespace(text=body)
    with pytest.raises(LiveDeliveryError, match=reason):
        require_live_delivery(row, calls)


def test_live_failure_preserves_private_receipts_without_normal_output(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe
    from c5_dm_offline import LiveDeliveryError

    out = tmp_path / "normal.json"
    async def reject(*_args, live_transport):
        live_transport.attempts += 1
        live_transport.receipts.append({"request_id": "fictional", "status": 200, "cost_signal": 0})
        raise LiveDeliveryError("unusable_outbox_reply")
    monkeypatch.setattr(probe, "run", reject)
    args = SimpleNamespace(out=out, revision="e211501", control_verdict=None, rewrite=False)
    with pytest.raises(LiveDeliveryError):
        asyncio.run(probe.execute(args, [{"id": "case-00"}]))
    assert not out.exists()
    evidence = json.loads((tmp_path / "normal.json.failed.json").read_text())
    assert evidence == {"released": False, "reason": "unusable_outbox_reply",
                        "http_attempts": 1, "private_receipts": [
                            {"request_id": "fictional", "status": 200, "cost_signal": 0,
                             "revision": "e211501"}]}


@pytest.mark.parametrize(("content", "diagnostic"), [
    (b'\n\n{"error":{"code":"upstream_timeout"}}', "payload error"),
    (b'\n\n{"choices":[', "not JSON"),
])
def test_late_commit_is_not_a_receipt_if_final_body_fails(content, diagnostic):
    served = []
    async def send(*args, **kwargs):
        served.append(True)
        return httpx.Response(200, content=content,
                              headers={"X-Inferway-Late-Commit": "1", "X-Inferway-Cost": "0"})
    transport = InferwayOnly(send, 2)
    for _ in range(2):
        with pytest.raises(RuntimeError, match=diagnostic):
            invoke(transport)
    assert transport.attempts == len(served) == 1
    assert transport.receipts == []


@pytest.mark.parametrize("collision", [False, True])
def test_http_failure_keeps_earlier_receipt_and_preserves_original_error(tmp_path, monkeypatch, collision):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe

    out = tmp_path / "normal.json"
    original = tmp_path / "normal.json.failed.json"
    if collision:
        original.write_text("previous evidence")
    async def fake_run(*_args, live_transport):
        async def fake_send(*_args, **_kwargs):
            if live_transport.attempts == 1:
                return httpx.Response(200, json={"model": EXPECTED_MODEL,
                    "id": "fictional-earlier-receipt", "usage": {"cost": 0}})
            return httpx.Response(429, headers={"Retry-After": "11"})
        live_transport.send = fake_send
        await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                  case_id="case-00", attempt="initial")
        await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                  case_id="case-00", attempt="rewrite")

    monkeypatch.setattr(probe, "run", fake_run)
    with pytest.raises(probe.LiveTransportError, match="429; Retry-After 11s"):
        asyncio.run(probe.execute(SimpleNamespace(out=out, revision="e211501",
                                                       control_verdict=tmp_path / "fixture-verdict.json",
                                                       rewrite=True), [{"id": "case-00"}]))
    assert not out.exists()
    if collision:
        assert original.read_text() == "previous evidence"
        sidecar, = tmp_path.glob("normal.json.failed.*.json")
    else:
        sidecar = original
    assert sidecar.stat().st_mode & 0o077 == 0
    evidence = json.loads(sidecar.read_text())
    assert evidence["released"] is False
    assert evidence["http_attempts"] == 2
    assert [r["request_id"] for r in evidence["private_receipts"]] == ["fictional-earlier-receipt"]


def test_diagnostic_write_error_leaves_the_original_failure(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import c5_dm_live as probe

    async def reject(*_args, live_transport):
        live_transport.stop("Inferway transport failed; no retry")

    def unwritable(*_args):
        raise PermissionError
    monkeypatch.setattr(probe, "run", reject)
    monkeypatch.setattr(probe, "write_failed_evidence", unwritable)
    out = tmp_path / "normal.json"
    with pytest.raises(probe.LiveTransportError, match="transport failed") as caught:
        asyncio.run(probe.execute(SimpleNamespace(out=out, revision="e211501", control_verdict=None, rewrite=False), [{"id": "case-00"}]))
    assert caught.value.__notes__ == ["C5 failed evidence could not be written"]
    assert not out.exists()


def test_network_error_writes_non_admitting_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe

    async def fake_run(*_args, live_transport):
        async def failed_send(*_args, **_kwargs):
            raise httpx.ReadTimeout("fictional")
        live_transport.send = failed_send
        await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                  case_id="case-00", attempt="initial")

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "normal.json"
    with pytest.raises(probe.LiveTransportError, match="transport failed"):
        asyncio.run(probe.execute(SimpleNamespace(out=out, revision="e211501", control_verdict=None, rewrite=False), [{"id": "case-00"}]))
    evidence = json.loads((tmp_path / "normal.json.failed.json").read_text())
    assert evidence["released"] is False
    assert evidence["http_attempts"] == 1
    assert evidence["private_receipts"] == []
    assert not out.exists()


def test_control_records_missing_cost_without_calling_it_zero():
    async def send(*_args, **_kwargs):
        return httpx.Response(200, json={"model": EXPECTED_MODEL, "id": "fixture-control",
                                        "usage": {"prompt_tokens": 1}})
    transport = InferwayOnly(send, 1)
    assert invoke(transport).status_code == 200
    assert transport.receipts[0]["request_id"] == "fixture-control"
    assert "cost_signal" not in transport.receipts[0]


def test_admitted_batch_aborts_on_first_missing_cost_and_preserves_partial_receipts(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe

    calls = []
    async def fake_run(*_args, live_transport):
        async def fake_send(*_args, **_kwargs):
            calls.append(1)
            current = len(calls)
            usage = {"cost": "0.00"} if current == 1 else {"prompt_tokens": 1}
            return httpx.Response(200, json={"model": EXPECTED_MODEL,
                "id": f"fixture-{current}", "usage": usage})
        live_transport.send = fake_send
        first = await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                          case_id="case-00", attempt="initial")
        assert first.status_code == 200
        for _ in range(2):
            with pytest.raises(probe.LiveTransportError, match="batch cost metadata missing"):
                await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                          case_id="case-01", attempt="initial")
        live_transport.require_healthy()

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "batch.json"
    args = SimpleNamespace(out=out, revision="e211501", rewrite=False,
                           control_verdict=tmp_path / "validated-before-execute.json")
    with pytest.raises(probe.LiveTransportError, match="batch cost metadata missing"):
        asyncio.run(probe.execute(args, [{"id": "case-00"}, {"id": "case-01"}, {"id": "case-02"}]))
    assert len(calls) == 2 and not out.exists()
    evidence = json.loads((tmp_path / "batch.json.failed.json").read_text())
    assert evidence["released"] is False and evidence["http_attempts"] == 2
    before, stopped = evidence["private_receipts"]
    assert before["cost_signal"] == 0 and "cost_signal" not in stopped
    assert stopped["request_id"] == "fixture-2"


@pytest.mark.parametrize("mutation", ["none", "released_twice", "cost_twice", "fictional_twice",
                                     "rejected_reason", "missing_reasons", "malformed_fictional"])
def test_batch_rejects_ambiguous_or_contradictory_control_verdict_file(tmp_path, mutation):
    import json
    from c5_dm_live import require_control_verdict

    corpus = {"cases": [{"id": f"case-{i:02}"} for i in range(28)]}
    verdict = {
        "released": True,
        "reasons": [],
        "summary": {
            "control_case_id": "case-00",
            "revisions": ["540c8b8", "e211501"],
            "model": EXPECTED_MODEL,
            "control_receipts": 2,
            "expected_pairs": 28,
            "expected_initial_calls": 56,
            "max_rewrites": 28,
            "cost_zero_explicit": True,
        },
    }
    if mutation == "rejected_reason":
        verdict["reasons"] = ["fixture rejection"]
    elif mutation == "missing_reasons":
        del verdict["reasons"]
    elif mutation == "malformed_fictional":
        verdict["fictional"] = 0
    raw = json.dumps(verdict)
    if mutation == "released_twice":
        raw = raw.replace('"released": true', '"released": false, "released": true')
    elif mutation == "cost_twice":
        raw = raw.replace('"cost_zero_explicit": true',
                          '"cost_zero_explicit": false, "cost_zero_explicit": true')
    elif mutation == "fictional_twice":
        raw = '{"fictional": true, "fictional": false, ' + raw[1:]
    path = tmp_path / "verdict.json"
    path.write_text(raw, encoding="utf-8")
    if mutation == "none":
        require_control_verdict(path, corpus, "e211501")
    else:
        with pytest.raises(ValueError, match="not admitted"):
            require_control_verdict(path, corpus, "e211501")


def test_executor_marks_the_exact_corpus_bytes_it_read_without_network(tmp_path, monkeypatch):
    from hashlib import sha256
    import json
    import c5_dm_live as probe

    corpus = tmp_path / "corpus.json"
    raw = (Path(__file__).parent / "fixtures/c5_blind/corpus.json").read_bytes()
    approved_cases = json.loads(raw)["cases"]
    first_case = approved_cases[0]
    corpus.write_bytes(raw)
    out = tmp_path / "result.json"
    captured = []

    async def fixture_execute(_args, cases):
        captured.extend(cases)
        return {"run": {"transport": "fake"}, "private_receipts": []}

    monkeypatch.setattr(probe, "execute", fixture_execute)
    monkeypatch.setattr(probe.sys, "addaudithook", lambda hook: None)
    monkeypatch.setattr(probe.os, "environ", {probe.TEST_BINDING: "fictional"})
    monkeypatch.setattr(probe.sys, "argv", ["c5_dm_live.py", str(corpus), str(out),
                       "--case", first_case["id"], "--attested-test-binding", "--revision", "540c8b8"])
    probe.main()
    assert captured == [first_case]
    run_meta = json.loads(out.read_text())["run"]
    assert run_meta["corpus_sha256"] == sha256(raw).hexdigest()
    assert run_meta["revision"] == "540c8b86e8daf01faae0259b373736c3611da2b3"


@pytest.mark.parametrize(("cost_members", "usage", "header", "expected"), [
    ('"cost": 1e-400,', '{}', None, "cost metadata"),
    ('', '{"cost": 1e-400}', '0', "cost metadata"),
    ('"cost": 0.01, "cost": 0,', '{}', None, "response not JSON"),
    ('', '{"cost": 0.01, "cost": 0}', '0', "response not JSON"),
    ('"cost": -0,', '{}', None, "cost metadata"),
    ('"cost": NaN,', '{}', None, "response not JSON"),
])
def test_wire_provider_cost_cannot_round_or_overwrite_a_charge(cost_members, usage, header, expected):
    calls = []
    body = ('{' + cost_members + f'"model":"{EXPECTED_MODEL}", '
            f'"id":"fixture-provider", "usage":{usage}' + '}')
    headers = {"X-Inferway-Cost": header} if header is not None else {}

    async def send(*args, **kwargs):
        calls.append(args)
        return httpx.Response(200, headers=headers, content=body.encode())

    broker = InferwayOnly(send, 4, require_explicit_zero=True)
    for _ in range(2):
        with pytest.raises(RuntimeError, match=expected):
            invoke(broker)
    assert len(calls) == 1
    assert broker.receipts == []


def test_wire_provider_accepts_exact_decimal_zero_without_another_signal():
    body = f'{{"model":"{EXPECTED_MODEL}", "id":"fixture-zero", "usage":{{"cost":0.000}}}}'

    async def send(*args, **kwargs):
        return httpx.Response(200, content=body.encode())

    broker = InferwayOnly(send, 1, require_explicit_zero=True)
    assert invoke(broker).status_code == 200
    assert broker.receipts[0]["cost_signal"] == 0


@pytest.mark.parametrize(("request_id", "expected"), [
    (None, "batch request ID missing or invalid"),
    ("", "batch request ID missing or invalid"),
    ("   ", "batch request ID missing or invalid"),
    ("fixture id with whitespace", "batch request ID missing or invalid"),
    (17, "batch request ID missing or invalid"),
    ("fixture-first", "batch request ID repeated"),
])
def test_admitted_batch_stops_on_missing_or_repeated_request_id(tmp_path, monkeypatch, request_id, expected):
    import json
    from types import SimpleNamespace
    import c5_dm_live as probe

    calls = []

    async def fake_run(*_args, live_transport):
        async def fake_send(*_args, **_kwargs):
            calls.append(1)
            assert len(calls) <= 2, "o transporte chegou a uma terceira chamada depois do recibo inválido"
            value = "fixture-first" if len(calls) == 1 else request_id
            body = {"model": EXPECTED_MODEL, "usage": {"cost": "0.00"}}
            if value is not None:
                body["id"] = value
            return httpx.Response(200, json=body)
        live_transport.send = fake_send
        for case_id in ["case-00", "case-01", "case-02"]:
            try:
                await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                          case_id=case_id, attempt="initial")
            except probe.LiveTransportError:
                if case_id == "case-01":
                    continue  # Even an accidental retry may not reach the provider.
                raise

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "batch.json"
    args = SimpleNamespace(out=out, revision="e211501", rewrite=False,
                           control_verdict=tmp_path / "verified-control.json")
    with pytest.raises(probe.LiveTransportError, match=expected):
        asyncio.run(probe.execute(args, [{"id": "case-00"}, {"id": "case-01"}, {"id": "case-02"}]))
    assert len(calls) == 2 and not out.exists()
    failed = json.loads((tmp_path / "batch.json.failed.json").read_text())
    assert failed["released"] is False and failed["http_attempts"] == 2
    assert failed["private_receipts"][0]["request_id"] == "fixture-first"
    assert failed["private_receipts"][1]["request_id"] == (
        "fixture-first" if request_id == "fixture-first" else None
    )


@pytest.mark.parametrize("mode", ["control", "batch"])
def test_live_probe_rejects_modified_corpus_even_when_all_28_ids_match(tmp_path, monkeypatch, capsys, mode):
    import json
    import c5_dm_live as probe

    original = Path(__file__).parent / "fixtures/c5_blind/corpus.json"
    corpus = json.loads(original.read_text(encoding="utf-8"))
    corpus["cases"][0]["user_message"] += " Alteração fictícia fora do corpus aprovado."
    altered = tmp_path / "different-corpus.json"
    altered.write_text(json.dumps(corpus, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "result.json"
    calls = []

    async def fixture_execute(_args, cases):
        calls.extend(cases)
        return {"run": {"transport": "fake"}, "private_receipts": []}

    monkeypatch.setattr(probe, "execute", fixture_execute)
    monkeypatch.setattr(probe.sys, "addaudithook", lambda hook: None)
    monkeypatch.setattr(probe.os, "environ", {probe.TEST_BINDING: "fictional"})
    first_id = corpus["cases"][0]["id"]
    if mode == "control":
        mode_args = ["--case", first_id]
    else:
        verdict = tmp_path / "control.json"
        verdict.write_text(json.dumps({
            "released": True, "reasons": [],
            "summary": {
                "revisions": ["540c8b8", "e211501"], "model": EXPECTED_MODEL,
                "control_receipts": 2, "expected_pairs": 28, "expected_initial_calls": 56,
                "max_rewrites": 28, "cost_zero_explicit": True, "control_case_id": first_id,
            },
        }), encoding="utf-8")
        mode_args = ["--control-verdict", str(verdict)]

    monkeypatch.setattr(probe.sys, "argv", [
        "c5_dm_live.py", str(altered), str(out), "--attested-test-binding", "--revision", "540c8b8", *mode_args,
    ])
    with pytest.raises(SystemExit) as stopped:
        probe.main()
    assert stopped.value.code == 2
    assert "approved corpus" in capsys.readouterr().err
    assert not calls and not out.exists()


@pytest.mark.parametrize("revisions", [
    ["540c8b8", "aaaaaaa"],
    ["540c8b8", "313ea9d"],
    ["540c8b8", "9c6e03c"],
    ["540c8b8", "a19a8c9"],
    ["540c8b8", "540c8b86e8daf01faae0259b373736c3611da2b3"],
    ["bbbbbbb", "e211501"],
])
def test_admission_rejects_control_verdict_for_a_different_revision_pair(tmp_path, revisions):
    import json
    from c5_dm_live import require_control_verdict

    corpus = {"cases": [{"id": "casual-01"}]}
    verdict = tmp_path / "control.json"
    verdict.write_text(json.dumps({
        "released": True, "reasons": [],
        "summary": {
            "revisions": revisions, "model": EXPECTED_MODEL, "control_receipts": 2,
            "expected_pairs": 28, "expected_initial_calls": 56, "max_rewrites": 28,
            "cost_zero_explicit": True, "control_case_id": "casual-01",
        },
    }), encoding="utf-8")
    current_revision = "e211501" if revisions[1] == "e211501" else "540c8b8"
    with pytest.raises(ValueError, match="not admitted"):
        require_control_verdict(verdict, corpus, current_revision)


def test_live_approved_revision_constants_match_the_offline_package_recipe():
    import re
    from c5_dm_live import APPROVED_REVISIONS, canonical_revision

    script = (Path(__file__).parents[1] / "scripts/probes/c5_pack_runtime.sh").read_text()
    assert set(re.findall(r"^(?:base|candidate)=([0-9a-f]{40})$", script, re.M)) == APPROVED_REVISIONS
    assert {canonical_revision(revision[:7]) for revision in APPROVED_REVISIONS} == APPROVED_REVISIONS
    with pytest.raises(ValueError):
        canonical_revision("fffffff")


@pytest.mark.parametrize(("mode", "revision", "rewrite", "allowed"), [
    ("control", "e211501", True, False),
    ("control", "540c8b8", True, False),
    ("batch", "540c8b8", True, False),
    ("batch", "e211501", True, True),
    ("control", "e211501", False, True),
    ("batch", "540c8b8", False, True),
])
def test_rewrite_is_only_available_to_the_admitted_candidate_batch(
        tmp_path, monkeypatch, capsys, mode, revision, rewrite, allowed):
    import json
    import c5_dm_live as probe

    corpus = Path(__file__).parent / "fixtures/c5_blind/corpus.json"
    out = tmp_path / "result.json"
    calls = []

    async def fixture_execute(args, cases):
        calls.append((args, len(cases), probe.os.environ["AMORA_C5_INFERWAY_RETRY"]))
        return {"run": {"transport": "fake"}, "private_receipts": []}

    monkeypatch.setattr(probe, "execute", fixture_execute)
    monkeypatch.setattr(probe.sys, "addaudithook", lambda hook: None)
    monkeypatch.setattr(probe.os, "environ", {probe.TEST_BINDING: "fictional"})
    if mode == "control":
        mode_args = ["--case", "casual-01"]
    else:
        verdict = tmp_path / "control.json"
        verdict.write_text(json.dumps({
            "released": True, "reasons": [],
            "summary": {
                "revisions": ["540c8b8", "e211501"], "model": EXPECTED_MODEL,
                "control_receipts": 2, "expected_pairs": 28, "expected_initial_calls": 56,
                "max_rewrites": 28, "cost_zero_explicit": True, "control_case_id": "casual-01",
            },
        }), encoding="utf-8")
        mode_args = ["--control-verdict", str(verdict)]
    monkeypatch.setattr(probe.sys, "argv", [
        "c5_dm_live.py", str(corpus), str(out), "--attested-test-binding", "--revision", revision,
        *mode_args, *(["--rewrite"] if rewrite else []),
    ])
    if allowed:
        probe.main()
        assert len(calls) == 1
        assert calls[0][1:] == (1 if mode == "control" else 28, "1" if rewrite else "0")
    else:
        with pytest.raises(SystemExit) as rejected:
            probe.main()
        assert rejected.value.code == 2
        assert "--rewrite is only allowed for the admitted candidate batch" in capsys.readouterr().err
        assert not calls and not out.exists()


def test_direct_executor_rejects_out_of_scope_rewrite_before_creating_http_client(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import c5_dm_live as probe

    def unexpected_client(*_args, **_kwargs):
        pytest.fail("cliente HTTP criado antes de validar o escopo da reescrita")

    monkeypatch.setattr(probe.httpx, "AsyncClient", unexpected_client)
    args = SimpleNamespace(out=tmp_path / "unused.json", revision="540c8b8",
                           rewrite=True, control_verdict=tmp_path / "fixture-verdict.json")
    with pytest.raises(ValueError, match="only allowed for the admitted candidate"):
        asyncio.run(probe.execute(args, []))


@pytest.mark.parametrize(("rewrite", "sequence", "sent"), [
    (True, [("one", "initial"), ("one", "rewrite"), ("one", "rewrite")], 2),
    (True, [("one", "rewrite")], 0),
    (True, [("one", "initial"), ("one", "initial")], 1),
    (True, [("outside", "initial")], 0),
    (True, [("one", None)], 0),
    (False, [("one", "initial"), ("one", "rewrite")], 1),
])
def test_executor_rejects_attempts_outside_the_selected_case_sequence(tmp_path, monkeypatch, rewrite, sequence, sent):
    import json
    from types import SimpleNamespace
    import c5_dm_live as probe

    calls = []

    async def fake_run(*_args, live_transport):
        async def fake_send(*_args, **_kwargs):
            calls.append(1)
            return httpx.Response(200, json={"model": EXPECTED_MODEL,
                "id": f"fixture-attempt-{len(calls)}", "usage": {"cost": 0}})
        live_transport.send = fake_send
        for case_id, phase in sequence:
            await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                      case_id=case_id, attempt=phase)
        return {"run": {"transport": "fake"}}

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "batch.json"
    args = SimpleNamespace(out=out, revision="e211501", rewrite=rewrite,
                           control_verdict=tmp_path / "fixture-verdict.json")
    with pytest.raises(probe.LiveTransportError, match="case request sequence rejected"):
        asyncio.run(probe.execute(args, [{"id": "one"}, {"id": "two"}]))
    assert len(calls) == sent and not out.exists()
    sidecar = json.loads((tmp_path / "batch.json.failed.json").read_text())
    assert sidecar["http_attempts"] == sent and sidecar["released"] is False
    assert len(sidecar["private_receipts"]) == sent


def test_case_limits_reset_by_case_not_by_attempt_order(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import c5_dm_live as probe

    calls = []

    async def fake_run(*_args, live_transport):
        async def fake_send(*_args, **_kwargs):
            calls.append(1)
            return httpx.Response(200, json={"model": EXPECTED_MODEL,
                "id": f"fixture-attempt-{len(calls)}", "usage": {"cost": 0}})
        live_transport.send = fake_send
        for case_id, phase in [("one", "initial"), ("two", "initial"), ("one", "rewrite"), ("two", "rewrite")]:
            await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                      case_id=case_id, attempt=phase)
        return {"run": {"transport": "fake"}}

    monkeypatch.setattr(probe, "run", fake_run)
    args = SimpleNamespace(out=tmp_path / "batch.json", revision="e211501", rewrite=True,
                           control_verdict=tmp_path / "fixture-verdict.json")
    result = asyncio.run(probe.execute(args, [{"id": "one"}, {"id": "two"}]))
    assert len(calls) == len(result["private_receipts"]) == 4


def test_masked_transport_failure_preserves_specific_reason(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe
    from c5_dm_offline import LiveDeliveryError

    async def fake_run(*_args, live_transport):
        async def denied(*_args, **_kwargs):
            return httpx.Response(429, headers={"Retry-After": "23"})
        live_transport.send = denied
        try:
            await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                      case_id="case-00", attempt="initial")
        except probe.LiveTransportError:
            # Core turns provider failure into an unusable outbox reply.
            raise LiveDeliveryError("unusable_outbox_reply")

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "normal.json"
    args = SimpleNamespace(out=out, revision="540c8b8", control_verdict=None, rewrite=False)
    with pytest.raises(LiveDeliveryError) as caught:
        asyncio.run(probe.execute(args, [{"id": "case-00"}]))
    assert caught.value.__notes__ == ["Inferway HTTP 429; Retry-After 23s; no retry"]
    evidence = json.loads((tmp_path / "normal.json.failed.json").read_text())
    assert evidence == {"released": False, "reason": "Inferway HTTP 429; Retry-After 23s; no retry",
                        "http_attempts": 1, "private_receipts": []}
    assert not out.exists()


def test_scoped_dns_copies_audit_permission_without_opening_other_tasks():
    import subprocess
    import os
    import textwrap
    code = textwrap.dedent("""
        import asyncio, sys
        from c5_dm_live import network_guard, _ALLOWED_HTTP, send_with_scoped_dns
        sys.addaudithook(network_guard)
        async def exercise():
            loop = asyncio.get_running_loop()
            async def denied():
                try:
                    await loop.getaddrinfo("localhost", 443)
                except RuntimeError as e:
                    assert "non-Inferway network forbidden" in str(e)
                else:
                    raise AssertionError("DNS escaped the guard")
            async def scoped():
                # localhost resolves locally; no provider or network connection.
                assert await loop.getaddrinfo("localhost", 443)
            denied_task = asyncio.create_task(denied())
            token = _ALLOWED_HTTP.set(True)
            try:
                await send_with_scoped_dns(scoped)
            finally:
                _ALLOWED_HTTP.reset(token)
            await denied_task
            await denied()
        asyncio.run(exercise())
    """)
    paths = [str(Path(__file__).parents[1] / p) for p in ("core", "scripts/probes")]
    result = subprocess.run([sys.executable, "-c", code],
                            env={**os.environ, "PYTHONPATH": ":".join(paths)},
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_qwen4_reasoning_disabled_and_diagnostic_does_not_capture_text():
    async def send(_url, *, headers, json):
        assert json["model"] == EXPECTED_MODEL
        assert json["reasoning_effort"] == "none"
        assert json["max_tokens"] == 180
        return httpx.Response(200, json={
            "model": EXPECTED_MODEL, "id": "fixture-qwen4",
            "usage": {"cost": 0}, "choices": [{
                "finish_reason": "length",
                "message": {"role": "assistant", "content": "",
                            "reasoning_content": "fictional-private-text"},
            }],
        })
    transport = InferwayOnly(send, 1)
    asyncio.run(transport.post(ENDPOINT, headers={}, payload={
        "model": EXPECTED_MODEL, "max_tokens": 180}))
    assert transport.response_diagnostics == [{
        "finish": "length", "role": "assistant",
        "content_present": False, "json_object": False,
    }]
    assert "fictional-private-text" not in repr(transport.response_diagnostics)


def test_owner_authorized_free_ledger_keeps_cost_pending_and_rejects_bad_id():
    async def send(_url, *, headers, json):
        return httpx.Response(200, json={
            "model": EXPECTED_MODEL, "id": "fixture-ledger",
            "usage": {"prompt_tokens": 1}})
    broker = InferwayOnly(send, 2, require_explicit_zero=True, defer_free_ledger=True)
    assert invoke(broker).status_code == 200
    assert "cost_signal" not in broker.receipts[0]
    with pytest.raises(LiveTransportError, match="request ID repeated"):
        invoke(broker)
    assert broker.attempts == 2


def test_cancelled_dispatch_survives_core_timeout_and_identifies_attempt(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import json
    import c5_dm_live as probe
    from c5_dm_offline import LiveDeliveryError

    async def fake_run(*_args, live_transport):
        async def send(*_args, **_kwargs):
            if live_transport.attempts == 1:
                return httpx.Response(200, json={"model": EXPECTED_MODEL,
                    "id": "fixture-initial", "usage": {"cost": 0}})
            await asyncio.Event().wait()
        live_transport.send = send
        await live_transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL},
                                  case_id="one", attempt="initial")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(live_transport.post(ENDPOINT, headers={},
                payload={"model": EXPECTED_MODEL}, case_id="one", attempt="rewrite"), .01)
        raise LiveDeliveryError("unusable_outbox_reply")

    monkeypatch.setattr(probe, "run", fake_run)
    out = tmp_path / "batch.json"
    args = SimpleNamespace(out=out, revision="e211501", rewrite=True,
                           control_verdict=tmp_path / "fixture-verdict.json")
    with pytest.raises(LiveDeliveryError):
        asyncio.run(probe.execute(args, [{"id": "one"}]))
    sidecar = json.loads((tmp_path / "batch.json.failed.json").read_text())
    assert sidecar["released"] is False and not out.exists()
    assert len(sidecar["private_receipts"]) == 1 and sidecar["http_attempts"] == 2
    assert sidecar["reason"] == "Inferway dispatch cancelled before receipt; no retry"
    assert sidecar["interrupted_dispatch"]["case_id"] == "one"
    assert sidecar["interrupted_dispatch"]["attempt"] == "rewrite"
    assert sidecar["interrupted_dispatch"]["elapsed_ms"] >= 0


def test_live_diagnostics_identify_question_shape_without_rejected_text():
    import json
    async def send(_url, **_kwargs):
        return httpx.Response(200, json={"model": EXPECTED_MODEL, "id": "fixture-shape",
            "usage": {"cost": 0}, "choices": [{"finish_reason": "stop", "message": {"role": "assistant",
            "content": json.dumps({"closing": "question", "moves": [{"kind": "respond", "text": "Resposta fictícia. Diz aí o teu nome secreto."}]})}}]})
    transport = InferwayOnly(send, 1)
    asyncio.run(transport.post(ENDPOINT, headers={}, payload={"model": EXPECTED_MODEL}))
    assert transport.response_diagnostics[0]["frame_shape"] == {"closing": "question", "question_count": 1,
        "question_move_count": 0, "last_move_has_question": True}
    assert "nome secreto" not in repr(transport.response_diagnostics)


def test_candidate_control_rewrite_is_explicit_single_case_and_never_base(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import c5_dm_live as probe
    a = SimpleNamespace(out=tmp_path / "unused", control_verdict=None, case="casual-01",
                        revision=probe.CANDIDATE_REVISION, rewrite=True, candidate_control_rewrite=True)
    probe.require_rewrite_scope(a)
    for changes in ({"revision": probe.BASE_REVISION}, {"case": "opiniao-01"}, {"rewrite": False},
                    {"candidate_control_rewrite": False}):
        invalid = SimpleNamespace(**(vars(a) | changes))
        with pytest.raises(ValueError):
            probe.require_rewrite_scope(invalid)
    def unexpected_client(*_args, **_kwargs):
        pytest.fail("HTTP before checking exact candidate control case")
    monkeypatch.setattr(probe.httpx, "AsyncClient", unexpected_client)
    with pytest.raises(ValueError, match="exactly the pinned control case"):
        asyncio.run(probe.execute(a, [{"id": "casual-01"}, {"id": "casual-02"}]))


def test_control_rewrite_receipts_need_explicit_admission_and_three_distinct_ids(tmp_path):
    import json
    import c5_dm_live as probe
    rows = [{"request_id": f"fixture-{i}", "model": EXPECTED_MODEL, "status": 200,
             "case_id": "casual-01", "revision": revision, "attempt": attempt}
            for i, (revision, attempt) in enumerate([(probe.BASE_REVISION, "initial"),
                (probe.CANDIDATE_REVISION, "initial"), (probe.CANDIDATE_REVISION, "rewrite")])]
    file = tmp_path / "proof.json"
    corpus = {"cases": [{"id": "casual-01"}]}
    file.write_text(json.dumps(rows))
    with pytest.raises(ValueError):
        probe.require_technical_control(file, corpus)
    probe.require_technical_control(file, corpus, allow_candidate_control_rewrite=True)
    for patch in ({"request_id": rows[0]["request_id"]}, {"revision": probe.BASE_REVISION},
                  {"attempt": "initial"}, {"case_id": "casual-02"}, {"status": 402}, {"cost_signal": 1}):
        file.write_text(json.dumps([*rows[:2], rows[2] | patch]))
        with pytest.raises(ValueError):
            probe.require_technical_control(file, corpus, allow_candidate_control_rewrite=True)
    file.write_text(json.dumps([*rows, rows[2] | {"request_id": "extra"}]))
    with pytest.raises(ValueError):
        probe.require_technical_control(file, corpus, allow_candidate_control_rewrite=True)
