"""Core-only PostgreSQL /delete receipts. No memory, RPG, DSN discovery or fallback."""
from contextlib import contextmanager
import re
import hmac
from threading import BoundedSemaphore

from .postgres_runtime_connection import PostgresTargetPolicy

SCHEMA='amora_cleanup_receipts'
VERSION=1
MARKER='amora:cleanup-receipts:v1'
APPROVAL='AUTHORIZE_CLEANUP_RECEIPTS_SCHEMA_V1'
HEX=re.compile(r'[a-f0-9]{64}\Z')
LOCK=174930060
MAX_KEYS=100_000
STATES=('armed','accepted','uncertain')
DDL=(
 f'CREATE SCHEMA {SCHEMA}',
 f'CREATE TABLE {SCHEMA}.schema_version(version INTEGER PRIMARY KEY CHECK(version=1))',
 f"CREATE TABLE {SCHEMA}.receipts(namespace TEXT NOT NULL CHECK(namespace ~ '^[0-9a-f]{{64}}$'), scope_hash TEXT NOT NULL CHECK(scope_hash ~ '^[0-9a-f]{{64}}$'), state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain')), PRIMARY KEY(namespace,scope_hash))",
 f"CREATE TABLE {SCHEMA}.imports(namespace TEXT NOT NULL CHECK(namespace ~ '^[0-9a-f]{{64}}$'), fingerprint TEXT NOT NULL CHECK(fingerprint ~ '^[0-9a-f]{{64}}$'), PRIMARY KEY(namespace,fingerprint))",
 f"COMMENT ON TABLE {SCHEMA}.receipts IS '{MARKER}'",
 f'INSERT INTO {SCHEMA}.schema_version VALUES (1)',
)
COLUMNS={
 'schema_version':[('version','integer','NO')],
 'receipts':[(x,'text','NO') for x in ('namespace','scope_hash','state')],
 'imports':[(x,'text','NO') for x in ('namespace','fingerprint')],
}
CHECKS={
 'schema_version':{'PRIMARY KEY (version)','CHECK ((version = 1))'},
 'receipts':{'PRIMARY KEY (namespace, scope_hash)',"CHECK ((namespace ~ '^[0-9a-f]{64}$'::text))", "CHECK ((scope_hash ~ '^[0-9a-f]{64}$'::text))", "CHECK ((state = ANY (ARRAY['armed'::text, 'accepted'::text, 'uncertain'::text])))"},
 'imports':{'PRIMARY KEY (namespace, fingerprint)',"CHECK ((namespace ~ '^[0-9a-f]{64}$'::text))", "CHECK ((fingerprint ~ '^[0-9a-f]{64}$'::text))"},
}


class ReceiptError(RuntimeError):
    """Stable codes only; never attach libpq errors or row payloads."""


def valid_keys(namespace,keys):
    if (not isinstance(namespace,str) or not HEX.fullmatch(namespace)
            or not isinstance(keys,list) or not 1<=len(keys)<=100
            or not all(isinstance(k,str) and HEX.fullmatch(k) for k in keys)
            or len(set(keys))!=len(keys)):
        raise ReceiptError('CLEANUP_RECEIPT_SCOPE_INVALID')


def review_schema(raw):
    tables={r[0] for r in raw.execute('SELECT table_name FROM information_schema.tables WHERE table_schema=%s',(SCHEMA,))}
    if tables!=set(COLUMNS):raise ReceiptError('CLEANUP_SCHEMA_NOT_READY')
    for name,expected in COLUMNS.items():
        actual=list(raw.execute('SELECT column_name,data_type,is_nullable FROM information_schema.columns WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position',(SCHEMA,name)))
        if actual!=expected:raise ReceiptError('CLEANUP_SCHEMA_MISMATCH')
        # PG18 represents NOT NULL in pg_constraint too. Those are already
        # checked above through information_schema.columns.is_nullable.
        constraints={r[0] for r in raw.execute("SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE n.nspname=%s AND t.relname=%s AND c.contype<>'n'",(SCHEMA,name))}
        if constraints!=CHECKS[name]:raise ReceiptError('CLEANUP_SCHEMA_CONSTRAINT_MISMATCH')
    if list(raw.execute(f'SELECT version FROM {SCHEMA}.schema_version'))!=[(VERSION,)]:
        raise ReceiptError('CLEANUP_SCHEMA_VERSION_UNSUPPORTED')
    marker=raw.execute('SELECT obj_description(c.oid) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relname=%s',(SCHEMA,'receipts')).fetchone()
    if marker!=(MARKER,):raise ReceiptError('CLEANUP_SCHEMA_MARKER_MISMATCH')


class ReceiptStore:
    def __init__(self,factory,target,*,namespace):
        if not callable(factory) or not isinstance(target,PostgresTargetPolicy):
            raise ReceiptError('CLEANUP_PINNED_FACTORY_REQUIRED')
        if not isinstance(namespace,str) or not HEX.fullmatch(namespace):
            raise ReceiptError('CLEANUP_NAMESPACE_CONFIGURATION')
        self.factory,self.target=factory,target
        self.namespace=namespace
        self.budget=BoundedSemaphore(4)

    def require_namespace(self,namespace):
        if not isinstance(namespace,str) or not hmac.compare_digest(namespace.encode(),self.namespace.encode()):
            raise ReceiptError('CLEANUP_NAMESPACE_MISMATCH')

    @contextmanager
    def transaction(self,*,write=False,review=True):
        if not self.budget.acquire(blocking=False):
            raise ReceiptError('CLEANUP_CONNECTION_BUDGET')
        raw=None
        try:
            raw=self.factory();self.target.verify(raw)
            if raw.autocommit is not True:raise ReceiptError('CLEANUP_AUTOCOMMIT_REQUIRED')
            with raw.transaction():
                if not write:raw.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                raw.execute("SET LOCAL statement_timeout='5s'")
                raw.execute("SET LOCAL lock_timeout='4s'")
                if write:raw.execute('SELECT pg_advisory_xact_lock(%s)',(LOCK,))
                if review:review_schema(raw)
                yield raw
        except ReceiptError:raise
        except Exception:
            # A write exception, including COMMIT, is ambiguous to its caller.
            # Nothing here retries or selects another backend.
            raise ReceiptError('CLEANUP_PERSISTENCE_UNAVAILABLE_OR_UNCERTAIN') from None
        finally:
            try:
                if raw is not None:raw.close()
            except Exception:
                pass
            finally:
                self.budget.release()

    def migrate(self,confirmation):
        if confirmation!=APPROVAL:raise ReceiptError('CLEANUP_SCHEMA_APPROVAL_REQUIRED')
        with self.transaction(write=True,review=False) as raw:
            exists=raw.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s',(SCHEMA,)).fetchone()
            if exists:
                review_schema(raw)
                return False
            for sql in DDL:raw.execute(sql)
            review_schema(raw)
            return True

    def reserve(self,namespace,keys):
        self.require_namespace(namespace)
        valid_keys(namespace,keys)
        with self.transaction(write=True) as raw:
            if raw.execute(f'SELECT 1 FROM {SCHEMA}.receipts WHERE namespace=%s AND scope_hash=ANY(%s)',(namespace,keys)).fetchone():return []
            count=raw.execute(f'SELECT count(*) FROM {SCHEMA}.receipts WHERE namespace=%s',(namespace,)).fetchone()[0]
            if count+len(keys)>MAX_KEYS:raise ReceiptError('RECEIPT_CAPACITY')
            with raw.cursor() as cursor:
                cursor.executemany(f"INSERT INTO {SCHEMA}.receipts VALUES (%s,%s,'armed')",[(namespace,k) for k in keys])
        return keys

    def settle(self,namespace,keys,state):
        self.require_namespace(namespace)
        valid_keys(namespace,keys)
        if state not in (None,'accepted','uncertain'):raise ReceiptError('CLEANUP_RECEIPT_STATE_INVALID')
        with self.transaction(write=True) as raw:
            if state is None:
                raw.execute(f"DELETE FROM {SCHEMA}.receipts WHERE namespace=%s AND scope_hash=ANY(%s) AND state='armed'",(namespace,keys))
            else:
                raw.execute(f"UPDATE {SCHEMA}.receipts SET state=%s WHERE namespace=%s AND scope_hash=ANY(%s) AND state='armed'",(state,namespace,keys))

    def lookup(self,namespace,keys):
        self.require_namespace(namespace)
        valid_keys(namespace,keys)
        with self.transaction() as raw:
            found=dict(raw.execute(f'SELECT scope_hash,state FROM {SCHEMA}.receipts WHERE namespace=%s AND scope_hash=ANY(%s)',(namespace,keys)))
        return {k:found.get(k) for k in keys}


def receipt_store_from_environment():
    """Default off; reuse the production Core gates and pinned TLS factory."""
    import os
    if os.getenv('AMORA_CLEANUP_RECEIPTS_BACKEND','off')=='off':return None
    if os.getenv('AMORA_CLEANUP_RECEIPTS_BACKEND')!='postgres':
        raise ReceiptError('CLEANUP_BACKEND_UNSUPPORTED')
    if os.getenv('AMORA_CLEANUP_PG_APPROVAL')!='AUTHORIZE_VERIFIED_DELETE_RECEIPTS_PG18':
        raise ReceiptError('CLEANUP_PRODUCTION_APPROVAL_REQUIRED')
    from .aiven_production_core_backend import require_production_core_policy
    from .aiven_staging_core_backend import tls_pinned_aiven_connection_factory
    require_production_core_policy()
    factory,target=tls_pinned_aiven_connection_factory('amora-cleanup-receipts-guarded')
    return ReceiptStore(factory,target,namespace=os.getenv('AMORA_CLEANUP_NAMESPACE',''))  # no connection or migration at startup
