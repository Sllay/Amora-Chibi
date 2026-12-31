"""Private append-only C5 accepted-response checkpoint.

The caller supplies only local-ACKed provider results and their receipts.
No rejected draft, provider body, credentials or A/B labels are stored here.
Files belong in a dedicated private run directory, not the repository.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
import tempfile


class AcceptedCheckpoint:
    def __init__(self, path: Path, *, revision: str, corpus_sha256: str,
                 phase: str, expected_ids: list[str]):
        self.path = Path(path)
        directory = self.path.parent
        mode = directory.stat(follow_symlinks=False)
        if (not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.getuid()
                or stat.S_IMODE(mode.st_mode) != 0o700 or self.path.exists()
                or self.path.is_symlink()):
            raise ValueError("accepted checkpoint requires a new private file")
        if (not re.fullmatch(r"[0-9a-f]{40}", revision)
                or not re.fullmatch(r"[0-9a-f]{64}", corpus_sha256)
                or phase not in {"control", "batch"} or not expected_ids
                or len(set(expected_ids)) != len(expected_ids)):
            raise ValueError("accepted checkpoint identity invalid")
        self.expected_ids = tuple(expected_ids)
        self.document = {"revision": revision, "corpus_sha256": corpus_sha256,
                         "phase": phase, "released": False, "accepted": []}
        self._write(self.document)

    def _write(self, document):
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                    dir=self.path.parent, prefix=".accepted-", delete=False) as f:
                name = f.name
                os.fchmod(f.fileno(), 0o600)
                json.dump(document, f, ensure_ascii=False, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.path)
            fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if name is not None and os.path.exists(name):
                os.unlink(name)

    def append(self, row: dict, receipts: list[dict]):
        if self.path.is_symlink() or stat.S_IMODE(self.path.stat().st_mode) != 0o600:
            raise ValueError("accepted checkpoint permissions changed")
        with self.path.open(encoding="utf-8") as f:
            if json.load(f) != self.document:
                raise ValueError("accepted checkpoint changed")
        cid = row.get("id")
        previous = self.document["accepted"]
        if (cid not in self.expected_ids or any(x["response"]["id"] == cid for x in previous)
                or (previous and self.expected_ids.index(cid) <=
                    self.expected_ids.index(previous[-1]["response"]["id"]))
                or not isinstance(row.get("input"), str) or not row["input"].strip()
                or not isinstance(row.get("text"), str) or not row["text"].strip()
                or type(row.get("provider_calls")) is not int or row["provider_calls"] not in (1, 2)
                or len(receipts) != row["provider_calls"]):
            raise ValueError("accepted checkpoint case invalid")
        ids = [r.get("request_id") for r in receipts]
        used = {r["request_id"] for x in previous for r in x["receipts"]}
        if (any(not isinstance(i, str) or not i for i in ids)
                or len(set(ids)) != len(ids) or set(ids) & used
                or [r.get("attempt") for r in receipts] != ["initial", "rewrite"][:len(receipts)]
                or any(r.get("case_id") != cid or r.get("revision") != self.document["revision"]
                       or r.get("model") != "qwen/qwen4-35b-a3b-uncensored"
                       or type(r.get("status")) is not int or r["status"] != 200
                       or ("cost_signal" in r and (type(r["cost_signal"]) is not int or r["cost_signal"] != 0))
                       for r in receipts)):
            raise ValueError("accepted checkpoint receipts invalid")
        keys = ("id", "input", "text", "latency_ms", "input_tokens", "output_tokens", "provider_calls")
        receipt_keys = ("request_id", "model", "status", "case_id", "attempt", "revision", "cost_signal")
        item = {"response": {k: row[k] for k in keys if k in row},
                "receipts": [{k: r[k] for k in receipt_keys if k in r} for r in receipts]}
        next_document = {**self.document, "accepted": [*previous, item]}
        self._write(next_document)
        self.document = next_document
