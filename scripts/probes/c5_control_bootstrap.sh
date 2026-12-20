#!/bin/sh
# Disposable C5 test launcher. Local verification does not authorize starting it remotely.
set +x
umask 077
ARCHIVE=/data/c5-control-runtime-v2.tar.gz
BASE=540c8b86e8daf01faae0259b373736c3611da2b3
CANDIDATE=313ea9d1b9e0f58685a0037190285f4dd18752d6
PROBE=e4feaf96b5d0658960217d9eef57308b10d1b447
PACKAGE_SHA=2ad3a78926a12cfcdabe73c7700a79724b7dcfbb13abc2e1d852bd167d91872b
ROOT=/data/c5-control-run-20261219-v2
finish() { printf 'C5_CONTROL_%s\n' "$1"; sleep 180; exit 0; }
if ! mkdir "$ROOT" 2>/dev/null; then
  [ ! -d "$ROOT" ] || finish ALREADY_STARTED
  finish ROOT_UNAVAILABLE
fi
PY=/opt/venv/bin/python
# Read only the manifest until its revisions and the whole archive match.
expected_manifest=$(printf 'base=%s\ncandidate=%s\nprobe=%s\n' "$BASE" "$CANDIDATE" "$PROBE")
manifest=$(tar -xOzf "$ARCHIVE" revisions.txt 2>/dev/null) || finish PACKAGE_UNREADABLE
[ "$manifest" = "$expected_manifest" ] || finish PACKAGE_REVISION_MISMATCH
checksum=$(sha256sum "$ARCHIVE" 2>/dev/null) || finish PACKAGE_UNREADABLE
[ "${checksum%% *}" = "$PACKAGE_SHA" ] || finish PACKAGE_DIGEST_MISMATCH

[ -x "$PY" ] || finish NO_RUNTIME
[ "$(id -u)" = 10001 ] || finish WRONG_RUNTIME_USER
[ -n "${INFERWAY_API_KEY:-}" ] || finish NO_TEST_BINDING
tar -xzf "$ARCHIVE" -C "$ROOT" || finish PACKAGE_ERROR
"$PY" -c 'import sys, httpx, pydantic, fastapi, uvicorn, sqlite3, certifi, PIL; assert sys.version_info[:2] == (3, 12)' || finish RUNTIME_DEPS_ERROR
export AMORA_TEST_INFERWAY_API_KEY="$INFERWAY_API_KEY"
unset INFERWAY_API_KEY
run_arm() {
  (cd "$ROOT/$1" && PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ROOT/$1/core" "$PY" "$ROOT/probes/c5_dm_live.py" "$ROOT/fixtures/corpus.json" "$ROOT/$1-result.json" --case casual-01 --attested-test-binding --revision "$2") >"$ROOT/$1-output.log" 2>&1
}
summarize_error() {
  "$PY" - "$ROOT/$1-output.log" <<'PY'
import re, sys
s = open(sys.argv[1]).read()
m = re.search(r'Inferway HTTP ([0-9]{3})(; Retry-After [0-9]+s)?; no retry',s)
if m: print('C5_HTTP_'+m[1]+(m[2] or ''))
elif 'cost metadata' in s: print('C5_COST_METADATA_NONZERO_OR_INVALID')
elif 'model mismatch' in s or 'model changed' in s: print('C5_MODEL_OR_PAYLOAD_MISMATCH')
elif 'usage metadata missing' in s: print('C5_USAGE_METADATA_MISSING')
elif 'transport failed' in s: print('C5_TRANSPORT_FAILED')
else: print('C5_CONTROL_EXECUTION_FAILED')
PY
}
run_arm base "$BASE" || { summarize_error base; finish BASE_FAILED; }
run_arm candidate "$CANDIDATE" || { summarize_error candidate; finish CANDIDATE_FAILED; }
if "$PY" - "$ROOT" 2>"$ROOT/receipts-error.log" <<'PY'
import json, os, sys, tempfile
from pathlib import Path
def parse_native_int(token):
    if token == '-0':
        raise SystemExit('C5_INVALID_COST_SIGNAL_NONCANONICAL_ZERO')
    return int(token)

def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise SystemExit('C5_RECEIPTS_DUPLICATE_JSON_FIELD')
        fields[key] = value
    return fields

p = Path(sys.argv[1])
records = []
for arm in ('base', 'candidate'):
    data = json.loads((p / f'{arm}-result.json').read_text(encoding='utf-8'),
                      parse_int=parse_native_int, object_pairs_hook=unique_fields)
    cases = data.get('cases') if isinstance(data, dict) else None
    rows = data.get('private_receipts') if isinstance(data, dict) else None
    for items in (cases, rows):
        if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
            raise SystemExit(f'C5_{arm.upper()}_EXPECTED_ONE_REPLY_AND_RECEIPT')
    text = cases[0].get('text')
    if not isinstance(text, str) or not text.strip() or 'tenta de novo' in text.casefold():
        raise SystemExit(f'C5_{arm.upper()}_REPLY_NOT_USEFUL')
    receipt = rows[0]
    if 'cost_signal' in receipt:
        cost = receipt['cost_signal']
        if type(cost) is not int or cost != 0:
            # The native executor emits only integer 0 or no cost_signal.
            # In particular a JSON float may already have underflowed to 0.0.
            raise SystemExit(f'C5_{arm.upper()}_INVALID_COST_SIGNAL')
    records.append(receipt)
temporary = None
try:
    with tempfile.NamedTemporaryFile(
        mode='w', encoding='utf-8', dir=p, prefix='.c5-control-receipts-', delete=False
    ) as stream:
        temporary = Path(stream.name)
        json.dump(records, stream)
        stream.flush()
        os.fsync(stream.fileno())
    # Atomic creation without replacing an existing combined receipt.
    os.link(temporary, p / 'control-receipts.json')
finally:
    if temporary is not None:
        temporary.unlink(missing_ok=True)
# The native executor writes cost_signal as the JSON integer 0, or omits it.
# Do not count booleans, strings, floats or missing values as that signal.
signals = (row.get('cost_signal') for row in records)
explicit_zero = sum(type(signal) is int and signal == 0 for signal in signals)
print('C5_CONTROL_RECEIPTS_READY', f'explicit_zero={explicit_zero}')
PY
then
  finish DONE
fi
finish RECEIPTS_FAILED
