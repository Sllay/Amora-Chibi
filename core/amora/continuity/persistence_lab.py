"""Opt-in persistence experiment. Only the marked PostgreSQL 18 loopback lab.

No deployment selector, external DSN or personal-memory tables are accepted.
"""
from contextlib import contextmanager
import hashlib
import json
import re

from .postgres import PostgresJournal

HEX = re.compile(r"[0-9a-f]{64}\Z")
LOCK = 174930056


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class PersistenceConflict(ValueError):
    pass


class PersistenceLab:
    """Core-only writer. Transactions end before any provider/Discord request."""
    def __init__(self, endpoint):
        self.journal = PostgresJournal(endpoint)  # preserve the lab's identity gate

    @contextmanager
    def connect(self, *, write=False):
        with self.journal.connect(write=write, bootstrap=write) as db:
            if write:
                db.execute("SELECT pg_advisory_xact_lock(?)", (LOCK,))
            yield db

    def migrate(self):
        self.journal.migrate()
        with self.connect(write=True) as db:
            db.execute("CREATE SCHEMA IF NOT EXISTS amora_rpg_table_v1")
            db.execute("CREATE SCHEMA IF NOT EXISTS amora_cleanup_v1")
            db.execute("CREATE TABLE IF NOT EXISTS amora_rpg_table_v1.schema_version(version INTEGER PRIMARY KEY)")
            versions = [x[0] for x in db.execute("SELECT version FROM amora_rpg_table_v1.schema_version ORDER BY version")]
            if versions not in ([], [1]):
                raise ValueError("RPG_PERSISTENCE_SCHEMA_UNSUPPORTED")
            if not versions:
                db.execute("CREATE TABLE amora_rpg_table_v1.state (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision BIGINT NOT NULL, payload TEXT NOT NULL)")
                db.execute("INSERT INTO amora_rpg_table_v1.state VALUES (1,0,'{}')")
                db.execute("CREATE TABLE amora_rpg_table_v1.imports (kind TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(kind,fingerprint))")
                db.execute("INSERT INTO amora_rpg_table_v1.schema_version VALUES (1)")
            db.execute("CREATE TABLE IF NOT EXISTS amora_cleanup_v1.schema_version(version INTEGER PRIMARY KEY)")
            versions = [x[0] for x in db.execute("SELECT version FROM amora_cleanup_v1.schema_version ORDER BY version")]
            if versions not in ([], [1]):
                raise ValueError("CLEANUP_PERSISTENCE_SCHEMA_UNSUPPORTED")
            if not versions:
                db.execute("CREATE TABLE amora_cleanup_v1.receipt (namespace TEXT NOT NULL CHECK(length(namespace)=64), scope_hash TEXT NOT NULL CHECK(length(scope_hash)=64), state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain')), PRIMARY KEY(namespace,scope_hash))")
                db.execute("INSERT INTO amora_cleanup_v1.schema_version VALUES (1)")

    def table_read(self):
        with self.connect() as db:
            r = db.execute("SELECT revision,payload FROM amora_rpg_table_v1.state WHERE singleton=1").fetchone()
            return r[0], json.loads(r[1])

    def table_write(self, revision, payload):
        encoded = canonical(payload)
        if len(encoded.encode()) > 16 * 1024 * 1024:
            raise ValueError("RPG_PERSISTENCE_CAPACITY")
        with self.connect(write=True) as db:
            r = db.execute("UPDATE amora_rpg_table_v1.state SET revision=revision+1,payload=? WHERE singleton=1 AND revision=? RETURNING revision", (encoded, revision)).fetchone()
            if r is None:
                raise PersistenceConflict("RPG_TABLE_REVISION_CONFLICT")
            return r[0]

    @staticmethod
    def keys(namespace, keys):
        if not HEX.fullmatch(namespace) or not 1 <= len(keys) <= 100 or len(set(keys)) != len(keys) or not all(isinstance(k, str) and HEX.fullmatch(k) for k in keys):
            raise ValueError("CLEANUP_RECEIPT_SCOPE_INVALID")

    def reserve(self, namespace, keys):
        self.keys(namespace, keys)
        with self.connect(write=True) as db:
            for key in keys:
                if db.execute("SELECT 1 FROM amora_cleanup_v1.receipt WHERE namespace=? AND scope_hash=?", (namespace, key)).fetchone():
                    return []
            count = db.execute("SELECT count(*) FROM amora_cleanup_v1.receipt WHERE namespace=?", (namespace,)).fetchone()[0]
            if count + len(keys) > 100_000:
                raise ValueError("RECEIPT_CAPACITY")
            db.executemany("INSERT INTO amora_cleanup_v1.receipt VALUES (?,?,'armed')", ((namespace, key) for key in keys))
        return keys

    def settle(self, namespace, keys, state):
        self.keys(namespace, keys)
        if state not in (None, "accepted", "uncertain"):
            raise ValueError("CLEANUP_RECEIPT_STATE_INVALID")
        with self.connect(write=True) as db:
            for key in keys:
                if state is None:
                    db.execute("DELETE FROM amora_cleanup_v1.receipt WHERE namespace=? AND scope_hash=? AND state='armed'", (namespace, key))
                else:
                    db.execute("UPDATE amora_cleanup_v1.receipt SET state=? WHERE namespace=? AND scope_hash=? AND state='armed'", (state, namespace, key))

    def lookup(self, namespace, keys):
        self.keys(namespace, keys)
        with self.connect() as db:
            return {key: (r[0] if (r := db.execute("SELECT state FROM amora_cleanup_v1.receipt WHERE namespace=? AND scope_hash=?", (namespace,key)).fetchone()) else None) for key in keys}
