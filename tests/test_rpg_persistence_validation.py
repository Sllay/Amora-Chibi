"""Destructive only inside the explicitly marked synthetic PG18 database."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx
import pytest

from amora.continuity.models import Campaign as CampaignIn, Evidence
from amora.continuity.persistence_lab import PersistenceLab, PersistenceConflict, canonical, digest
from amora.continuity.persistence_transfer import import_snapshots, full_state, restore_state, restore_sqlite, sqlite_snapshot
from amora.continuity.receipt_routes import register_receipt_routes
from amora.continuity.store import ContinuityStore
from amora.continuity import table

ENDPOINT = os.getenv('AMORA_CONTINUITY_PG_TEST_ENDPOINT')
pytestmark = pytest.mark.skipif(not ENDPOINT, reason='explicit disposable PostgreSQL lab required')
NS = 'a'*64
TOKEN = 'synthetic-only-receipt-credential-'+'x'*40
K = lambda n: f'{n:064x}'


@pytest.fixture
def pg():
    store = PersistenceLab(ENDPOINT)
    def clear():
        with store.connect(write=True) as db:
            for schema in ('amora_rpg_table_v1','amora_cleanup_v1','amora_continuity'):
                db.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
    clear()
    store.migrate()
    yield store
    clear()


def sources(tmp_path):
    journal, receipts = tmp_path/'journal.sqlite', tmp_path/'receipts.sqlite'
    clock = SimpleNamespace(now=lambda:datetime(2026,12,12,tzinfo=timezone.utc))
    store = ContinuityStore(journal, SimpleNamespace(clock=clock))
    c,a,b,e = [str(uuid4()) for _ in range(4)]
    store.create_campaign(CampaignIn(id=c,title='Ficção sintética',characters=[{'id':a,'name':'Iara'},{'id':b,'name':'Nara'}]))
    store.add(c,Evidence(id=e,scene='ponte',subject=b,kind='observation',text='Nara trouxe o mapa.',audience=[a]))
    store.add(c,Evidence(id=uuid4(),scene='ponte',subject=b,kind='correction',text='Nara trouxe uma carta.',audience=[a],parents=[e]))
    with sqlite3.connect(receipts) as db:
        db.execute("CREATE TABLE cleanup_receipt_v1(scope_hash TEXT PRIMARY KEY,state TEXT)")
        db.executemany('INSERT INTO cleanup_receipt_v1 VALUES (?,?)',[(K(1),'armed'),(K(2),'accepted'),(K(3),'uncertain')])
    return journal,receipts,c,a,b


def test_two_readonly_imports_parity_and_acl(pg,tmp_path):
    journal,receipts,c,a,b = sources(tmp_path)
    before = [p.read_bytes() for p in (journal,receipts)]
    original = full_state(pg,NS)
    assert import_snapshots(pg,journal,receipts,NS,check=True)['state']=='checked'
    assert full_state(pg,NS)==original
    assert import_snapshots(pg,journal,receipts,NS,check=False)['state']=='imported'
    expected = full_state(pg,NS)
    assert import_snapshots(pg,journal,receipts,NS,check=False)['state']=='already_applied'
    assert full_state(pg,NS)==expected
    assert before == [p.read_bytes() for p in (journal,receipts)]
    source = sqlite_snapshot(journal,receipts)
    assert expected['journal']==source['journal'] and expected['receipts']==source['receipts']
    store = ContinuityStore(None,SimpleNamespace(),postgres=pg.journal)
    assert len(store.inspect(c,a,24))==1
    assert store.inspect(c,b,24)==[]


def test_import_failure_rolls_back_every_domain(pg,tmp_path):
    journal,receipts,*_ = sources(tmp_path)
    with pg.connect(write=True) as db:
        db.execute("ALTER TABLE amora_cleanup_v1.receipt ADD CONSTRAINT reject_synthetic CHECK(state != 'uncertain')")
    with pytest.raises(Exception):
        import_snapshots(pg,journal,receipts,NS,check=False)
    snapshot = full_state(pg,NS)
    assert not snapshot['receipts'] and all(not x['rows'] for x in snapshot['journal'].values())
    assert snapshot['table_revision']==0


def test_concurrent_atomic_reservations_overlaps_and_rollback(pg):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _:pg.reserve(NS,[K(10),K(11)]),range(8)))
    assert sum(bool(r) for r in results)==1
    assert pg.reserve(NS,[K(12),K(10)])==[]
    assert pg.lookup(NS,[K(12)])[K(12)] is None
    with pytest.raises(RuntimeError):
        with pg.connect(write=True) as db:
            db.execute("INSERT INTO amora_cleanup_v1.receipt VALUES (?,?,'armed')",(NS,K(13)))
            raise RuntimeError('injected before commit')
    assert pg.lookup(NS,[K(13)])[K(13)] is None
    pg.settle(NS,[K(10)],'accepted')
    pg.settle(NS,[K(10)],None)
    assert pg.lookup(NS,[K(10)])[K(10)]=='accepted'
    pg.settle(NS,[K(11)],'uncertain')
    assert PersistenceLab(ENDPOINT).reserve(NS,[K(10),K(11)])==[]


def test_receipt_api_credentials_scope_body_and_availability(pg,monkeypatch):
    app=FastAPI();register_receipt_routes(app,pg,token=TOKEN,namespace=NS)
    client=TestClient(app)
    def call(op,body,ns=NS,token=TOKEN):
        return client.post('/v1/internal/cleanup/'+ns+'/'+op,headers={'Authorization':'Bearer '+token},json=body)
    assert call('reserve',{'keys':[K(21)]},token='wrong').status_code==403
    assert call('reserve',{'keys':[K(21)]},ns='b'*64).status_code==403
    assert call('reserve',{'keys':['raw-discord-id']}).status_code==422
    assert call('reserve',{'keys':[K(21)],'text':'not allowed'}).status_code==422
    assert call('reserve',{'keys':[K(21)]}).json()=={'keys':[K(21)]}
    assert call('lookup',{'keys':[K(21)]}).json()=={'states':{K(21):'armed'}}
    assert call('settle',{'keys':[K(21)],'state':'accepted'}).status_code==200
    monkeypatch.setattr(pg,'reserve',lambda *a:(_ for _ in ()).throw(OSError('synthetic outage')))
    failure=call('reserve',{'keys':[K(22)]})
    assert failure.status_code==503 and failure.headers['retry-after']=='1'
    assert pg.lookup(NS,[K(22)])[K(22)] is None


def child(monkeypatch):
    monkeypatch.setenv('AMORA_MODE','local')
    monkeypatch.setenv('AMORA_RPG_PILOT_TABLE_CHILD','1')
    monkeypatch.setenv('AMORA_RPG_TABLE_POSTGRES_LAB','1')
    monkeypatch.setenv('AMORA_CONTINUITY_JOURNAL_ENDPOINT',ENDPOINT)
    app=FastAPI();table.register_rpg_table(app,object())
    @app.middleware('http')
    async def auth(request:Request,next_handler):
        if request.headers.get('authorization')=='Bearer '+TOKEN:
            request.state.security_role='admin'
        return await next_handler(request)
    return app


def send(client,method,path,body=None):
    r=client.request(method,path,json=body,headers={'Authorization':'Bearer '+TOKEN})
    assert r.status_code<300,r.text
    return r.json()


def test_table_first_turn_restart_replay_scenes_and_private_export(pg,monkeypatch):
    app=child(monkeypatch);client=TestClient(app)
    c=send(client,'POST',table.ROOT,{'name':'Mesa sintética'})['campaign'];url=table.ROOT+'/'+c['id']
    place=send(client,'POST',url+'/places',{'name':'Ponte'})['campaign']['places'][0]
    send(client,'POST',url+'/scenes',{'name':'Manhã','location_id':place['id'],'activate':True})
    actor=send(client,'POST',url+'/characters',{'name':'Nara','reference':'Referência privada fictícia'})['campaign']['characters'][0]
    payload={'text':'A carta chegou.','request_id':str(uuid4())}
    first=send(client,'POST',url+'/turn',payload)
    assert len(first['campaign']['transcript'])==1
    other=TestClient(child(monkeypatch))
    assert send(other,'POST',url+'/turn',payload)==first
    assert send(other,'GET',url)['campaign']==first['campaign']
    public=send(other,'GET',url+'/export')
    assert 'Referência privada' not in json.dumps(public,ensure_ascii=False)
    private=full_state(pg,NS)
    assert 'Referência privada' in canonical(private)
    assert private['table'][c['id']]['world']['active_scene_id']
    conflict=other.post(url+'/turn',headers={'Authorization':'Bearer '+TOKEN},json=payload|{'text':'Outro texto.'})
    assert conflict.status_code==409
    assert other.get(url).status_code==403


def test_table_human_checkpoint_before_model_failure_and_no_rerun(pg,monkeypatch):
    client=TestClient(child(monkeypatch))
    c=send(client,'POST',table.ROOT,{'name':'Interrupção'})['campaign'];url=table.ROOT+'/'+c['id']
    send(client,'POST',url+'/characters',{'name':'Iara'})
    calls=[]
    async def fail(*a,**kw):
        snapshot=full_state(pg,NS)
        assert snapshot['table'][c['id']]['archive']['rows'][0]['text']=='O sino tocou.'
        # No transaction from the table spans this generation.
        with pg.connect() as db:
            assert db.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND state='idle in transaction'").fetchone()[0]==0
        calls.append(1)
        raise RuntimeError('injected process failure')
    monkeypatch.setattr(table,'realize_table_actor',fail)
    data={'text':'O sino tocou.','request_id':str(uuid4()),'auto':True,'remote_processing_allowed':True}
    with pytest.raises(RuntimeError):send(client,'POST',url+'/turn',data)
    next_client=TestClient(child(monkeypatch))
    assert len(send(next_client,'GET',url)['campaign']['transcript'])==1
    r=next_client.post(url+'/turn',json=data,headers={'Authorization':'Bearer '+TOKEN})
    assert r.status_code==409 and 'PENDING_REVIEW' in r.text and len(calls)==1
    reviewed=send(next_client,'POST',url+'/turns/'+data['request_id']+'/abandon',{})
    assert reviewed['warnings']==['RPG_TABLE_INTERRUPTED_REVIEWED']
    continued=send(next_client,'POST',url+'/turn',{'text':'A tarde chegou.','request_id':str(uuid4())})
    assert len(continued['campaign']['transcript'])==2 and len(calls)==1


def test_table_competing_core_does_not_overwrite_or_deliver_stale_model(pg,monkeypatch):
    app1=child(monkeypatch);app2=child(monkeypatch)
    async def exercise():
        headers={'Authorization':'Bearer '+TOKEN}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app1),base_url='http://lab',headers=headers) as a, httpx.AsyncClient(transport=httpx.ASGITransport(app=app2),base_url='http://lab',headers=headers) as b:
            c=(await a.post(table.ROOT,json={'name':'Concorrência'})).json()['campaign'];url=table.ROOT+'/'+c['id']
            await a.post(url+'/characters',json={'name':'Iara'})
            started=asyncio.Event();resume=asyncio.Event()
            async def actor(*args,**kw):
                started.set();await resume.wait();return [('dialogue','Eu escuto o sino.')]
            monkeypatch.setattr(table,'realize_table_actor',actor)
            request=asyncio.create_task(a.post(url+'/turn',json={'text':'O sino tocou.','request_id':str(uuid4()),'auto':True,'remote_processing_allowed':True}))
            await started.wait()
            duplicate=await b.post(url+'/turn',json={'text':'Nova rodada.','request_id':str(uuid4())})
            assert duplicate.status_code==409
            await b.put(url+'/world',json={'tone':'Sereno'})
            resume.set();result=await request
            assert result.status_code==409
            view=(await b.get(url)).json()['campaign']
            assert [r['text'] for r in view['transcript']]==['O sino tocou.']
            assert view['world']['tone']=='Sereno'
    asyncio.run(exercise())


def test_full_export_return_with_new_writes_and_receipts_never_rearmed(pg,tmp_path):
    journal,receipts,*_=sources(tmp_path)
    import_snapshots(pg,journal,receipts,NS,check=False)
    pg.table_write(0,{})
    pg.reserve(NS,[K(30)]);pg.settle(NS,[K(30)],'accepted')
    state=full_state(pg,NS)
    # Fresh schema emulates a different host without changing the lab adapter.
    with pg.connect(write=True) as db:
        for schema in ('amora_continuity','amora_rpg_table_v1','amora_cleanup_v1'):
            db.execute(f'DROP SCHEMA {schema} CASCADE')
    pg.migrate()
    assert restore_state(pg,state,NS,check=True)=='checked'
    assert full_state(pg,NS)['table_revision']==0
    assert restore_state(pg,state,NS,check=False)=='restored'
    assert restore_state(pg,state,NS,check=False)=='already_applied'
    assert full_state(pg,NS)==state
    pg.reserve(NS,[K(31)]);pg.settle(NS,[K(31)],'uncertain')
    latest=full_state(pg,NS)
    j,r,t=[tmp_path/x for x in ('return.sqlite','return-receipts.sqlite','return-table.sqlite')]
    restore_sqlite(latest,j,r,t)
    assert sqlite_snapshot(j,r)['receipts']==latest['receipts']
    from amora.continuity.table_persistence import SQLiteTableReturn
    assert SQLiteTableReturn(t).table_read()[1]==latest['table']
    # Existing immutable pair is not a target for a return.
    with pytest.raises(FileExistsError):restore_sqlite(latest,j,r,t)
    assert pg.reserve(NS,[K(30),K(31)])==[]


def test_schema_version_flags_and_endpoint_fail_closed(pg,monkeypatch):
    with pytest.raises(ValueError):PersistenceLab('postgresql://external/amora')
    monkeypatch.setenv('AMORA_MODE','local');monkeypatch.setenv('AMORA_RPG_PILOT_TABLE_CHILD','1')
    monkeypatch.delenv('AMORA_RPG_TABLE_POSTGRES_LAB',raising=False)
    monkeypatch.setenv('AMORA_CONTINUITY_JOURNAL_ENDPOINT','invalid ignored when flag off')
    app=FastAPI();table.register_rpg_table(app,object())
    assert not app.state.rpg_table.durable
    with pg.connect(write=True) as db:db.execute('INSERT INTO amora_cleanup_v1.schema_version VALUES (2)')
    with pytest.raises(ValueError,match='SCHEMA_UNSUPPORTED'):pg.migrate()


def test_real_node_core_pg_path_crash_windows_and_restart(pg):
    """Real worker cleanup -> HTTP -> FastAPI -> PG. Discord is a fake callback."""
    import socket
    import subprocess
    import threading
    import time
    import uvicorn
    app=FastAPI();register_receipt_routes(app,pg,token=TOKEN,namespace=NS)
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen()
    port=listener.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off'))
    thread=threading.Thread(target=lambda:server.run(sockets=[listener]),daemon=True);thread.start()
    for _ in range(200):
        if server.started:break
        time.sleep(.01)
    assert server.started
    script=r'''
import assert from 'node:assert/strict';
import {CoreCleanupReceipts} from './workers/discord/cleanup-core-receipts.mjs';
import {DiscordCleanup} from './workers/discord/cleanup.mjs';
const url=process.argv[1],token=process.argv[2],namespace=process.argv[3];
const APP='111111111111111111',CH='222222222222222222';
const id=n=>String(333333333333333330n+BigInt(n));
const journal=(fetchImpl=fetch)=>new CoreCleanupReceipts({baseUrl:url,token,namespace,account:'synthetic',fetchImpl});
const cleanup=j=>new DiscordCleanup({journal:j,report:()=>{},rest:{},ownerId:'synthetic',live:()=>true});
let destroys=0;
const j=journal();
await cleanup(j).remove(async()=>{destroys++;},APP,CH,[id(1)],false);
assert.equal(await journal().get(APP,CH,id(1)),'accepted');
await assert.rejects(cleanup(journal()).remove(async()=>{destroys++;},APP,CH,[id(1)],false),/ALREADY_RECORDED/);
// Crash after reservation, before the destructive request.
await j.reserve(APP,CH,[id(2)]);
await assert.rejects(cleanup(journal()).remove(async()=>{destroys++;},APP,CH,[id(2)],false),/ALREADY_RECORDED/);
assert.equal(await cleanup(journal()).isCleanupDelete(APP,CH,id(2)),true);
// Request may have reached Discord. Never resubmit after lost confirmation.
await assert.rejects(cleanup(j).remove(async()=>{destroys++;throw Object.assign(new Error('lost'),{code:'TIMEOUT'});},APP,CH,[id(3)],false));
assert.equal(await journal().get(APP,CH,id(3)),'uncertain');
// Request succeeded, Core settlement was not reached.
const before=journal(async(u,o)=>{if(u.endsWith('/settle'))throw new Error('lost');return fetch(u,o);});
await assert.rejects(cleanup(before).remove(async()=>{destroys++;},APP,CH,[id(4)],false),/OUTCOME_UNCERTAIN/);
assert.equal(await journal().get(APP,CH,id(4)),'armed');
// Core committed settlement, but the response was lost to the worker.
const after=journal(async(u,o)=>{const r=await fetch(u,o);if(u.endsWith('/settle'))throw new Error('lost after commit');return r;});
await assert.rejects(cleanup(after).remove(async()=>{destroys++;},APP,CH,[id(5)],false),/OUTCOME_UNCERTAIN/);
assert.equal(await journal().get(APP,CH,id(5)),'accepted');
for(const n of [3,4,5])await assert.rejects(cleanup(journal()).remove(async()=>{destroys++;},APP,CH,[id(n)],false),/ALREADY_RECORDED/);
assert.equal(destroys,4);
// Definitive denial permits a new attempt; ambiguous outcomes above do not.
await assert.rejects(cleanup(j).remove(async()=>{throw Object.assign(new Error('rate'),{status:429});},APP,CH,[id(6)],false));
assert.equal(await j.get(APP,CH,id(6)),null);
await cleanup(j).remove(async()=>{destroys++;},APP,CH,[id(6)],false);
// Batch overlaps reserve all-or-nothing via separate HTTP requests.
const overlap=await Promise.all([j.reserve(APP,CH,[id(7),id(8)]),journal().reserve(APP,CH,[id(8),id(9)])]);
assert.equal(overlap.filter(r=>r.length).length,1);
console.log('PASS real Node/Core/PostgreSQL; synthetic Discord; crash windows=5; overlapping batch');
'''
    try:
        result=subprocess.run(['node','--input-type=module','-e',script,f'http://127.0.0.1:{port}',TOKEN,NS],
                              cwd=Path(__file__).resolve().parents[1],env={'PATH':os.environ['PATH']},capture_output=True,text=True,timeout=30)
        assert result.returncode==0,result.stdout+result.stderr
        assert 'PASS real Node/Core/PostgreSQL' in result.stdout
    finally:
        server.should_exit=True;thread.join(timeout=10);listener.close()
    assert not thread.is_alive()


def test_standalone_core_process_restart_full_table_and_growth(pg,monkeypatch,tmp_path):
    """No Altare supervisor. Actual loopback service restart, synthetic requests."""
    import socket
    import subprocess
    import time
    script=tmp_path/'synthetic_core.py'
    script.write_text('''from fastapi import FastAPI, Request
from amora.continuity.table import register_rpg_table
app=FastAPI()
register_rpg_table(app,object())
@app.middleware("http")
async def auth(request:Request,next_handler):
    if request.headers.get("authorization")=="Bearer synthetic-owner-only-credential":
        request.state.security_role="admin"
    return await next_handler(request)
''')
    def start():
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        env={'PATH':os.environ['PATH'],'HOME':str(tmp_path),'PYTHONPATH':str(Path(__file__).resolve().parents[1]/'core'),
             'AMORA_MODE':'local','AMORA_RPG_PILOT_TABLE_CHILD':'1','AMORA_RPG_TABLE_POSTGRES_LAB':'1',
             'AMORA_CONTINUITY_JOURNAL_ENDPOINT':ENDPOINT}
        proc=subprocess.Popen([os.sys.executable,'-m','uvicorn','synthetic_core:app','--app-dir',str(tmp_path),
                               '--host','127.0.0.1','--port',str(port),'--no-access-log','--log-level','error'],env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        client=httpx.Client(base_url=f'http://127.0.0.1:{port}',headers={'Authorization':'Bearer synthetic-owner-only-credential'},timeout=5,trust_env=False)
        for _ in range(250):
            try:
                if client.get(table.ROOT).status_code==200:return proc,client
            except httpx.RequestError:pass
            if proc.poll() is not None:
                raise AssertionError(proc.communicate()[1].decode())
            time.sleep(.02)
        proc.kill();proc.wait();raise AssertionError('synthetic Core startup timed out')
    proc,client=start()
    try:
        c=client.post(table.ROOT,json={'name':'Mesa reiniciável','world_preset':'cidade'}).json()['campaign']
        url=table.ROOT+'/'+c['id']
        actor=next(a for a in c['characters'] if a['template']=='king')
        first={'text':'Eu guardo a carta.','speaker_id':actor['id'],'kind':'action','request_id':str(uuid4())}
        response=client.post(url+'/turn',json=first);assert response.status_code==200,response.text
        saved=response.json()
        with pg.connect() as db:
            initial=db.execute("SELECT pg_total_relation_size('amora_rpg_table_v1.state')").fetchone()[0]
        for i in range(20):
            r=client.post(url+'/turn',json={'text':f'O relógio marca o passo {i}.','request_id':str(uuid4())})
            assert r.status_code==200,r.text
        previous=client.get(url).json()
        full=full_state(pg,NS)
        with pg.connect() as db:
            grown=db.execute("SELECT pg_total_relation_size('amora_rpg_table_v1.state')").fetchone()[0]
        assert grown>=initial
        print('TABLE_GROWTH',json.dumps({'turns':21,'initial_relation_bytes':initial,'final_relation_bytes':grown,'private_payload_bytes':len(canonical(full['table']).encode())}))
    finally:
        client.close();proc.terminate();proc.wait(timeout=10)
    # Import the full state into a fresh target before starting another Core.
    with pg.connect(write=True) as db:
        for schema in ('amora_continuity','amora_rpg_table_v1','amora_cleanup_v1'):
            db.execute(f'DROP SCHEMA {schema} CASCADE')
    pg.migrate();assert restore_state(pg,full,NS,check=False)=='restored'
    proc,client=start()
    try:
        assert client.get(url).json()==previous
        replay=client.post(url+'/turn',json=first)
        assert replay.status_code==200 and replay.json()['campaign']==previous['campaign']
        r=client.post(url+'/turn',json={'text':'A manhã continua.','request_id':str(uuid4())})
        assert r.status_code==200 and len(r.json()['campaign']['transcript'])==22
        assert len(client.get(url+'/export').json()['transcript'])==22
    finally:
        client.close();proc.terminate();proc.wait(timeout=10)


def test_full_core_receipt_role_has_no_memory_pilot_or_worker_access(pg,monkeypatch,tmp_path):
    from test_continuity_local import open_core, ADMIN
    monkeypatch.setenv('AMORA_HOME',str(tmp_path))
    monkeypatch.setenv('AMORA_SECRET_LOCAL_API_TOKEN',ADMIN['Authorization'][7:])
    monkeypatch.setenv('AMORA_MODE','local')
    monkeypatch.setenv('AMORA_CLEANUP_POSTGRES_LAB','1')
    monkeypatch.setenv('AMORA_CONTINUITY_JOURNAL_ENDPOINT',ENDPOINT)
    monkeypatch.setenv('AMORA_CLEANUP_INTERNAL_TOKEN',TOKEN)
    monkeypatch.setenv('AMORA_CLEANUP_NAMESPACE',NS)
    core,client=open_core()
    try:
        headers={'Authorization':'Bearer '+TOKEN}
        root='/v1/internal/cleanup/'+NS
        assert client.post(root+'/reserve',json={'keys':[K(80)]},headers=headers).status_code==200
        assert client.post('/v1/internal/cleanup/'+'b'*64+'/reserve',json={'keys':[K(81)]},headers=headers).status_code==403
        for path in ('/v1/memory','/v1/state','/v1/table/campaigns','/v1/continuity/campaigns','/v1/messaging/worker/outbound','/v1/operator/rpg-pilot/v1/table/campaigns'):
            assert client.get(path,headers=headers).status_code==403
        # Admin and messaging credentials do not substitute for the receipt token.
        assert client.post(root+'/reserve',json={'keys':[K(81)]},headers=ADMIN).status_code==403
    finally:
        client.close();core.close()


def test_receipt_capacity_and_measured_growth(pg):
    with pg.connect() as db:
        before=db.execute("SELECT pg_total_relation_size('amora_cleanup_v1.receipt')").fetchone()[0]
    for batch in range(10):
        keys=[K(1000+batch*100+i) for i in range(100)]
        assert pg.reserve(NS,keys)==keys
    with pg.connect() as db:
        after=db.execute("SELECT pg_total_relation_size('amora_cleanup_v1.receipt')").fetchone()[0]
    assert after>=before
    print('RECEIPT_GROWTH',json.dumps({'rows':1000,'initial_relation_bytes':before,'final_relation_bytes':after}))
    with pytest.raises(ValueError):pg.reserve(NS,[K(1)]*2)
    with pytest.raises(ValueError):pg.reserve(NS,[K(i) for i in range(101)])
    with pg.connect(write=True) as db:
        db.execute('DELETE FROM amora_cleanup_v1.receipt WHERE namespace=?',(NS,))
        db.execute("INSERT INTO amora_cleanup_v1.receipt SELECT ?,md5(i::text)||md5(i::text),'armed' FROM generate_series(1,100000) AS i",(NS,))
    with pytest.raises(ValueError,match='RECEIPT_CAPACITY'):pg.reserve(NS,[K(999999)])
    assert pg.lookup(NS,[K(999999)])[K(999999)] is None


def test_table_and_journal_migrations_are_atomic_and_idempotent(pg):
    pg.migrate();pg.migrate()
    with pg.connect() as db:
        assert [r[0] for r in db.execute('SELECT version FROM amora_rpg_table_v1.schema_version')]==[1]
        assert [r[0] for r in db.execute('SELECT version FROM amora_cleanup_v1.schema_version')]==[1]
    old,payload=pg.table_read()
    pg.table_write(old,{})
    with pytest.raises(PersistenceConflict):pg.table_write(old,{'stale':{}})
    assert pg.table_read()==(old+1,{})


def test_return_sqlite_resumes_full_table_with_new_writes_without_pg_fallback(pg,monkeypatch,tmp_path):
    client=TestClient(child(monkeypatch))
    c=send(client,'POST',table.ROOT,{'name':'Volta sintética','world_preset':'cidade'})['campaign']
    url=table.ROOT+'/'+c['id'];first={'text':'O vento mudou.','request_id':str(uuid4())}
    original=send(client,'POST',url+'/turn',first)
    pg.reserve(NS,[K(90)]);pg.settle(NS,[K(90)],'accepted')
    j,r,t=[tmp_path/name for name in ('journal-return.sqlite','receipt-return.sqlite','table-return.sqlite')]
    restore_sqlite(full_state(pg,NS),j,r,t)
    monkeypatch.delenv('AMORA_RPG_TABLE_POSTGRES_LAB')
    monkeypatch.setenv('AMORA_RPG_TABLE_SQLITE_RETURN_V1','1')
    monkeypatch.setenv('AMORA_RPG_TABLE_RETURN_PATH',str(t))
    monkeypatch.setenv('AMORA_CONTINUITY_JOURNAL_ENDPOINT','invalid, must not contact PG')
    app=FastAPI();table.register_rpg_table(app,object())
    @app.middleware('http')
    async def auth(request:Request,next_handler):
        request.state.security_role='admin'
        return await next_handler(request)
    returned=TestClient(app)
    assert send(returned,'POST',url+'/turn',first)==original
    next_turn={'text':'A porta abriu.','request_id':str(uuid4())}
    assert len(send(returned,'POST',url+'/turn',next_turn)['campaign']['transcript'])==2
    # A fresh Core-side table reopens the explicit return SQLite database.
    second=table.Table(object())
    async def inspect():
        async with second.lock:
            assert len(second.campaigns[c['id']].archive.rows)==2
    asyncio.run(inspect())
    # Original receipt scope hashes and accepted status remain available to old worker.
    with sqlite3.connect(r) as db:
        assert db.execute('SELECT state FROM cleanup_receipt_v1 WHERE scope_hash=?',(K(90),)).fetchone()[0]=='accepted'


def test_receipt_scope_export_cannot_be_rebound(pg):
    exported=full_state(pg,NS)
    with pytest.raises(ValueError,match='EXPORT_VERSION'):
        restore_state(pg,exported,'b'*64,check=False)


def test_pilot_recovery_is_still_owner_only_and_route_bounded(pg,monkeypatch,lab):
    # Reuse the real gateway fixture; don't relax its external operator checks.
    from test_rpg_table_contract import ROOT as GATEWAY_ROOT, _create
    url=_create(lab,'Mesa do dono')
    path=url+'/turns/'+str(uuid4())+'/abandon'
    assert lab.untrusted('POST',path,json={}).status_code==403
    assert lab.owner('GET',url)['campaign']['name']=='Mesa do dono'
    assert not __import__('amora.continuity.pilot_gateway',fromlist=['pilot_path_allowed']).pilot_path_allowed('POST',path.replace('/v1/operator/rpg-pilot','')+'/extra')

# The fixture exercises cloud operator credentials -> loopback admin, not an auth stub.
from test_rpg_table_contract import lab  # noqa: E402,F401


def test_operator_cli_check_import_export_and_explicit_return(pg,tmp_path):
    import stat
    import subprocess
    journal,receipts,*_=sources(tmp_path)
    tool=Path(__file__).resolve().parents[1]/'tools/ops/amora_rpg_persistence_lab.py'
    def cli(operation,*args):
        result=subprocess.run([os.sys.executable,str(tool),operation,'--namespace',NS,*args],
            env={'PATH':os.environ['PATH'],'PYTHONPATH':str(tool.parents[2]/'core')},capture_output=True,text=True,timeout=15)
        assert result.returncode==0,result.stderr
        return result.stdout
    common=['--endpoint',ENDPOINT,'--journal',str(journal),'--receipts',str(receipts)]
    assert json.loads(cli('check',*common))['state']=='checked'
    assert json.loads(cli('import',*common))['state']=='imported'
    assert json.loads(cli('import',*common))['state']=='already_applied'
    file=tmp_path/'private-full-state.json'
    cli('export','--endpoint',ENDPOINT,'--file',str(file))
    assert stat.S_IMODE(file.stat().st_mode)==0o600
    out_j,out_r,out_t=[tmp_path/name for name in ('cli-journal.sqlite','cli-receipts.sqlite','cli-table.sqlite')]
    cli('return-sqlite','--file',str(file),'--journal',str(out_j),'--receipts',str(out_r),'--table',str(out_t))
    assert sqlite_snapshot(out_j,out_r)==sqlite_snapshot(journal,receipts)
