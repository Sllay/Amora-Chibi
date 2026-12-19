"""Read hand-transcribed, sanitized C5 evidence; never admit a control or batch."""
import argparse
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import sys


BRT = timezone(timedelta(hours=-3))
UTC = timezone.utc
START = datetime.fromisoformat("2026-12-19T20:01:00.159+00:00")
STOP = datetime.fromisoformat("2026-12-19T20:01:23.106+00:00")
MODEL = "inferway/qwen3.8-27b-uncensored"
ALIAS = re.compile(r"(?:REQ|KEY)-[0-9]{1,4}")
ROW_FIELDS = {"request_ref", "binding_ref", "model", "started_at", "final", "cost", "unit"}


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError
    if re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    m = re.fullmatch(r"(\d\d)/(\d\d)/(\d{4}) (\d\d:\d\d:\d\d)(?:[.,](\d{1,6}))? (BRT|UTC)", value)
    if m:
        day, month, year, time, fraction, zone = m.groups()
        return datetime.fromisoformat(
            f"{year}-{month}-{day}T{time}." + (fraction or "0")
        ).replace(tzinfo=BRT if zone == "BRT" else UTC).astimezone(UTC)
    raise ValueError


def alias(value, prefix):
    if not isinstance(value, str) or not ALIAS.fullmatch(value) or not value.startswith(prefix + "-"):
        raise ValueError
    return value


def normalize(row):
    if not isinstance(row, dict) or set(row) != ROW_FIELDS or type(row["final"]) is not bool:
        raise ValueError
    req = alias(row["request_ref"], "REQ")
    binding = alias(row["binding_ref"], "KEY")
    model, unit, cost = row["model"], row["unit"], row["cost"]
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", model):
        raise ValueError
    if unit is not None and (not isinstance(unit, str) or not re.fullmatch(r"[A-Z]{3}", unit)):
        raise ValueError
    if cost is not None:
        if not isinstance(cost, str) or not re.fullmatch(r"\d{1,12}(?:[.,]\d{1,12})?", cost):
            raise ValueError
        cost = Decimal(cost.replace(",", ".")).normalize()
    return req, binding, model, parse_time(row["started_at"]), row["final"], cost, unit


def reconcile(data):
    result = {"released": False, "decision": "inconclusivo"}
    if START >= STOP:
        return {**result, "reason": "janela_invalida"}
    if not isinstance(data, dict) or set(data) != {"test_binding_ref", "attributed_request_ref", "rows"}:
        return {**result, "reason": "entrada_invalida"}
    try:
        key = alias(data["test_binding_ref"], "KEY")
        attested = data["attributed_request_ref"]
        if attested is not None:
            alias(attested, "REQ")
        if not isinstance(data["rows"], list):
            raise ValueError
        rows = [normalize(row) for row in data["rows"]]
    except (ValueError, TypeError, OverflowError):
        return {**result, "reason": "entrada_invalida"}

    unique = set(rows)
    eligible = [row for row in unique if row[1:3] == (key, MODEL) and START <= row[3] <= STOP]
    counts = {"candidates": len(eligible), "exact_duplicates": len(rows) - len(unique)}
    for req in {row[0] for row in eligible}:
        if sum(row[0] == req for row in unique) != 1:
            return {**result, **counts, "reason": "duplicata_conflitante"}
    if len(eligible) != 1:
        return {**result, **counts, "reason": "sem_linha" if not eligible else "linhas_ambiguas"}
    req, _, _, _, final, cost, unit = eligible[0]
    if req != attested:
        return {**result, **counts, "reason": "atribuicao_nao_confirmada"}
    if not final or cost is None or unit is None:
        return {**result, **counts, "reason": "custo_final_nao_confirmado"}
    return {**result, **counts, "decision": "cobranca" if cost > 0 else "zero",
            "reason": "custo_final_explicito", "total": format(cost, "f"), "unit": unit}


def reject_duplicate_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError
        fields[key] = value
    return fields


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", help="arquivo JSON local sanitizado, não um export do provedor")
    args = p.parse_args()
    try:
        with open(args.file, encoding="utf-8") as stream:
            result = reconcile(json.load(stream, object_pairs_hook=reject_duplicate_fields))
    except (OSError, ValueError):
        result = {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
