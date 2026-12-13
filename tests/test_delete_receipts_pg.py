"""Synthetic PG18/TLS only. No real Aiven, Discord, secrets or recovery volume."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from amora.storage.cleanup_receipts import ReceiptStore,ReceiptError,SCHEMA,APPROVAL,receipt_store_from_environment
from amora.storage.cleanup_receipt_transfer import import_sqlite,export_snapshot,rollback_sqlite,read_sqlite,read_export,import_rows

LIVE=os.getenv('AMORA_DELETE_PG_SYNTHETIC')=='1'
NS='a'*64
TOKEN='synthetic-cleanup-credential-'+'x'*40
ADMIN='synthetic-core-admin-'+'y'*40
MESSAGING='synthetic-worker-credential-'+'z'*40
K=lambda n:f'{n:064x}'


@pytest.fixture
def settings(monkeypatch,tmp_path):
    env={
        'AMORA_CLEANUP_RECEIPTS_BACKEND':'postgres','AMORA_CLEANUP_PG_APPROVAL':'AUTHORIZE_VERIFIED_DELETE_RECEIPTS_PG18',
        'AMORA_STORAGE_BACKEND':'postgres','AMORA_PG_PRODUCTION_APPROVAL':'AUTHORIZE_VERIFIED_AIVEN_PG18_CORE_CUTOVER',
        'AMORA_MODE':'cloud','AMORA_DURABLE_FILESYSTEM':'true','AMORA_PUBLIC_ORIGINS':'https://synthetic.example',
        'AMORA_POSTGRES_DSN':'postgresql://amora_ci:synthetic_only@pg-synthetic.aivencloud.com:5432/amora_pg_synthetic',
        'AMORA_POSTGRES_CA_FILE':'/tls/server.crt','AMORA_STAGING_EXPECTED_HOST':'pg-synthetic.aivencloud.com',
        'AMORA_STAGING_EXPECTED_PORT':'5432','AMORA_STAGING_EXPECTED_DATABASE':'amora_pg_synthetic',
        'AMORA_CLEANUP_INTERNAL_TOKEN':TOKEN,'AMORA_CLEANUP_NAMESPACE':NS,
        'AMORA_HOME':str(tmp_path),'AMORA_SECRET_LOCAL_API_TOKEN':ADMIN,'AMORA_MESSAGING_SERVICE_TOKEN':MESSAGING,
    }
    for key,value in env.items():monkeypatch.setenv(key,value)
    for key in ('AMORA_POSTGRES_CA_PEM','AMORA_PG_STAGING_APPROVAL'):
        monkeypatch.delenv(key,raising=False)
    return env


def test_selector_default_off_and_independent_gates(monkeypatch):
    monkeypatch.delenv('AMORA_CLEANUP_RECEIPTS_BACKEND',raising=False)
    assert receipt_store_from_environment() is None
    monkeypatch.setenv('AMORA_CLEANUP_RECEIPTS_BACKEND','sqlite')
    with pytest.raises(ReceiptError,match='BACKEND_UNSUPPORTED'):receipt_store_from_environment()
    monkeypatch.setenv('AMORA_CLEANUP_RECEIPTS_BACKEND','postgres')
    monkeypatch.delenv('AMORA_CLEANUP_PG_APPROVAL',raising=False)
    with pytest.raises(ReceiptError,match='APPROVAL_REQUIRED'):receipt_store_from_environment()
    monkeypatch.setenv('AMORA_CLEANUP_PG_APPROVAL','AUTHORIZE_VERIFIED_DELETE_RECEIPTS_PG18')
    monkeypatch.setenv('AMORA_STORAGE_BACKEND','sqlite')
    from amora.storage.postgres_runtime_connection import PostgresRuntimeError
    with pytest.raises(PostgresRuntimeError,match='PRODUCTION_SELECTOR_REQUIRED'):receipt_store_from_environment()


@pytest.fixture
def store(settings):
    if not LIVE:pytest.skip('explicit disposable PG18 container only')
    value=receipt_store_from_environment()
    raw=value.factory()
    try:raw.execute(f'DROP SCHEMA IF EXISTS {SCHEMA} CASCADE')
    finally:raw.close()
    assert value.migrate(APPROVAL)
    yield value
    raw=value.factory()
    try:raw.execute(f'DROP SCHEMA IF EXISTS {SCHEMA} CASCADE')
    finally:raw.close()


def fixture_file(path,rows):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE cleanup_receipt_v1(scope_hash TEXT PRIMARY KEY NOT NULL CHECK(length(scope_hash)=64),state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain'))) WITHOUT ROWID")
        db.executemany('INSERT INTO cleanup_receipt_v1 VALUES (?,?)',rows)
    return path


def test_tls_real_pinning_wrong_ca_and_no_auto_schema(store,settings,monkeypatch):
    from amora.storage.postgres_runtime_connection import PostgresRuntimeError
    raw=store.factory()
    try:
        assert raw.info.server_version//10000==18 and raw.info.get_parameters()['sslmode']=='verify-full'
        assert raw.pgconn.ssl_in_use
        raw.execute(f'DROP SCHEMA {SCHEMA} CASCADE')
    finally:raw.close()
    # Creating the configured store cannot recreate its schema.
    unprepared=receipt_store_from_environment()
    with pytest.raises(ReceiptError,match='SCHEMA_NOT_READY'):unprepared.reserve(NS,[K(1)])
    with unprepared.transaction(review=False) as raw:
        assert raw.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s',(SCHEMA,)).fetchone() is None
    with pytest.raises(ReceiptError,match='APPROVAL_REQUIRED'):unprepared.migrate('wrong')
    assert unprepared.migrate(APPROVAL)
    assert not unprepared.migrate(APPROVAL)
    monkeypatch.setenv('AMORA_STAGING_EXPECTED_DATABASE','wrong')
    with pytest.raises(PostgresRuntimeError,match='PIN_MISMATCH'):receipt_store_from_environment()
    monkeypatch.setenv('AMORA_STAGING_EXPECTED_DATABASE','amora_pg_synthetic')
    monkeypatch.setenv('AMORA_POSTGRES_CA_FILE','/tls/wrong.crt')
    rejected=receipt_store_from_environment()
    with pytest.raises(PostgresRuntimeError,match='CONNECT_FAILED'):rejected.factory()


def test_sqlite_dry_import_idempotence_counts_conflict_and_return(store,tmp_path):
    original=fixture_file(tmp_path/'source.sqlite',[(K(1),'armed'),(K(2),'accepted'),(K(3),'uncertain')])
    before=original.read_bytes()
    checked=import_sqlite(store,original,NS)
    assert checked['status']=='checked' and checked['counts']=={'armed':1,'accepted':1,'uncertain':1}
    assert store.lookup(NS,[K(1),K(2),K(3)])==dict.fromkeys([K(1),K(2),K(3)])
    assert import_sqlite(store,original,NS,dry_run=False)['parity']
    assert import_sqlite(store,original,NS,dry_run=False)['status']=='already_applied'
    conflicting=fixture_file(tmp_path/'conflict.sqlite',[(K(2),'uncertain'),(K(4),'armed')])
    with pytest.raises(ReceiptError,match='CONFLICT'):import_sqlite(store,conflicting,NS,dry_run=False)
    assert store.lookup(NS,[K(4)])[K(4)] is None
    # New receipts and lifecycle updates are part of rollback, never an old file.
    store.settle(NS,[K(1)],'accepted');store.reserve(NS,[K(5)]);store.settle(NS,[K(5)],'uncertain')
    assert not import_sqlite(store,original,NS,dry_run=False)['parity']
    export=tmp_path/'private.json';rollback=tmp_path/'return.sqlite'
    assert export_snapshot(store,export,NS)['counts']=={'armed':0,'accepted':2,'uncertain':2}
    assert rollback_sqlite(export,rollback,NS)['rows']==4
    assert dict(read_sqlite(rollback))=={K(1):'accepted',K(2):'accepted',K(3):'uncertain',K(5):'uncertain'}
    assert original.read_bytes()==before
    with pytest.raises(FileExistsError):rollback_sqlite(export,rollback,NS)
    with pytest.raises(ReceiptError):read_export(export,'b'*64)
    data=json.loads(export.read_text());data['body']['rows'][0][1]='armed';export.write_text(json.dumps(data))
    with pytest.raises(ReceiptError,match='EXPORT_INVALID'):read_export(export,NS)


def test_only_receipts_snapshot_allowed_without_reading_other_domains(store,tmp_path):
    bad=fixture_file(tmp_path/'wrong.sqlite',[(K(1),'armed')])
    with sqlite3.connect(bad) as db:
        db.execute('CREATE TABLE personal_memory(content TEXT)')
        db.execute("INSERT INTO personal_memory VALUES ('synthetic content must never be selected')")
    with pytest.raises(ReceiptError,match='RECEIPTS_ONLY_REQUIRED'):import_sqlite(store,bad,NS,dry_run=False)
    assert store.lookup(NS,[K(1)])[K(1)] is None
    corrupt=tmp_path/'corrupt.sqlite';corrupt.write_bytes(b'not a SQLite database')
    with pytest.raises(ReceiptError,match='SQLITE_READ_FAILED'):read_sqlite(corrupt)


class Proxy:
    def __init__(self,raw,*,fail_marker=False,commit_lost=False):self.raw,self.fail_marker,self.commit_lost=raw,fail_marker,commit_lost
    def __getattr__(self,key):return getattr(self.raw,key)
    def execute(self,sql,args=()):
        if self.fail_marker and sql.startswith(f'INSERT INTO {SCHEMA}.imports'):raise OSError('synthetic marker failure')
        return self.raw.execute(sql,args)
    @contextmanager
    def transaction(self):
        with self.raw.transaction():yield
        if self.commit_lost:raise OSError('synthetic lost commit acknowledgement')


def test_atomic_import_rollback_and_unknown_commit_never_retried(store,tmp_path):
    source=fixture_file(tmp_path/'source.sqlite',[(K(10),'armed'),(K(11),'accepted')])
    failing=ReceiptStore(lambda:Proxy(store.factory(),fail_marker=True),store.target,namespace=NS)
    with pytest.raises(ReceiptError):import_sqlite(failing,source,NS,dry_run=False)
    assert store.lookup(NS,[K(10),K(11)])=={K(10):None,K(11):None}
    calls=[]
    def factory():calls.append(1);return Proxy(store.factory(),commit_lost=True)
    ambiguous=ReceiptStore(factory,store.target,namespace=NS)
    with pytest.raises(ReceiptError,match='UNCERTAIN'):ambiguous.reserve(NS,[K(12)])
    assert len(calls)==1 and store.lookup(NS,[K(12)])[K(12)]=='armed'
    assert store.reserve(NS,[K(12)])==[]


def test_atomic_concurrent_overlapping_batches_and_restart(store):
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda ids:store.reserve(NS,ids),[[K(21),K(22)],[K(22),K(23)]]))
    assert sum(bool(r) for r in results)==1
    won=next(r for r in results if r)
    fresh=K(23) if K(21) in won else K(21)
    assert store.lookup(NS,[fresh])[fresh] is None
    store.settle(NS,won,'accepted');store.settle(NS,won,None)
    replacement=receipt_store_from_environment()
    assert replacement.reserve(NS,won)==[] and all(s=='accepted' for s in replacement.lookup(NS,won).values())
    with pytest.raises(ReceiptError,match='NAMESPACE_MISMATCH'):replacement.reserve('b'*64,won)
    separate=ReceiptStore(store.factory,store.target,namespace='b'*64)
    assert separate.reserve('b'*64,won)==won
    assert all(s=='accepted' for s in replacement.lookup(NS,won).values())


def test_runtime_minimum_privileges_no_ddl_or_other_domain_access(store):
    import psycopg
    raw=store.factory()
    try:
        raw.execute('DROP ROLE IF EXISTS cleanup_runtime_synthetic')
        raw.execute("CREATE ROLE cleanup_runtime_synthetic LOGIN PASSWORD 'synthetic_only'")
        raw.execute(f'GRANT USAGE ON SCHEMA {SCHEMA} TO cleanup_runtime_synthetic')
        raw.execute(f'GRANT SELECT ON {SCHEMA}.schema_version,{SCHEMA}.imports TO cleanup_runtime_synthetic')
        raw.execute(f'GRANT SELECT,INSERT,UPDATE,DELETE ON {SCHEMA}.receipts TO cleanup_runtime_synthetic')
        raw.execute('CREATE SCHEMA unrelated_synthetic')
        raw.execute('CREATE TABLE unrelated_synthetic.private_data(id INTEGER)')
        def connect():
            return psycopg.connect(host=store.target.host,port=5432,dbname='amora_pg_synthetic',user='cleanup_runtime_synthetic',password='synthetic_only',sslmode='verify-full',sslrootcert='/tls/server.crt',autocommit=True)
        restricted=ReceiptStore(connect,store.target,namespace=NS)
        assert restricted.reserve(NS,[K(30)])==[K(30)]
        restricted.settle(NS,[K(30)],'accepted')
        with connect() as conn:
            for sql in [f'CREATE TABLE {SCHEMA}.not_allowed(id INTEGER)','SELECT * FROM unrelated_synthetic.private_data']:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):conn.execute(sql)
    finally:
        raw.execute('DROP SCHEMA IF EXISTS unrelated_synthetic CASCADE')
        raw.execute('DROP OWNED BY cleanup_runtime_synthetic')
        raw.execute('DROP ROLE cleanup_runtime_synthetic');raw.close()


@pytest.fixture
def core_app(store,settings,request):
    import psycopg
    from amora.storage.postgres_runtime_synthetic_setup import prepare_disposable_core_v18
    from amora.app import AmoraCore
    from amora.api import create_api
    from amora.time import SimulatedClock, SystemClock
    # Original test-only schema builder keeps its loopback gate unchanged.
    raw=psycopg.connect(host='127.0.0.1',port=5432,dbname='amora_pg_synthetic',user='amora_ci',password='synthetic_only',autocommit=True)
    raw.execute('DROP SCHEMA IF EXISTS amora_pg_v18_lab CASCADE')
    prepare_disposable_core_v18(raw)
    core=None
    try:
        core=AmoraCore.bootstrap(clock=SystemClock() if request.node.name.startswith("test_gateway_bulk_100") else SimulatedClock()) # real selector, synthetic TLS
        assert core.database.backend.capabilities.name=='postgres-candidate'
        yield core,create_api(core)
    finally:
        if core is not None:
            core.close()
            assert getattr(core.database.backend,'delegate',core.database.backend).opened_connections==0
        raw.execute('DROP SCHEMA IF EXISTS amora_pg_v18_lab CASCADE');raw.close()


def test_full_core_auth_scope_other_domains_and_service_secrets(core_app,store,monkeypatch):
    from fastapi.testclient import TestClient
    from amora.api import create_api
    from amora.security import issue_browser_token
    core,app=core_app
    client=TestClient(app,base_url='https://synthetic.example')
    path='/v1/internal/cleanup/'+NS+'/reserve'
    headers={'Authorization':'Bearer '+TOKEN}
    try:
        assert client.post(path,json={'keys':[K(40)]},headers=headers).status_code==200
        assert client.post(path.replace(NS,'b'*64),json={'keys':[K(41)]},headers=headers).status_code==403
        for token in [ADMIN,MESSAGING,issue_browser_token(ADMIN,core.clock,'web'),'wrong']:
            assert client.post(path,json={'keys':[K(41)]},headers={'Authorization':'Bearer '+token}).status_code in (401,403)
        assert client.post(path,json={'keys':['raw-id'],'text':'denied'},headers=headers).status_code==422
        for url in ['/v1/state','/v1/memory','/v1/messaging/worker/outbound','/v1/operator/people']:
            assert client.get(url,headers=headers).status_code==403
        monkeypatch.setenv('AMORA_CLEANUP_INTERNAL_TOKEN',ADMIN)
        with pytest.raises(ValueError,match='distinct'):create_api(core)
    finally:client.close()


def test_node_http_real_core_tls_pg_crash_windows_and_source_invalidation(core_app,store,tmp_path):
    import socket
    import subprocess
    import threading
    import time
    import uvicorn
    from datetime import timedelta
    from uuid import uuid4
    from test_memory_reflection_queue import _request
    from test_memory_v03 import important_candidate
    from amora.memory.models import MemoryProvenance,ProvenanceKind
    core,app=core_app
    session='MSG_DISCORD_'+core.messaging._hash('primary|222222222222222222')
    memories={}
    for n in (1,7,8):
        request=_request().model_copy(update={'turn_id':uuid4(),'session_id':session,
            'metadata':{**_request().metadata,'native_message_id_hash':core.messaging._hash(str(333333333333333330+n)),
                        'transport_revision':1}})
        core.cognition.observe_input(request)
        memory=core.memory.remember(important_candidate(content=f'Fato sintético independente {n}.',
            provenance=MemoryProvenance(kind=ProvenanceKind.INFERENCE,source='cognition:synthetic-fixture',actor_id='ENTITY_AMORA',confidence=.95),
            owner_entity_id='PERSON_BK',remote_processing_allowed=False,metadata={'turn_id':str(request.turn_id)})).memory
        assert memory is not None
        memories[n]=memory.id
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen()
    async def simulated_time_app(scope,receive,send):
        # Separate synthetic minute-long windows; do not disable Core rate gates.
        core.clock.advance(timedelta(seconds=61))
        await app(scope,receive,send)
    server=uvicorn.Server(uvicorn.Config(simulated_time_app,log_level='error',lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    for _ in range(200):
        if server.started:break
        time.sleep(.01)
    assert server.started
    code=r'''
import assert from 'node:assert/strict';
import {CoreCleanupReceipts} from './workers/discord/cleanup-core-receipts.mjs';
import {DiscordCleanup} from './workers/discord/cleanup.mjs';
import {DiscordWorker} from './workers/discord/worker.mjs';
import {MessagingCoreClient} from './workers/common/core-client.mjs';
const baseUrl=process.argv[1],token=process.argv[2],namespace=process.argv[3],messaging=process.argv[4];
const APP='111111111111111111',CH='222222222222222222';
const id=n=>String(333333333333333330n+BigInt(n));
const journal=(fetchImpl=fetch)=>new CoreCleanupReceipts({baseUrl,token,namespace,account:'primary',fetchImpl});
const cleanup=j=>new DiscordCleanup({journal:j,report:()=>{},rest:{},ownerId:'synthetic',live:()=>true});
let deletes=0,calls=0;
const j=journal();await cleanup(j).remove(async()=>{deletes++;},APP,CH,[id(1)],false);
assert.equal(await journal().get(APP,CH,id(1)),'accepted');
await assert.rejects(cleanup(journal()).remove(async()=>{deletes++;},APP,CH,[id(1)],false),/ALREADY_RECORDED/);
// Drop the reserve response AFTER the Core committed it: no destructive call.
const reserveLost=journal(async(u,o)=>{calls++;await fetch(u,o);throw new Error('synthetic lost response');});
await assert.rejects(cleanup(reserveLost).remove(async()=>{deletes++;},APP,CH,[id(2)],false),/UNAVAILABLE/);
assert.equal(calls,1);assert.equal(await j.get(APP,CH,id(2)),'armed');
// Discord request ambiguous; never repeat it.
await assert.rejects(cleanup(j).remove(async()=>{deletes++;throw Object.assign(new Error('lost'),{code:'TIMEOUT'});},APP,CH,[id(3)],false));
assert.equal(await j.get(APP,CH,id(3)),'uncertain');
// Settlement never reached Core, then settlement committed but reply lost.
for(const [n,after] of [[4,false],[5,true]]) {
 const lost=journal(async(u,o)=>{if(u.endsWith('/settle')){if(after)await fetch(u,o);throw new Error('lost');}return fetch(u,o);});
 await assert.rejects(cleanup(lost).remove(async()=>{deletes++;},APP,CH,[id(n)],false),/OUTCOME_UNCERTAIN/);
 assert.equal(await j.get(APP,CH,id(n)),after?'accepted':'armed');
}
for(const n of [2,3,4,5])await assert.rejects(cleanup(journal()).remove(async()=>{deletes++;},APP,CH,[id(n)],false),/ALREADY_RECORDED/);
assert.equal(deletes,4);
// Outage prior to reservation blocks a delete, preserves Retry-After, and protects memory.
const unavailable=journal(async()=>new Response('',{status:503,headers:{'Retry-After':'9'}}));
await assert.rejects(unavailable.reserve(APP,CH,[id(6)]),e=>e.retryAfter==='9');
await assert.rejects(cleanup(unavailable).remove(async()=>{deletes++;},APP,CH,[id(6)],false),/UNAVAILABLE/);
assert.equal(await cleanup(unavailable).isCleanupDelete(APP,CH,id(6)),true);
assert.equal(deletes,4);
const overlap=await Promise.all([j.reserve(APP,CH,[id(10),id(11)]),journal().reserve(APP,CH,[id(11),id(12)])]);
assert.equal(overlap.filter(r=>r.length).length,1);
// Real worker Gateway deletion handling -> real Core invalidation HTTP.
const core=new MessagingCoreClient({baseUrl,token:messaging,platform:'discord',accountScope:'primary'});
const invalidations=[],invalidationErrors=[];const invalidate=core.invalidateSource.bind(core);
core.invalidateSource=async data=>{invalidations.push(data.nativeMessageId);try{return await invalidate(data);}catch(e){invalidationErrors.push(e.code);throw e;}};
const worker=new DiscordWorker({token:'synthetic-no-gateway',core,applicationId:APP,cleanupReceiptsPath:null,rest:{},imageGenerationConfig:{enabled:false}});
worker.cleanup.journal=journal();
await worker.handleMessageDelete({channel_id:CH,id:id(1)}); // tracked cleanup: no memory invalidation
await worker.handleMessageDelete({channel_id:CH,id:id(7)}); // ordinary delete: Core invalidates source
worker.cleanup.journal=unavailable;
await worker.handleMessageDelete({channel_id:CH,id:id(8)}); // unavailable receipts: no undue invalidation
worker.stop();
assert.deepEqual(invalidations,[id(7)]);assert.deepEqual(invalidationErrors,[]);
console.log('PASS real Node -> HTTP -> full Core -> TLS PG; simulated Discord; no gateway');
'''
    try:
        node='/opt/codex/runtimes/codex-primary-runtime/dependencies/node/bin/node'
        result=subprocess.run([node,'--input-type=module','-e',code,f'http://127.0.0.1:{listener.getsockname()[1]}',TOKEN,NS,MESSAGING],
            cwd=Path(__file__).resolve().parents[1],env={'PATH':os.environ['PATH']},capture_output=True,text=True,timeout=30)
        assert result.returncode==0,result.stdout+result.stderr
        assert 'PASS real Node' in result.stdout
        def invalidated(n):
            return core.messaging.reflections.source_invalidated(session,core.messaging._hash(str(333333333333333330+n)),1)
        assert not invalidated(1) and invalidated(7) and not invalidated(8)
        assert core.memory.get(memories[1]).archived_at is None
        assert core.memory.get(memories[7]).archived_at is not None
        assert core.memory.get(memories[8]).archived_at is None
    finally:
        server.should_exit=True;thread.join(timeout=10);listener.close()
    assert not thread.is_alive()
    from amora.app import AmoraCore
    core.close()
    reopened=AmoraCore.bootstrap(clock=core.clock)
    try:
        assert reopened.messaging.reflections.source_invalidated(session,reopened.messaging._hash('333333333333333337'),1)
        assert reopened.memory.get(memories[7]).archived_at is not None
        assert reopened.memory.get(memories[1]).archived_at is None
    finally:reopened.close()


def test_core_db_outage_blocks_receipts_but_not_other_domains(core_app,store,monkeypatch):
    from fastapi.testclient import TestClient
    from amora.api import create_api
    import amora.messaging.cleanup_receipt_routes as routes
    core,_=core_app
    calls=[]
    def broken():calls.append(1);raise OSError('synthetic DB outage')
    monkeypatch.setattr(routes,'receipt_store_from_environment',lambda:ReceiptStore(broken,store.target,namespace=NS))
    client=TestClient(create_api(core),base_url='https://synthetic.example')
    try:
        r=client.post('/v1/internal/cleanup/'+NS+'/reserve',json={'keys':[K(99)]},headers={'Authorization':'Bearer '+TOKEN})
        assert r.status_code==503 and r.headers['retry-after']=='1' and len(calls)==1
        assert store.lookup(NS,[K(99)])[K(99)] is None
        assert client.get('/v1/state',headers={'Authorization':'Bearer '+ADMIN}).status_code==200
    finally:client.close()


def test_schema_unknown_objects_capacity_and_migration_rollback(store):
    with store.transaction(write=True,review=False) as raw:
        raw.execute(f'CREATE TABLE {SCHEMA}.unknown_component(id INTEGER)')
    with pytest.raises(ReceiptError,match='SCHEMA_NOT_READY'):store.reserve(NS,[K(100)])
    with store.transaction(write=True,review=False) as raw:
        raw.execute(f'DROP TABLE {SCHEMA}.unknown_component')
        raw.execute(f"INSERT INTO {SCHEMA}.receipts SELECT %s,md5(i::text)||md5(i::text),'armed' FROM generate_series(1,100000) AS i",(NS,))
    with pytest.raises(ReceiptError,match='RECEIPT_CAPACITY'):store.reserve(NS,[K(999999)])
    assert store.lookup(NS,[K(999999)])[K(999999)] is None
    with pytest.raises(ReceiptError):store.reserve(NS,[K(1)]*2)
    with pytest.raises(ReceiptError):store.reserve(NS,[K(i) for i in range(101)])
    raw=store.factory()
    try:raw.execute(f'DROP SCHEMA {SCHEMA} CASCADE')
    finally:raw.close()
    class MigrationFailure(Proxy):
        def execute(self,sql,args=()):
            if sql.startswith('COMMENT ON TABLE'):raise OSError('synthetic DDL interruption')
            return self.raw.execute(sql,args)
    failing=ReceiptStore(lambda:MigrationFailure(store.factory()),store.target,namespace=NS)
    with pytest.raises(ReceiptError):failing.migrate(APPROVAL)
    with store.transaction(review=False) as raw:
        assert raw.execute('SELECT 1 FROM pg_namespace WHERE nspname=%s',(SCHEMA,)).fetchone() is None
    store.migrate(APPROVAL)


def test_operator_cli_is_core_only_counts_and_private_new_rollback(store,tmp_path,settings):
    import subprocess
    import sys
    source=fixture_file(tmp_path/'cli.sqlite',[(K(501),'accepted')])
    script=Path(__file__).resolve().parents[1]/'tools/ops/delete_receipts_pg.py'
    env={**settings,'PATH':os.environ['PATH'],'PYTHONPATH':str(script.parents[2]/'core'),'PYTHONDONTWRITEBYTECODE':'1'}
    def run(op,*args,exit=0):
        result=subprocess.run([sys.executable,str(script),op,*args],env=env,capture_output=True,text=True,timeout=15)
        assert result.returncode==exit,result.stderr
        assert K(501) not in result.stdout and TOKEN not in result.stdout
        return json.loads(result.stdout) if result.returncode==0 else result.stderr
    args=['--namespace',NS,'--file',str(source)]
    assert run('check',*args)['status']=='checked'
    assert 'FREEZE_CONFIRMATION_REQUIRED' in run('import',*args,exit=2)
    assert run('import',*args,'--confirmation','IMPORT_FINAL_FROZEN_DELETE_RECEIPTS_SNAPSHOT')['parity']
    assert run('import',*args,'--confirmation','IMPORT_FINAL_FROZEN_DELETE_RECEIPTS_SNAPSHOT')['status']=='already_applied'
    export=tmp_path/'export.json';output=tmp_path/'new.sqlite'
    run('export','--namespace',NS,'--file',str(export))
    run('rollback-sqlite','--namespace',NS,'--file',str(export),'--output',str(output))
    assert read_sqlite(output)==read_sqlite(source)


def test_gateway_bulk_100_one_real_rate_window_and_idempotent_memory_invalidation(core_app,store,monkeypatch):
    import hashlib
    import socket
    import subprocess
    import threading
    import time
    import uvicorn
    from amora.api import create_api
    import amora.messaging.cleanup_receipt_routes as routes
    core,_=core_app
    app_id,channel='111111111111111111','222222222222222222'
    ids=[str(444444444444444440+i) for i in range(100)]
    keys=[hashlib.sha256(json.dumps([app_id,'primary',channel,id],separators=(',',':')).encode()).hexdigest() for id in ids]
    partial_ids=[str(444444444444444640+i) for i in range(100)]
    partial_keys=[hashlib.sha256(json.dumps([app_id,'primary',channel,id],separators=(',',':')).encode()).hexdigest() for id in partial_ids]
    for group in (keys,partial_keys):
        store.reserve(NS,group[:3]);store.settle(NS,[group[1]],'accepted');store.settle(NS,[group[2]],'uncertain')
    observed={'connections':0,'receipt_selects':0,'http_lookups':0,'fail':False,'http_batches':0}
    class BatchQuerySpy(Proxy):
        def execute(self,sql,args=()):
            if sql.startswith(f'SELECT scope_hash,state FROM {SCHEMA}.receipts'):
                observed['receipt_selects']+=1
                assert 'scope_hash=ANY(%s)' in sql and len(args)==2 and len(args[1])==100
                assert all(key not in sql for key in args[1])
                if observed['fail']:raise OSError('synthetic bulk lookup failure')
            return self.raw.execute(sql,args)
    def factory():
        observed['connections']+=1
        return BatchQuerySpy(store.factory())
    batch_store=ReceiptStore(factory,store.target,namespace=NS)
    monkeypatch.setattr(routes,'receipt_store_from_environment',lambda:batch_store)
    from uuid import uuid4
    from test_memory_reflection_queue import _request
    from test_memory_v03 import important_candidate
    from amora.memory.models import MemoryProvenance,ProvenanceKind
    session='MSG_DISCORD_'+core.messaging._hash('primary|'+channel)
    memories=[]
    for index,id in enumerate(ids+partial_ids):
        request=_request().model_copy(update={'turn_id':uuid4(),'session_id':session,
            'metadata':{**_request().metadata,'native_message_id_hash':core.messaging._hash(id),'transport_revision':1}})
        core.cognition.observe_input(request)
        memory=core.memory.remember(important_candidate(content=f'Informação sintética do lote {index}.',
            provenance=MemoryProvenance(kind=ProvenanceKind.INFERENCE,source='cognition:synthetic-fixture',actor_id='ENTITY_AMORA',confidence=.95),
            owner_entity_id='PERSON_BK',remote_processing_allowed=False,metadata={'turn_id':str(request.turn_id)})).memory
        assert memory is not None
        memories.append(memory.id)
    app=create_api(core)
    started=time.monotonic()
    async def timed_app(scope,receive,send):
        if scope['path'].endswith('/invalidate-batch'):observed['http_batches']+=1
        if scope['path'].endswith('/lookup'):observed['http_lookups']+=1
        await app(scope,receive,send)
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen()
    server=uvicorn.Server(uvicorn.Config(timed_app,log_level='error',lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    for _ in range(200):
        if server.started:break
        time.sleep(.01)
    assert server.started
    code=r'''
import assert from 'node:assert/strict';
import {CoreCleanupReceipts} from './workers/discord/cleanup-core-receipts.mjs';
import {MessagingCoreClient} from './workers/common/core-client.mjs';
import {DiscordWorker} from './workers/discord/worker.mjs';
const [baseUrl,token,namespace,messaging,offset]=process.argv.slice(1);
const ids=Array.from({length:100},(_,i)=>String(444444444444444440n+BigInt(offset)+BigInt(i)));
let queries=0,invalidations=0;
const journal=new CoreCleanupReceipts({baseUrl,token,namespace,account:'primary',fetchImpl:async(u,o)=>{queries++;return fetch(u,o);}});
const core=new MessagingCoreClient({baseUrl,token:messaging,platform:'discord',accountScope:'primary'});
const original=core.invalidateSources.bind(core);
core.invalidateSources=async data=>{invalidations++;return original(data);};
const worker=new DiscordWorker({token:'synthetic-no-gateway',core,applicationId:'111111111111111111',cleanupReceiptsPath:null,rest:{},imageGenerationConfig:{enabled:false}});
worker.cleanup.journal=journal;
try {
 const event={channel_id:'222222222222222222',ids};
 if(offset==='200'){
   await assert.rejects(worker.handleMessageBulkDelete(event),e=>e.status===500);
   await worker.handleMessageBulkDelete(event);
   assert.equal(queries,2);assert.equal(invalidations,2);
 }else{
   await worker.handleMessageBulkDelete(event);
   assert.equal(queries,1);assert.equal(invalidations,offset==='0'?1:0);
 }
} finally {worker.stop();}
'''
    try:
        node='/opt/codex/runtimes/codex-primary-runtime/dependencies/node/bin/node'
        def run(offset):
            result=subprocess.run([node,'--input-type=module','-e',code,f'http://127.0.0.1:{listener.getsockname()[1]}',TOKEN,NS,MESSAGING,str(offset)],
                cwd=Path(__file__).resolve().parents[1],env={'PATH':os.environ['PATH']},capture_output=True,text=True,timeout=30)
            assert result.returncode==0,result.stdout+result.stderr
        run(0)
        assert observed['http_lookups']==observed['connections']==observed['receipt_selects']==1
        assert [core.messaging.reflections.source_invalidated(session,core.messaging._hash(id),1) for id in ids]==[False]*3+[True]*97
        first=[core.memory.get(id).archived_at for id in memories[:100]]
        assert all(value is None for value in first[:3]) and all(value is not None for value in first[3:])
        assert observed['http_batches']==1
        run(0) # new worker / same event: persisted idempotence, not local dedupe
        replay=[core.memory.get(id).archived_at for id in memories[:100]]
        assert replay==first
        assert observed['http_batches']==2
        observed['fail']=True
        run(100)
        assert observed['http_lookups']==observed['connections']==observed['receipt_selects']==3
        assert observed['http_batches']==2
        assert not any(core.messaging.reflections.source_invalidated(session,core.messaging._hash(str(444444444444444540+i)),1) for i in range(100))
        # A fresh event loses its response after seven committed items. Replay
        # runs the real worker again, rechecks receipts and completes remaining IDs.
        observed['fail']=False
        original=core.messaging.invalidate_transport
        interrupted=[]
        partial_snapshot=[]
        def fail_after_seventh(item):
            result=original(item)
            if item.native_message_id in partial_ids:
                interrupted.append(item.native_message_id)
                if len(interrupted)==7:
                    partial_snapshot.extend(core.memory.get(id).archived_at for id in memories[100:])
                    raise OSError('synthetic lost partial batch acknowledgement')
            return result
        monkeypatch.setattr(core.messaging,'invalidate_transport',fail_after_seventh)
        run(200)
        assert partial_snapshot[:3]==[None]*3
        assert all(value is not None for value in partial_snapshot[3:10])
        assert all(value is None for value in partial_snapshot[10:])
        completed=[core.memory.get(id).archived_at for id in memories[100:]]
        assert completed[:3]==[None]*3 and all(value is not None for value in completed[3:])
        assert completed[3:10]==partial_snapshot[3:10] # no repeated archive effects
        assert observed['http_batches']==4
        for group in (keys,partial_keys):
            assert store.lookup(NS,group[:3])==dict(zip(group[:3],['armed','accepted','uncertain']))
        import httpx
        url=f'http://127.0.0.1:{listener.getsockname()[1]}/v1/messaging/worker/invalidate-batch'
        payload={'platform':'discord','account_scope':'primary','conversation_id':channel,'reason':'DISCORD_MESSAGE_BULK_DELETED',
                 'items':[{'native_message_id':'synthetic-limit-control','transport_revision':2}]}
        with httpx.Client(trust_env=False) as client:
            for credential in ('wrong',TOKEN):
                assert client.post(url,json=payload,headers={'Authorization':'Bearer '+credential}).status_code in (401,403)
            responses=[client.post(url,json=payload,headers={'Authorization':'Bearer '+MESSAGING}) for _ in range(21)]
        assert any(r.status_code==429 and r.headers.get('Retry-After')=='60' for r in responses)
        assert all(r.status_code in (200,429) for r in responses)
        elapsed=time.monotonic()-started
        assert elapsed<60 # no clock advances: event, replay, failure and active limit in one real window
        print(f"bulk100: ordinary=97 protected=3 lookup_failure_invalidated=0 replay_unchanged=100 partial_replay=97/97 elapsed={elapsed:.3f}s limit429=confirmed")
    finally:
        server.should_exit=True;thread.join(timeout=10);listener.close()
    assert not thread.is_alive()
