"""Prepare blinded pairs and separate runtime metrics from two synthetic runs.

Each input has a `run` object (same nonempty model, transport and concurrency),
and `cases`: {id, input, text, latency_ms, input_tokens, output_tokens} rows.
Each measurement stops at the same delivery boundary. Null token counts mean
unavailable, not zero. The key/metrics file is not shared with reviewers.
"""
import argparse
import json
import math
from pathlib import Path
from random import SystemRandom
from statistics import median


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


def comparison(base, candidate, *, random=None):
    fields = ("model", "transport", "concurrency", "delivery_boundary")
    a, b = ({k: report["run"].get(k) for k in fields} for report in (base, candidate))
    if a != b or not all(a.values()):
        raise ValueError("runs must use the same model, transport, load and measurement boundary")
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
    return pairs, {"run": a, "base": _metrics(left), "candidate": _metrics(right), "labels": reveal}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("base", "candidate", "pairs", "private_report"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    if len({path.resolve() for path in vars(args).values()}) != 4:
        parser.error("use four distinct input/output paths")
    pairs, metrics = comparison(json.loads(args.base.read_text()), json.loads(args.candidate.read_text()))
    for path, data in ((args.pairs, pairs), (args.private_report, metrics)):
        with path.open("x", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")


if __name__ == "__main__":
    main()
