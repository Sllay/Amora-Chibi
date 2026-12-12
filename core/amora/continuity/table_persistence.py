"""Private full-state codec and optimistic checkpointing for the table lab.

The public export deliberately excludes cards, ACL witnesses and replay state.
No PostgreSQL transaction remains open during model generation.
"""
import asyncio
from dataclasses import asdict
import time

from fastapi import HTTPException

from .persistence_lab import PersistenceConflict, canonical
from .table_export import TableArchive
from .table_world import World


def encode(campaigns):
    return {id: {
        'schema':1, 'id':c.id, 'name':c.name, 'characters':c.characters,
        'places':c.places, 'links':list(c.links.values()), 'transcript':c.transcript,
        'cursor':c.cursor, 'archive':asdict(c.archive), 'world':asdict(c.world),
        'requests':c.requests,
    } for id,c in campaigns.items()}


def decode(payload, factory, checkpoint):
    result = {}
    for id, value in payload.items():
        if value.get('schema') != 1 or value['id'] != id:
            raise ValueError('RPG_TABLE_SNAPSHOT_VERSION')
        c = factory(id, value['name'], time.monotonic(), value['characters'], value['places'],
                    {tuple(sorted((r['source'],r['target']))):r for r in value['links']}, value['transcript'],
                    value['cursor'], TableArchive(**value['archive']), World(**value['world']))
        c.requests = value['requests']
        c.checkpoint = checkpoint
        result[id] = c
    return result


class DurableTableLock:
    def __init__(self, table, backend, factory):
        self.table, self.backend, self.factory = table, backend, factory
        self.local = asyncio.Lock()
        self.revision = 0
        self.original = '{}'

    def reload(self):
        self.revision, payload = self.backend.table_read()
        self.table.campaigns = decode(payload, self.factory, self.checkpoint)
        self.original = canonical(payload)

    def checkpoint(self):
        payload = encode(self.table.campaigns)
        if canonical(payload) == self.original:
            return
        try:
            self.revision = self.backend.table_write(self.revision, payload)
        except PersistenceConflict:
            raise HTTPException(409,'RPG_TABLE_REVISION_CONFLICT') from None
        except Exception:
            raise HTTPException(503,'RPG_TABLE_PERSISTENCE_UNAVAILABLE') from None
        self.original = canonical(payload)

    async def __aenter__(self):
        await self.local.acquire()
        try:
            self.reload()
        except Exception:
            self.local.release()
            raise HTTPException(503,'RPG_TABLE_PERSISTENCE_UNAVAILABLE') from None
        return self

    async def __aexit__(self, kind, error, tb):
        try:
            if kind is None:
                self.checkpoint()
        finally:
            # A failed request is never handed to a later request as RAM truth.
            self.local.release()


class SQLiteTableReturn:
    """Explicit return target, initialized by full-state restore, never fallback."""
    def __init__(self, path):
        from pathlib import Path
        import stat
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_file() or stat.S_IMODE(self.path.stat().st_mode) & 0o077:
            raise ValueError('RPG_TABLE_RETURN_FILE_REQUIRED')
        import sqlite3
        with sqlite3.connect(self.path) as db:
            if db.execute('PRAGMA user_version').fetchone()[0] != 1:
                raise ValueError('RPG_TABLE_RETURN_SCHEMA')
            db.execute('SELECT revision,payload FROM rpg_table_state_v1 WHERE singleton=1').fetchone()

    def table_read(self):
        import sqlite3
        import json
        with sqlite3.connect(self.path) as db:
            row = db.execute('SELECT revision,payload FROM rpg_table_state_v1 WHERE singleton=1').fetchone()
            return row[0], json.loads(row[1])

    def table_write(self, revision, payload):
        import sqlite3
        encoded = canonical(payload)
        if len(encoded.encode()) > 16 * 1024 * 1024:
            raise ValueError('RPG_PERSISTENCE_CAPACITY')
        with sqlite3.connect(self.path, timeout=4) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('UPDATE rpg_table_state_v1 SET revision=revision+1,payload=? WHERE singleton=1 AND revision=? RETURNING revision',(encoded,revision)).fetchone()
            if row is None:
                raise PersistenceConflict('RPG_TABLE_REVISION_CONFLICT')
            return row[0]
