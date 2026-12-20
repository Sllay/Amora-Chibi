"""The real launcher against local archives; an inert interpreter stops the test."""
import hashlib
import io
import re
import subprocess
import tarfile
from pathlib import Path

import pytest


LAUNCHER = Path(__file__).parents[1] / "scripts/probes/c5_control_bootstrap.sh"


def make_archive(path, manifest, executor=True, content=b"fictional executor"):
    def add(archive, name, body):
        item = tarfile.TarInfo(name)
        item.size = len(body)
        archive.addfile(item, io.BytesIO(body))

    with tarfile.open(path, "w:gz") as archive:
        if manifest is not None:
            add(archive, "revisions.txt", manifest)
        if executor:
            add(archive, "probes/c5_dm_live.py", content)


@pytest.mark.parametrize(("case", "marker"), [
    ("wrong_base", "PACKAGE_REVISION_MISMATCH"),
    ("wrong_candidate", "PACKAGE_REVISION_MISMATCH"),
    ("wrong_probe", "PACKAGE_REVISION_MISMATCH"),
    ("missing_manifest", "PACKAGE_UNREADABLE"),
    ("no_executor", "PACKAGE_DIGEST_MISMATCH"),
    ("modified_executor", "PACKAGE_DIGEST_MISMATCH"),
    ("invalid_archive", "PACKAGE_UNREADABLE"),
    ("previous_attempt", "ALREADY_STARTED"),
    ("unavailable_root", "ROOT_UNAVAILABLE"),
    ("matching", "RUNTIME_DEPS_ERROR"),
])
def test_launcher_checks_pinned_package_before_running_python(tmp_path, case, marker):
    src = LAUNCHER.read_text()
    root, archive, runtime = (tmp_path / x for x in ("run", "archive.tar.gz", "python"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, program in {"id": 'echo 10001', "sleep": '[ "$1" = 180 ]'}.items():
        exe = bin_dir / name
        exe.write_text(f"#!/bin/sh\n{program}\n")
        exe.chmod(0o700)
    reached = tmp_path / "python-reached"
    runtime.write_text(f'#!/bin/sh\n[ "$1" = -c ] || exit 91\nprintf "%s\\n" deps > "{reached}"\nexit 92\n')
    runtime.chmod(0o700)

    manifest = "".join(
        f"{key.lower()}={re.search(rf'^{key}=([0-9a-f]+)$', src, re.M)[1]}\n"
        for key in ("BASE", "CANDIDATE", "PROBE")
    ).encode()
    make_archive(archive, manifest)
    expected_hash = hashlib.sha256(archive.read_bytes()).hexdigest()

    if case.startswith("wrong_"):
        key = case.removeprefix("wrong_").encode()
        make_archive(archive, re.sub(key + rb"=[0-9a-f]+", key + b"=" + b"0" * 40, manifest))
    elif case == "missing_manifest":
        make_archive(archive, None)
    elif case == "no_executor":
        make_archive(archive, manifest, executor=False)
    elif case == "modified_executor":
        make_archive(archive, manifest, content=b"different executable bytes")
    elif case == "invalid_archive":
        archive.write_bytes(b"not a gzip archive")
    elif case == "previous_attempt":
        root.mkdir()
        (root / "prior.txt").write_text("preserve me")
        archive.unlink()
    elif case == "unavailable_root":
        root.write_text("not an empty directory")

    for name, value in {"ROOT": root, "ARCHIVE": archive, "PY": runtime, "PACKAGE_SHA": expected_hash}.items():
        src, count = re.subn(rf"^{name}=.*$", f'{name}="{value}"', src, flags=re.M)
        assert count == 1
    result = subprocess.run(["/bin/sh", "-s"], input=src, capture_output=True,
                            text=True, check=True, timeout=3,
                            env={"PATH": f"{bin_dir}:/usr/bin:/bin", "INFERWAY_API_KEY": "fixture-only"})

    assert result.stdout == f"C5_CONTROL_{marker}\n"
    assert not result.stderr
    if case == "matching":
        assert reached.read_text() == "deps\n"
        assert (root / "probes/c5_dm_live.py").is_file()
    else:
        assert not reached.exists()
        if case == "previous_attempt":
            assert (root / "prior.txt").read_text() == "preserve me"
            assert len(list(root.iterdir())) == 1
        elif case == "unavailable_root":
            assert root.read_text() == "not an empty directory"
        else:
            assert not list(root.iterdir())


@pytest.mark.parametrize("optimize", ["0", "1", "2"])
@pytest.mark.parametrize("case", [
    "missing_arm", "malformed_arm", "unusable_reply", "no_reply", "extra_reply",
    "no_receipt", "extra_receipt", "case_mapping", "receipt_mapping",
    "non_object_case", "non_object_receipt", "occupied_destination",
    "mid_write", "sync_error", "link_denied", "valid",
    "cost_false", "cost_true", "cost_null", "cost_text_zero", "cost_float_zero",
    "cost_numeric_zero", "cost_positive", "cost_positive_integer", "cost_underflow",
    "cost_negative_zero", "duplicate_cost_field", "duplicate_request_field", "duplicate_receipts_field",
])
def test_launcher_finishes_only_if_both_arm_receipts_are_written(tmp_path, case, optimize):
    import sys

    src = LAUNCHER.read_text()
    root, archive, runtime, bin_dir = (tmp_path / x for x in ("run", "archive.tar.gz", "python", "bin"))
    bin_dir.mkdir()
    for name, program in {"id": "echo 10001", "sleep": ":"}.items():
        exe = bin_dir / name
        exe.write_text(f"#!/bin/sh\n{program}\n")
        exe.chmod(0o700)
    manifest = "".join(
        f"{key.lower()}={re.search(rf'^{key}=([0-9a-f]+)$', src, re.M)[1]}\n"
        for key in ("BASE", "CANDIDATE", "PROBE")
    ).encode()
    # Minimal archive: both arms use the fixture interpreter.
    with tarfile.open(archive, "w:gz") as tar:
        for name in ("base", "candidate"):
            directory = tarfile.TarInfo(name)
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            tar.addfile(directory)
        item = tarfile.TarInfo("revisions.txt")
        item.size = len(manifest)
        tar.addfile(item, io.BytesIO(manifest))
    fixture = r'''
import errno, json, os, sys
from pathlib import Path
case = CASE
if sys.argv[1] == "-c":
    sys.exit(0)
if sys.argv[1] == "-":
    def fail_write(_records, stream):
        stream.write("[")
        stream.flush()
        raise OSError(errno.ENOSPC, "fictional disk full")
    def fail_sync(_descriptor):
        raise OSError(errno.EIO, "fictional flush error")
    def fail_link(_source, _destination):
        raise OSError(errno.EOPNOTSUPP, "fictional unsupported hard link")
    if case == "mid_write":
        json.dump = fail_write
    elif case == "sync_error":
        os.fsync = fail_sync
    elif case == "link_denied":
        os.link = fail_link
    else:
        os.execv(sys.executable, [sys.executable, "-", sys.argv[2]])
    sys.argv = sys.argv[1:]
    exec(compile(sys.stdin.read(), "<launcher-aggregate>", "exec"))
    sys.exit(0)

# No Core, credentials, or HTTP runner is invoked: both arms are fixtures.
output = Path(sys.argv[3])
arm = output.name.removesuffix("-result.json")
rows = [{"request_id": f"fixture-{arm}", **({"cost_signal": 0} if arm == "base" else {})}]
answer = [{"text": "Synthetic control reply."}]
if arm == "candidate":
    signals = {"cost_false": False, "cost_true": True, "cost_null": None,
               "cost_text_zero": "0", "cost_float_zero": 0.0,
               "cost_numeric_zero": 0, "cost_positive": 0.01}
    if case in signals:
        rows[0]["cost_signal"] = signals[case]
    if case == "cost_positive_integer":
        rows[0]["cost_signal"] = 1
    if case in {"cost_underflow", "cost_negative_zero"}:
        value = "1e-400" if case == "cost_underflow" else "-0"
        body = json.dumps({"cases": answer, "private_receipts": rows})
        output.write_text(body.replace('"request_id":', f'"cost_signal": {value}, "request_id":'))
        sys.exit(0)
    if case == "missing_arm":
        sys.exit(0)
    if case == "malformed_arm":
        output.write_text("{")
        sys.exit(0)
    if case == "unusable_reply":
        answer[0]["text"] = "Tenta de novo?"
    if case == "extra_receipt":
        rows.append({"request_id": "extra"})
    if case == "no_receipt":
        rows.clear()
    if case == "no_reply":
        answer.clear()
    if case == "extra_reply":
        answer.append({"text": "Unwanted second reply."})
    if case == "case_mapping":
        answer = {"text": "Wrong container"}
    if case == "receipt_mapping":
        rows = {"request_id": "Wrong container"}
    if case == "non_object_case":
        answer = ["Wrong item"]
    if case == "non_object_receipt":
        rows = ["Wrong item"]
    if case == "occupied_destination":
        (output.parent / "control-receipts.json").write_text("retain the original")
    if case.startswith("duplicate_"):
        receipt = '{"request_id": "candidate"}'
        if case == "duplicate_cost_field":
            receipt = '{"request_id": "candidate", "cost_signal": 0.01, "cost_signal": 0}'
        elif case == "duplicate_request_field":
            receipt = '{"request_id": "earlier-id", "request_id": "candidate", "cost_signal": 0}'
        prior = '"private_receipts": [], ' if case == "duplicate_receipts_field" else ""
        output.write_text('{"cases": ' + json.dumps(answer) + ', ' + prior +
                          '"private_receipts": [' + receipt + ']}')
        sys.exit(0)
output.write_text(json.dumps({"cases": answer, "private_receipts": rows}))
'''
    runtime.write_text(f"#!{sys.executable}\n" + fixture.replace("CASE", repr(case), 1))
    runtime.chmod(0o700)

    for name, value in {"ROOT": root, "ARCHIVE": archive, "PY": runtime,
                        "PACKAGE_SHA": hashlib.sha256(archive.read_bytes()).hexdigest()}.items():
        src, count = re.subn(rf"^{name}=.*$", f'{name}="{value}"', src, flags=re.M)
        assert count == 1
    result = subprocess.run(["/bin/sh", "-s"], input=src, capture_output=True,
                            text=True, check=True, timeout=3,
                            env={"PATH": f"{bin_dir}:/usr/bin:/bin", "INFERWAY_API_KEY": "fixture-only",
                                 "PYTHONOPTIMIZE": optimize})

    combined = root / "control-receipts.json"
    assert not list(root.glob(".c5-control-receipts-*"))
    if case in {"valid", "cost_numeric_zero"}:
        import json
        expected_count = 2 if case == "cost_numeric_zero" else 1
        assert result.stdout.splitlines() == [
            f"C5_CONTROL_RECEIPTS_READY explicit_zero={expected_count}", "C5_CONTROL_DONE",
        ]
        assert combined.stat().st_mode & 0o777 == 0o600
        records = json.loads(combined.read_text())
        assert records[0] == {"request_id": "fixture-base", "cost_signal": 0}
        assert records[1]["request_id"] == "fixture-candidate"
        if case == "valid":
            assert "cost_signal" not in records[1]
        else:
            assert type(records[1]["cost_signal"]) is int and records[1]["cost_signal"] == 0
    else:
        assert result.stdout.splitlines() == ["C5_CONTROL_RECEIPTS_FAILED"]
        error_log = (root / "receipts-error.log").read_text()
        assert not result.stderr and error_log
        injected_error = {"mid_write": "fictional disk full", "sync_error": "fictional flush error",
                          "link_denied": "fictional unsupported hard link"}
        if case in injected_error:
            assert injected_error[case] in error_log
        if case.startswith("cost_"):
            assert "INVALID_COST_SIGNAL" in error_log
            assert (root / "candidate-result.json").is_file()
        if case.startswith("duplicate_"):
            assert "DUPLICATE_JSON_FIELD" in error_log
            assert "earlier-id" not in error_log
            assert (root / "candidate-result.json").is_file()
        if case == "occupied_destination":
            assert combined.read_text() == "retain the original"
        else:
            assert not combined.exists()
        assert (root / "base-result.json").is_file()
