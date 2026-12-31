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
MAX_CAPTURE_BYTES = 64 * 1024
ALIAS = re.compile(r"(?:REQ|KEY)-[0-9]{1,4}")
CAPTURE_FIELDS = {
    "source", "captured_at", "window_start", "window_stop", "cost_unit",
    "complete", "expected_rows", "reported_total", "decimal_separator",
}
ROW_FIELDS = {"request_ref", "binding_ref", "model", "started_at", "final", "cost", "unit", "cost_exact"}


def parse_time(value):
    if not isinstance(value, str):
        raise ValueError
    if re.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)", value):
        offset = value[-6:] if not value.endswith("Z") else None
        if offset and (offset == "-00:00" or int(offset[1:3]) >= 24 or int(offset[4:]) >= 60):
            raise ValueError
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


def amount(value, separator):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9]{{1,12}}(?:{re.escape(separator)}[0-9]{{1,12}})?", value):
        raise ValueError
    # Strip insignificant fractional zeros as text: Decimal.normalize()
    # rounds to the caller's context before removing zeros.
    whole, _, fraction = value.partition(separator)
    fraction = fraction.rstrip("0")
    return Decimal(f"{whole}.{fraction}" if fraction else whole)


def normalize(row, separator):
    if not isinstance(row, dict) or set(row) != ROW_FIELDS or type(row["final"]) is not bool:
        raise ValueError
    cost_exact = row["cost_exact"]
    if cost_exact is not None and type(cost_exact) is not bool:
        raise ValueError
    req = alias(row["request_ref"], "REQ")
    binding = alias(row["binding_ref"], "KEY")
    model, unit, cost = row["model"], row["unit"], row["cost"]
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._/-]{1,100}", model):
        raise ValueError
    if unit is not None and (not isinstance(unit, str) or not re.fullmatch(r"[A-Z]{3}", unit)):
        raise ValueError
    started_at = row["started_at"]
    stamp = parse_time(started_at)
    fraction = re.search(r"[.,]([0-9]{1,6})", started_at)
    digits = len(fraction[1]) if fraction else 0
    # Do not assume the missing fractional digits were zero within the window.
    latest = stamp + timedelta(microseconds=10 ** (6 - digits) - 1)
    return req, binding, model, stamp, row["final"], amount(cost, separator), unit, latest, cost_exact


def reconcile(data):
    result = {"released": False, "decision": "inconclusivo"}
    if START >= STOP:
        return {**result, "reason": "janela_invalida"}
    if not isinstance(data, dict) or set(data) != {"capture", "test_binding_ref", "attributed_request_ref", "rows"}:
        return {**result, "reason": "entrada_invalida"}
    capture = data["capture"]
    if not isinstance(capture, dict) or set(capture) != CAPTURE_FIELDS:
        return {**result, "reason": "metadados_invalidos"}
    if any(capture[field] is None for field in ("source", "captured_at", "cost_unit", "decimal_separator")):
        return {**result, "reason": "metadados_nao_confirmados"}
    unit_declared = capture["cost_unit"]
    separator = capture["decimal_separator"]
    try:
        if (capture["source"] != "requests_manual"
                or separator not in (".", ",")
                or not isinstance(unit_declared, str)
                or not re.fullmatch(r"[A-Z]{3}", unit_declared)
                or parse_time(capture["captured_at"]) < STOP
                or parse_time(capture["window_start"]) != START
                or parse_time(capture["window_stop"]) != STOP):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return {**result, "reason": "metadados_invalidos"}
    try:
        key = alias(data["test_binding_ref"], "KEY")
        attested = data["attributed_request_ref"]
        if attested is not None:
            alias(attested, "REQ")
        if not isinstance(data["rows"], list):
            raise ValueError
        reported_total = amount(capture["reported_total"], separator)
        expected = capture["expected_rows"]
        if type(capture["complete"]) is not bool or (
            expected is not None and (type(expected) is not int or expected < 0)
        ):
            raise ValueError
        rows = [normalize(row, separator) for row in data["rows"]]
    except (ValueError, TypeError, OverflowError):
        return {**result, "reason": "entrada_invalida"}

    if not capture["complete"] or expected is None or expected != len(rows):
        return {**result, "reason": "captura_incompleta"}

    unique = set(rows)
    eligible = [row for row in unique if row[1:3] == (key, MODEL) and START <= row[3] <= STOP]
    counts = {"candidates": len(eligible), "exact_duplicates": len(rows) - len(unique)}
    if len({row[0] for row in unique}) != len(unique):
        return {**result, **counts, "reason": "duplicata_conflitante"}
    if counts["exact_duplicates"]:
        return {**result, **counts, "reason": "captura_duplicada"}
    if any(not START <= row[3] <= STOP for row in unique):
        return {**result, **counts, "reason": "fora_da_janela"}
    if any(row[7] > STOP for row in unique):
        return {**result, **counts, "reason": "precisao_insuficiente_na_borda"}
    if any(row[1:3] != (key, MODEL) for row in unique):
        return {**result, **counts, "reason": "escopo_divergente"}
    if len(eligible) != 1:
        return {**result, **counts, "reason": "sem_linha" if not eligible else "linhas_ambiguas"}
    req, _, _, _, final, cost, unit, _, cost_exact = eligible[0]
    if req != attested:
        return {**result, **counts, "reason": "atribuicao_nao_confirmada"}
    if not final or cost is None or unit is None:
        return {**result, **counts, "reason": "custo_final_nao_confirmado"}
    if cost_exact is not True:
        return {**result, **counts, "reason": "precisao_do_custo_nao_confirmada"}
    if unit != unit_declared:
        return {**result, **counts, "reason": "unidade_divergente"}
    # A confirmed historical attempt has at most one eligible request, so
    # this individual cost is also the qualified total for this capture.
    if reported_total is not None and reported_total != cost:
        return {**result, **counts, "reason": "total_divergente"}
    return {**result, **counts, "decision": "cobranca" if cost > 0 else "zero",
            "reason": "custo_final_explicito", "total": format(cost, "f"), "unit": unit}


def reject_duplicate_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError
        fields[key] = value
    return fields


def reject_non_json_constant(_value):
    raise ValueError


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("file", help="arquivo JSON local sanitizado, não um export do provedor")
    args = p.parse_args()
    try:
        with open(args.file, "rb") as stream:
            capture = stream.read(MAX_CAPTURE_BYTES + 1)
        if len(capture) > MAX_CAPTURE_BYTES:
            raise ValueError
        result = reconcile(json.loads(capture.decode("utf-8"),
                                      object_pairs_hook=reject_duplicate_fields,
                                      parse_constant=reject_non_json_constant))
    except (OSError, ValueError, RecursionError):
        result = {"released": False, "decision": "inconclusivo", "reason": "entrada_invalida"}
    json.dump(result, sys.stdout, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main()
