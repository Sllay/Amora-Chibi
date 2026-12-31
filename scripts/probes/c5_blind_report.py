"""Prepare blinded pairs and separate runtime metrics from two synthetic runs.

Each input has a `run` object (same nonempty model, transport and concurrency),
and `cases`: {id, input, text, latency_ms, input_tokens, output_tokens} rows.
Each measurement stops at the same delivery boundary. Null token counts mean
unavailable, not zero. The key/metrics file is not shared with reviewers.
"""
import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from random import SystemRandom
import re
from statistics import median
from tempfile import NamedTemporaryFile


class InvalidComparisonJSON(ValueError):
    pass


def read_comparison_json(raw, source):
    def unique_fields(pairs):
        fields = {}
        for name, value in pairs:
            if name in fields:
                raise ValueError("duplicate field")
            fields[name] = value
        return fields

    def reject_constant(_):
        raise ValueError("invalid JSON constant")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields,
                          parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise InvalidComparisonJSON(f"invalid or ambiguous JSON in {source}") from None


def _index(report):
    rows = report["cases"]
    indexed = {row["id"]: row for row in rows}
    if not rows or len(rows) != len(indexed):
        raise ValueError("empty run or duplicate case IDs")
    for row in rows:
        if not all(isinstance(row[k], str) and row[k].strip() for k in ("id", "input", "text")):
            raise ValueError("missing input or completed response")
        latency = row["latency_ms"]
        if type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0:
            raise ValueError("invalid latency")
        for field in ("input_tokens", "output_tokens"):
            value = row.get(field)
            if value is not None and (type(value) is not int or value < 0):
                raise ValueError("invalid token count")
    return indexed


def _metrics(index):
    rows = list(index.values())
    durations = sorted(row["latency_ms"] for row in rows)
    result = {
        "n": len(rows),
        "p50_ms": median(durations),
        "p95_ms": durations[math.ceil(.95 * len(durations)) - 1],
    }
    for field in ("input_tokens", "output_tokens"):
        values = [row.get(field) for row in rows]
        result[field] = sum(values) if None not in values else None
    return result


def framed_hash(domain):
    digest = sha256(domain)

    def add(text):
        if not isinstance(text, str):
            raise ValueError("invalid C5 review text")
        value = text.encode("utf-8")
        digest.update(f"{len(value)}:".encode("ascii"))
        digest.update(value)

    return add, digest.hexdigest


def review_pair_set_id(pairs, corpus):
    add, finish = framed_hash(b"amora-c5-review-workbook-v2\0")
    cases = {case["id"]: case for case in corpus["cases"]}
    if len(cases) != len(corpus["cases"]) or cases.keys() != {pair["id"] for pair in pairs}:
        raise ValueError("corpus must match the exact IDs of the review pairs")

    for pair in sorted(pairs, key=lambda row: row["id"]):
        case = cases[pair["id"]]
        if pair["input"] != case["user_message"]:
            raise ValueError("corpus context does not match the review input")
        for field in ("id", "input", "A", "B"):
            add(pair[field])
        add(case["category"])
        setup = case.get("setup") or {}
        history = setup.get("history") or []
        add(str(len(history)))
        for entry in history:
            add(entry["role"])
            add(entry["text"])
        for texts in (setup.get("memories") or [], case.get("must_not") or []):
            add(str(len(texts)))
            for text in texts:
                add(text)
    return finish()


def review_key_id(pair_set_id, corpus_sha256, labels, identical_pairs=()):
    add, finish = framed_hash(b"amora-c5-review-key-v1\0")
    add(pair_set_id)
    add(corpus_sha256)
    for case_id in sorted(labels):
        add(case_id)
        add(labels[case_id]["A"])
        add(labels[case_id]["B"])
    if identical_pairs:
        add("identical-pairs")
        add(str(len(identical_pairs)))
        for case_id in sorted(identical_pairs):
            add(case_id)
    return finish()


def batch_receipt_set_id(arm, rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("live run has no private receipts")
    if any(not isinstance(row, dict) or not isinstance(row.get("request_id"), str)
           or not row["request_id"].strip() for row in rows):
        raise ValueError("live run has receipt without a request ID")
    if len({row["request_id"] for row in rows}) != len(rows):
        raise ValueError("live run has duplicate receipt IDs")
    add, finish = framed_hash(b"amora-c5-batch-receipts-v1\0")
    add(arm)
    for row in sorted(rows, key=lambda receipt: receipt["request_id"]):
        if type(row.get("status")) is not int:
            raise ValueError("live run has receipt without an HTTP status")
        for value in (row["request_id"], row.get("case_id") or row.get("id"), row.get("attempt"),
                      row.get("revision"), row.get("model"), str(row["status"])):
            add(value)
    return finish()


def comparison(base, candidate, *, random=None, corpus_bytes=None):
    provenance = [source for report in (base, candidate) for source in (report, report["run"])]
    if any("fictional" in source and type(source["fictional"]) is not bool for source in provenance):
        raise ValueError("fictional must be a JSON boolean")
    fields = ("model", "transport", "concurrency", "delivery_boundary")
    a, b = ({k: report["run"].get(k) for k in fields} for report in (base, candidate))
    if a != b or not all(a.values()):
        raise ValueError("runs must use the same model, transport, load and measurement boundary")
    revisions = None
    if a["transport"] == "inferway_live":
        revisions = tuple(report["run"].get("revision") for report in (base, candidate))
        if (not all(isinstance(rev, str) and re.fullmatch(r"[a-f0-9]{7,40}", rev) for rev in revisions)
                or revisions[0] == revisions[1]):
            raise ValueError("live runs require two distinct Git revisions")
    left, right = _index(base), _index(candidate)
    if left.keys() != right.keys() or any(left[k]["input"] != right[k]["input"] for k in left):
        raise ValueError("case IDs or inputs differ between runs")
    rng = random if random is not None else SystemRandom()
    keys = list(left)
    rng.shuffle(keys)
    pairs, reveal = [], {}
    for key in keys:
        texts = [("base", left[key]["text"]), ("candidate", right[key]["text"])]
        rng.shuffle(texts)
        pairs.append({"id": key, "input": left[key]["input"], "A": texts[0][1], "B": texts[1][1]})
        reveal[key] = {"A": texts[0][0], "B": texts[1][0]}
    private = {"run": a, "base": _metrics(left), "candidate": _metrics(right), "labels": reveal}
    if revisions is None or any(source.get("fictional") is True for source in provenance):
        private["fictional"] = True
    if revisions is not None:
        if corpus_bytes is None:
            raise ValueError("live comparison requires the review corpus")
        fingerprint = sha256(corpus_bytes).hexdigest()
        if any(run["run"].get("corpus_sha256") != fingerprint for run in (base, candidate)):
            raise ValueError("both live runs must use the same verified corpus")
        private["base"]["revision"], private["candidate"]["revision"] = revisions
        private["run"]["corpus_sha256"] = fingerprint
        for arm, report in (("base", base), ("candidate", candidate)):
            private[arm]["receipt_set_id"] = batch_receipt_set_id(arm, report.get("private_receipts"))
    if corpus_bytes is not None:
        private["pair_set_id"] = review_pair_set_id(pairs, read_comparison_json(corpus_bytes, "review corpus"))
        identical = sorted(pair["id"] for pair in pairs if pair["A"] == pair["B"])
        private["identical_pairs"] = identical
        private["review_key_id"] = review_key_id(
            private["pair_set_id"], sha256(corpus_bytes).hexdigest(), reveal, identical
        )
    return pairs, private


def write_new_json(path, data):
    # Publish only a complete file, without replacing an existing destination.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".c5-review-", suffix=".tmp") as output:
        json.dump(data, output, ensure_ascii=False, indent=2)
        output.write("\n")
        output.flush()
        os.fsync(output.fileno())
        os.link(output.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("base", "candidate", "pairs", "private_report"):
        parser.add_argument(argument, type=Path)
    parser.add_argument("--corpus", type=Path, default=Path(__file__).parents[2]
                        / "tests/fixtures/c5_blind/corpus.json")
    args = parser.parse_args()
    if len({path.resolve() for path in vars(args).values()}) != 5:
        parser.error("use distinct corpus, input and output paths")
    for path in (args.private_report, args.pairs):
        if os.path.lexists(path):
            raise FileExistsError(path)
    try:
        pairs, metrics = comparison(
            read_comparison_json(args.base.read_bytes(), "base report"),
            read_comparison_json(args.candidate.read_bytes(), "candidate report"),
            corpus_bytes=args.corpus.read_bytes(),
        )
    except InvalidComparisonJSON as error:
        parser.error(str(error))
    # Reviewers must never get new pairs without the matching private key.
    # If publishing pairs fails, retain the complete private report and retry
    # with fresh destinations; never overwrite or delete another run's files.
    write_new_json(args.private_report, metrics)
    public = {"fictional": True, "pairs": pairs} if metrics.get("fictional") is True else pairs
    write_new_json(args.pairs, public)


if __name__ == "__main__":
    main()
