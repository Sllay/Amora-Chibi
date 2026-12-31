"""Core operator transfer of /delete receipts ONLY. Never a memory DB importer."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from .cleanup_receipts import HEX,MAX_KEYS,SCHEMA,STATES,ReceiptError


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'))
def fingerprint(namespace,rows):return hashlib.sha256(canonical([namespace,rows]).encode()).hexdigest()
def counts(rows):return {state:sum(s==state for _,s in rows) for state in STATES}


def namespace_check(namespace):
    if not isinstance(namespace,str) or not HEX.fullmatch(namespace):raise ReceiptError('CLEANUP_TRANSFER_NAMESPACE_REQUIRED')


def validate_rows(rows):
    if not isinstance(rows,list) or len(rows)>MAX_KEYS:raise ReceiptError('RECEIPT_CAPACITY')
    if any(not isinstance(r,(list,tuple)) or len(r)!=2 or not isinstance(r[0],str) or not HEX.fullmatch(r[0]) or r[1] not in STATES for r in rows):
        raise ReceiptError('CLEANUP_TRANSFER_ROWS_INVALID')
    if len({r[0] for r in rows})!=len(rows):raise ReceiptError('CLEANUP_TRANSFER_DUPLICATE')
    return sorted([list(r) for r in rows])


def read_sqlite(path):
    p=Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_size>64*1024*1024:
        raise ReceiptError('CLEANUP_TRANSFER_SNAPSHOT_REQUIRED')
    try:
        with closing(sqlite3.connect(p.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as db:
            db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF');db.execute('BEGIN')
            steps=0
            def budget():
                nonlocal steps
                steps+=1
                return steps>100_000
            db.set_progress_handler(budget,1000)
            if db.execute("SELECT name,type FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchall()!=[('cleanup_receipt_v1','table')]:
                raise ReceiptError('CLEANUP_TRANSFER_RECEIPTS_ONLY_REQUIRED')
            columns=[(r[1],r[2]) for r in db.execute('PRAGMA table_info(cleanup_receipt_v1)')]
            if columns!=[('scope_hash','TEXT'),('state','TEXT')]:raise ReceiptError('CLEANUP_TRANSFER_SQLITE_COLUMNS')
            # Refuse another domain from metadata before any full integrity scan.
            if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:raise ReceiptError('CLEANUP_TRANSFER_SQLITE_INTEGRITY')
            return validate_rows(db.execute('SELECT scope_hash,state FROM cleanup_receipt_v1 ORDER BY scope_hash LIMIT ?',(MAX_KEYS+1,)).fetchall())
    except ReceiptError:raise
    except Exception:raise ReceiptError('CLEANUP_TRANSFER_SQLITE_READ_FAILED') from None


def target_rows(raw,namespace):
    return validate_rows(list(raw.execute(f'SELECT scope_hash,state FROM {SCHEMA}.receipts WHERE namespace=%s ORDER BY scope_hash LIMIT %s',(namespace,MAX_KEYS+1))))


def import_rows(store,namespace,rows,*,dry_run=True):
    store.require_namespace(namespace)
    namespace_check(namespace);rows=validate_rows(rows)
    digest=fingerprint(namespace,rows)
    with store.transaction(write=not dry_run) as raw:
        current=target_rows(raw,namespace);known=dict(current)
        prior=raw.execute(f'SELECT 1 FROM {SCHEMA}.imports WHERE namespace=%s AND fingerprint=%s',(namespace,digest)).fetchone()
        if prior:
            return {'status':'already_applied','counts':counts(rows),'target_counts':counts(current),
                    'parity':current==rows,'source_rows_match':all(known.get(k)==s for k,s in rows),'new_rows':0}
        if any(k in known and known[k]!=s for k,s in rows):raise ReceiptError('CLEANUP_TRANSFER_CONFLICT')
        new=[(k,s) for k,s in rows if k not in known]
        if len(current)+len(new)>MAX_KEYS:raise ReceiptError('RECEIPT_CAPACITY')
        if not dry_run:
            if new:
                raw.execute(f'INSERT INTO {SCHEMA}.receipts SELECT %s,k,s FROM unnest(%s::text[],%s::text[]) AS r(k,s)',(namespace,[r[0] for r in new],[r[1] for r in new]))
            current=target_rows(raw,namespace)
            known=dict(current)
            if not all(known.get(k)==s for k,s in rows):raise ReceiptError('CLEANUP_TRANSFER_PARITY_FAILED')
            raw.execute(f'INSERT INTO {SCHEMA}.imports VALUES (%s,%s)',(namespace,digest))
        return {'status':'checked' if dry_run else 'imported','counts':counts(rows),'target_counts':counts(current),
                'parity':current==rows,'source_rows_match':all(known.get(k)==s for k,s in rows),'new_rows':len(new)}


def import_sqlite(store,path,namespace,*,dry_run=True):
    store.require_namespace(namespace)
    return import_rows(store,namespace,read_sqlite(path),dry_run=dry_run)


def export_snapshot(store,path,namespace):
    store.require_namespace(namespace)
    namespace_check(namespace)
    with store.transaction() as raw:rows=target_rows(raw,namespace)
    body={'format':'amora-delete-receipts','version':1,'namespace':namespace,'rows':rows,'counts':counts(rows)}
    envelope={'body':body,'sha256':hashlib.sha256(canonical(body).encode()).hexdigest()}
    p=Path(path);fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    try:
        with os.fdopen(fd,'w') as f:
            f.write(canonical(envelope));f.flush();os.fsync(f.fileno())
        directory=os.open(p.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
    except BaseException:
        p.unlink(missing_ok=True);raise ReceiptError('CLEANUP_EXPORT_WRITE_FAILED') from None
    return {'counts':counts(rows),'rows':len(rows)}


def read_export(path,namespace):
    namespace_check(namespace);p=Path(path)
    if p.is_symlink() or not p.is_file() or p.stat().st_mode&0o077 or p.stat().st_size>16*1024*1024:
        raise ReceiptError('CLEANUP_EXPORT_PRIVATE_FILE_REQUIRED')
    try:
        data=json.loads(p.read_bytes());body=data['body']
        if set(data)!={'body','sha256'} or set(body)!={'format','version','namespace','rows','counts'}:raise ValueError()
        if hashlib.sha256(canonical(body).encode()).hexdigest()!=data['sha256']:raise ValueError()
        if body['format']!='amora-delete-receipts' or body['version']!=1 or body['namespace']!=namespace:raise ValueError()
        rows=validate_rows(body['rows'])
        if counts(rows)!=body['counts']:raise ValueError()
        return rows
    except ReceiptError:raise
    except Exception:raise ReceiptError('CLEANUP_EXPORT_INVALID') from None


def rollback_sqlite(export,path,namespace):
    rows=read_export(export,namespace)
    p=Path(path);fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.close(fd)
    try:
        with closing(sqlite3.connect(p)) as db:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                db.execute("CREATE TABLE cleanup_receipt_v1(scope_hash TEXT PRIMARY KEY NOT NULL CHECK(length(scope_hash)=64),state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain'))) WITHOUT ROWID")
                db.executemany('INSERT INTO cleanup_receipt_v1 VALUES (?,?)',rows)
        if read_sqlite(p)!=rows:raise ReceiptError('CLEANUP_ROLLBACK_PARITY_FAILED')
    except BaseException:
        p.unlink(missing_ok=True);raise ReceiptError('CLEANUP_ROLLBACK_FAILED') from None
    return {'counts':counts(rows),'rows':len(rows)}
