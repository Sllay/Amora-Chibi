"""PostgreSQL journal backend restricted to the disposable loopback lab."""
from contextlib import contextmanager
import re
from urllib.parse import urlsplit

from .schema import MIGRATIONS, VERSION

SCHEMA = "amora_continuity"
# Dedicated lock for journal migrations and writers. Readers use a consistent
# MVCC snapshot; no lock is held across a provider call.
JOURNAL_LOCK = 174930055


def postgres_sql(version):
    sql = MIGRATIONS[version]
    sql = sql.replace("json_extract(parents,'$[0]')", "(parents::jsonb->>0)")
    sql = sql.replace("json_each(e.audience) AS a", "jsonb_array_elements_text(e.audience::jsonb) AS a(value)")
    if version == 6:
        sql = sql.replace(
            "UPDATE continuity_decision SET ordinal=rowid;",
            """WITH ordered AS (
                SELECT d.id,d.campaign_id,row_number() OVER (
                    PARTITION BY d.campaign_id
                    ORDER BY COALESCE((s.result::jsonb #>> '{result,state,revision}')::bigint,0),d.id
                ) AS n
                FROM continuity_decision d LEFT JOIN continuity_step s
                    ON s.campaign_id=d.campaign_id AND s.id=d.step_id
            )
            UPDATE continuity_decision d SET ordinal=o.n FROM ordered o
            WHERE d.campaign_id=o.campaign_id AND d.id=o.id;""",
        )
    return sql


def sql_commands(version):
    return [statement.strip() for statement in postgres_sql(version).split(";") if statement.strip()]


class JournalRow:
    """Database rows retain both named and positional lookup."""
    def __init__(self, names, values):
        self.values = values
        self.named = dict(zip(names, values, strict=True))

    def __getitem__(self, key):
        return self.values[key] if isinstance(key, int) else self.named[key]

    def __iter__(self):
        return iter(self.values)

    def keys(self):
        return self.named.keys()


def rows(cursor):
    names = [column.name for column in cursor.description] if cursor.description else []
    return lambda values: JournalRow(names, values)


class PgSession:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, args=()):
        # Only repo-owned SQL strings use this API. User data travels via args.
        return self.conn.execute(sql.replace("?", "%s"), args)

    def executemany(self, sql, rows_):
        with self.conn.cursor() as cursor:
            cursor.executemany(sql.replace("?", "%s"), rows_)


class PostgresJournal:
    def __init__(self, endpoint):
        # The lab never consumes a production DSN, password, libpq service or
        # configured host. Accept only a literal loopback URL with a port.
        match = re.fullmatch(r"postgresql://127\.0\.0\.1:(\d{1,5})/amora_pg_synthetic", endpoint)
        if match is None or not 1 <= int(match[1]) <= 65535:
            raise ValueError("CONTINUITY_POSTGRES_LOOPBACK_LAB_REQUIRED")
        self.port = urlsplit(endpoint).port

    @contextmanager
    def connect(self, *, write=False, bootstrap=False):
        import psycopg

        with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=self.port,
                             dbname="amora_pg_synthetic", user="amora_ci", password="synthetic_only",
                             sslmode="disable", gssencmode="disable", options="", connect_timeout=5,
                             autocommit=True, row_factory=rows) as conn:
            if (conn.info.server_version // 10000 != 18 or conn.info.dbname != "amora_pg_synthetic"
                    or conn.info.user != "amora_ci"):
                raise RuntimeError("CONTINUITY_POSTGRES_LAB_IDENTITY")
            marker = conn.execute("SELECT current_setting('amora.continuity_lab', true)").fetchone()[0]
            if marker != "journal-v1":
                raise RuntimeError("CONTINUITY_POSTGRES_LAB_MARKER_REQUIRED")
            with conn.transaction():
                if not write:
                    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                conn.execute("SET LOCAL statement_timeout='5s'")
                conn.execute("SET LOCAL lock_timeout='4s'")
                if write:
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (JOURNAL_LOCK,))
                if bootstrap:
                    conn.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
                conn.execute(f"SET LOCAL search_path={SCHEMA}, pg_catalog")
                yield PgSession(conn)

    def migrate(self):
        with self.connect(write=True, bootstrap=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS continuity_schema(version INTEGER PRIMARY KEY)")
            applied = [row[0] for row in conn.execute("SELECT version FROM continuity_schema ORDER BY version")]
            if applied != list(range(1, len(applied) + 1)) or len(applied) > VERSION:
                raise RuntimeError("CONTINUITY_SCHEMA_UNSUPPORTED")
            for target in range(len(applied) + 1, VERSION + 1):
                for statement in sql_commands(target):
                    conn.execute(statement)
                conn.execute("INSERT INTO continuity_schema VALUES (?)", (target,))
