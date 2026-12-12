"""Operator-only full-state transfer. Never the public fiction export.

Sources are readonly SQLite snapshots; the target must already be migrated.
All domains import in one transaction. IDs, ACL JSON and ordinal columns stay
verbatim. No personal-memory database is opened.
"""
import json
from contextlib import closing
from pathlib import Path
import sqlite3

from .persistence_lab import HEX, PersistenceConflict, canonical, digest
from .schema import VERSION

TABLES = (
    'continuity_campaign', 'continuity_character', 'continuity_event',
    'continuity_legacy_source', 'continuity_play', 'continuity_rule',
    'continuity_step', 'continuity_decision', 'continuity_compact',
    'continuity_audience', 'continuity_narration', 'continuity_inference',
)


def sqlite_snapshot(journal, receipts):
    def source(path):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise ValueError('PERSISTENCE_REGULAR_SNAPSHOT_REQUIRED')
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
        db.execute('PRAGMA query_only=ON')
        return db
    with closing(source(journal)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchone() != ('ok',) or db.execute('PRAGMA foreign_key_check').fetchall():
            raise ValueError('JOURNAL_SNAPSHOT_INTEGRITY')
        if db.execute('PRAGMA user_version').fetchone()[0] != VERSION:
            raise ValueError('JOURNAL_SNAPSHOT_VERSION')
        tables = {}
        for name in TABLES:
            cur = db.execute(f'SELECT * FROM {name}')
            columns = [c[0] for c in cur.description]
            rows = sorted([list(row) for row in cur], key=canonical)
            tables[name] = {'columns': columns, 'rows': rows}
    with closing(source(receipts)) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchone() != ('ok',):
            raise ValueError('RECEIPT_SNAPSHOT_INTEGRITY')
        rows = [list(r) for r in db.execute('SELECT scope_hash,state FROM cleanup_receipt_v1 ORDER BY scope_hash')]
        if len(rows)>100_000 or any(not HEX.fullmatch(k) or s not in ('armed','accepted','uncertain') for k,s in rows):
            raise ValueError('RECEIPT_SNAPSHOT_INVALID')
    return {'schema': 1, 'journal_version': VERSION, 'journal': tables, 'receipts': rows}


def import_snapshots(target, journal, receipts, namespace, *, check=True):
    if not HEX.fullmatch(namespace):
        raise ValueError('RECEIPT_NAMESPACE_REQUIRED')
    snapshot = sqlite_snapshot(journal, receipts)
    fingerprint = digest([namespace, snapshot])
    counts = {name: len(data['rows']) for name,data in snapshot['journal'].items()}
    with target.connect(write=not check) as db:
        prior = db.execute('SELECT 1 FROM amora_rpg_table_v1.imports WHERE kind=? AND fingerprint=?', ('sqlite-pair',fingerprint)).fetchone()
        if prior:
            return {'state': 'already_applied', 'fingerprint': fingerprint, 'counts': counts, 'receipts': len(snapshot['receipts'])}
        # Check all conflicts before the first insert, even in check-only mode.
        for name, data in snapshot['journal'].items():
            cur = db.execute(f'SELECT * FROM {name} LIMIT 0')
            # PgSession cursor description carries native PostgreSQL column names.
            columns = [c.name for c in cur.description]
            if columns != data['columns']:
                raise ValueError('JOURNAL_TARGET_COLUMNS')
            existing = {canonical(list(r)) for r in db.execute(f'SELECT * FROM {name}')}
            if existing and not {canonical(row) for row in data['rows']}.issuperset(existing):
                raise PersistenceConflict('JOURNAL_TARGET_NOT_EMPTY_OR_MATCHING')
        existing = {r[0]:r[1] for r in db.execute('SELECT scope_hash,state FROM amora_cleanup_v1.receipt WHERE namespace=?', (namespace,))}
        if len(set(existing) | {k for k,_ in snapshot['receipts']}) > 100_000:
            raise ValueError('RECEIPT_CAPACITY')
        if any(k in existing and existing[k] != state for k,state in snapshot['receipts']):
            raise PersistenceConflict('RECEIPT_IMPORT_CONFLICT')
        if not check:
            for name,data in snapshot['journal'].items():
                columns = ','.join(data['columns'])
                slots = ','.join('?' for _ in data['columns'])
                for row in data['rows']:
                    # Conflict must never silently replace an existing ACL or state.
                    db.execute(f'INSERT INTO {name}({columns}) VALUES ({slots}) ON CONFLICT DO NOTHING', row)
                actual = {canonical(list(r)) for r in db.execute(f'SELECT * FROM {name}')}
                if actual != {canonical(row) for row in data['rows']}:
                    raise PersistenceConflict('JOURNAL_IMPORT_PARITY')
            db.executemany('INSERT INTO amora_cleanup_v1.receipt VALUES (?,?,?) ON CONFLICT DO NOTHING', ((namespace,k,s) for k,s in snapshot['receipts']))
            db.execute('INSERT INTO amora_rpg_table_v1.imports VALUES (?,?)', ('sqlite-pair',fingerprint))
    return {'state':'checked' if check else 'imported', 'fingerprint':fingerprint, 'counts':counts, 'receipts':len(snapshot['receipts'])}


def full_state(target, namespace):
    if not HEX.fullmatch(namespace):
        raise ValueError('RECEIPT_NAMESPACE_REQUIRED')
    with target.connect() as db:
        journal = {}
        for name in TABLES:
            cur = db.execute(f'SELECT * FROM {name}')
            journal[name] = {'columns':[c.name for c in cur.description], 'rows':sorted([list(r) for r in cur], key=canonical)}
        row = db.execute('SELECT revision,payload FROM amora_rpg_table_v1.state WHERE singleton=1').fetchone()
        receipt = [list(r) for r in db.execute('SELECT scope_hash,state FROM amora_cleanup_v1.receipt WHERE namespace=? ORDER BY scope_hash', (namespace,))]
        return {'schema':1, 'journal_version':VERSION, 'receipt_namespace':namespace, 'journal':journal, 'table_revision':row[0], 'table':json.loads(row[1]), 'receipts':receipt}


def restore_state(target, snapshot, namespace, *, check=True):
    """Restore a full private export into a fresh, explicitly migrated target."""
    if not HEX.fullmatch(namespace) or snapshot.get('schema') != 1 or snapshot.get('journal_version') != VERSION or snapshot.get('receipt_namespace') != namespace or set(snapshot['journal']) != set(TABLES):
        raise ValueError('PERSISTENCE_EXPORT_VERSION')
    from .table import Campaign
    from .table_persistence import decode
    if not isinstance(snapshot.get('table_revision'),int) or snapshot['table_revision'] < 0:
        raise ValueError('PERSISTENCE_EXPORT_REVISION')
    decode(snapshot['table'],Campaign,None)
    if len(canonical(snapshot['table']).encode()) > 16*1024*1024:
        raise ValueError('RPG_PERSISTENCE_CAPACITY')
    fingerprint = digest([namespace,snapshot])
    with target.connect(write=not check) as db:
        if db.execute('SELECT 1 FROM amora_rpg_table_v1.imports WHERE kind=? AND fingerprint=?', ('full-state',fingerprint)).fetchone():
            return 'already_applied'
        if db.execute('SELECT revision FROM amora_rpg_table_v1.state WHERE singleton=1').fetchone()[0] != 0:
            raise PersistenceConflict('PERSISTENCE_RESTORE_FRESH_TARGET_REQUIRED')
        for name in TABLES:
            cur = db.execute(f'SELECT * FROM {name}')
            if cur.fetchone() is not None or [c.name for c in cur.description] != snapshot['journal'][name]['columns']:
                raise PersistenceConflict('PERSISTENCE_RESTORE_FRESH_TARGET_REQUIRED')
        if db.execute('SELECT 1 FROM amora_cleanup_v1.receipt WHERE namespace=?', (namespace,)).fetchone():
            raise PersistenceConflict('PERSISTENCE_RESTORE_FRESH_TARGET_REQUIRED')
        if len(snapshot['receipts'])>100_000:
            raise ValueError('RECEIPT_CAPACITY')
        for key,state in snapshot['receipts']:
            if not HEX.fullmatch(key) or state not in ('armed','accepted','uncertain'):
                raise ValueError('PERSISTENCE_EXPORT_RECEIPT_INVALID')
        if not check:
            for name in TABLES:
                data = snapshot['journal'][name]
                columns = ','.join(data['columns'])
                slots = ','.join('?' for _ in data['columns'])
                db.executemany(f'INSERT INTO {name}({columns}) VALUES ({slots})', data['rows'])
            db.execute('UPDATE amora_rpg_table_v1.state SET revision=?,payload=? WHERE singleton=1', (snapshot['table_revision'],canonical(snapshot['table'])))
            db.executemany('INSERT INTO amora_cleanup_v1.receipt VALUES (?,?,?)', ((namespace,k,s) for k,s in snapshot['receipts']))
            db.execute('INSERT INTO amora_rpg_table_v1.imports VALUES (?,?)', ('full-state',fingerprint))
    return 'checked' if check else 'restored'


def restore_sqlite(snapshot, journal, receipts, table_state):
    """Return path uses NEW files only. Never rewind accepted/uncertain receipts."""
    import os
    from .schema import MIGRATIONS
    from .table import Campaign
    from .table_persistence import decode
    if snapshot.get('schema') != 1 or snapshot.get('journal_version') != VERSION or set(snapshot['journal']) != set(TABLES):
        raise ValueError('PERSISTENCE_EXPORT_VERSION')
    decode(snapshot['table'],Campaign,None)
    paths = [Path(p) for p in (journal,receipts,table_state)]
    created = []
    try:
        for path in paths:
            fd = os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            os.close(fd)
            created.append(path)
        with sqlite3.connect(paths[0]) as db:
            for version in range(1, VERSION+1):
                db.executescript(MIGRATIONS[version])
            db.execute(f'PRAGMA user_version={VERSION}')
            for name in TABLES:
                data = snapshot['journal'][name]
                cols = [r[1] for r in db.execute(f'PRAGMA table_info({name})')]
                if cols != data['columns']:
                    raise ValueError('PERSISTENCE_EXPORT_COLUMNS')
                db.executemany(f"INSERT INTO {name} VALUES ({','.join('?' for _ in cols)})", data['rows'])
        with sqlite3.connect(paths[1]) as db:
            db.execute("CREATE TABLE cleanup_receipt_v1(scope_hash TEXT PRIMARY KEY NOT NULL CHECK(length(scope_hash)=64),state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain'))) WITHOUT ROWID")
            db.executemany('INSERT INTO cleanup_receipt_v1 VALUES (?,?)',snapshot['receipts'])
        with sqlite3.connect(paths[2]) as db:
            db.execute('CREATE TABLE rpg_table_state_v1(singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, payload TEXT NOT NULL)')
            db.execute('INSERT INTO rpg_table_state_v1 VALUES (1,?,?)',(snapshot['table_revision'],canonical(snapshot['table'])))
            db.execute('PRAGMA user_version=1')
    except BaseException:
        # Only files exclusively created by this invocation are removed.
        for path in created:
            path.unlink(missing_ok=True)
        raise
