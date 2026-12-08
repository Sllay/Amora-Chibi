"""Emit guarded fresh/upgrade SQL for this revision's native PostgreSQL journal."""
from __future__ import annotations

import argparse
from pathlib import Path

from amora.continuity.postgres import JOURNAL_LOCK, SCHEMA, sql_commands
from amora.continuity.schema import VERSION

GUARD = """DO $$
BEGIN
    IF current_database() <> 'amora_pg_synthetic'
        OR current_user <> 'amora_ci'
        OR current_setting('server_version_num')::integer / 10000 <> 18
        OR current_setting('amora.continuity_lab', true) IS DISTINCT FROM 'journal-v1'
    THEN RAISE EXCEPTION 'CONTINUITY_POSTGRES_LAB_IDENTITY';
    END IF;
END $$"""


def export(start):
    if not 0 <= start < VERSION:
        raise ValueError("unexpected schema baseline")
    lead = [
        "BEGIN",
        GUARD,
        "SET LOCAL statement_timeout='5s'",
        "SET LOCAL lock_timeout='4s'",
        f"SELECT pg_advisory_xact_lock({JOURNAL_LOCK})",
    ]
    if start == 0:
        lead.append(f"CREATE SCHEMA {SCHEMA}")
    lead.append(f"SET LOCAL search_path={SCHEMA},pg_catalog")
    if start == 0:
        lead.append("CREATE TABLE continuity_schema(version INTEGER PRIMARY KEY)")
    else:
        expected = ",".join(str(v) for v in range(1, start + 1))
        lead.append(f"""DO $$
BEGIN
    IF (SELECT array_agg(version ORDER BY version) FROM continuity_schema)
        IS DISTINCT FROM ARRAY[{expected}]
    THEN RAISE EXCEPTION 'CONTINUITY_SCHEMA_WRONG_BASE';
    END IF;
END $$""")
    steps = [fragment for v in range(start + 1, VERSION + 1)
             for fragment in [*sql_commands(v), f"INSERT INTO continuity_schema VALUES ({v})"]]
    return ";\n\n".join([*lead, *steps, "COMMIT"]) + ";\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-version", type=int, default=0)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.write_text(export(args.from_version), encoding="utf-8")
