import assert from 'node:assert/strict';
import test from 'node:test';
import { CoreCleanupReceipts, configuredCoreReceipts } from '../workers/discord/cleanup-core-receipts.mjs';
import { DiscordCleanup } from '../workers/discord/cleanup.mjs';
const TOKEN='synthetic-only-service-token-'+'x'.repeat(40), NS='a'.repeat(64);
const APP='111111111111111111', CH='222222222222222222', ID='333333333333333333';
const client = fetchImpl => new CoreCleanupReceipts({baseUrl:'http://127.0.0.1:54321',token:TOKEN,namespace:NS,account:'synthetic',fetchImpl});

test('wire contains hashes only; reserve confirms the whole ordered batch',async()=>{
  const requests=[];
  const c=client(async(url,options)=>{
    const body=JSON.parse(options.body);requests.push(body);
    return Response.json(url.endsWith('reserve')?{keys:body.keys}:url.endsWith('settle')?{settled:true}:{states:{[body.keys[0]]:'accepted'}});
  });
  assert.deepEqual(await c.reserve(APP,CH,[ID]),[ID]);
  await c.settle(APP,CH,[ID],'accepted');assert.equal(await c.get(APP,CH,ID),'accepted');
  const wire=JSON.stringify(requests);
  for(const raw of [APP,CH,ID,'synthetic',TOKEN])assert.equal(wire.includes(raw),false);
});

test('wrong and partial replies fail closed without retry',async()=>{
  let calls=0;const c=client(async()=>{calls++;return Response.json({keys:['b'.repeat(64)]});});
  await assert.rejects(c.reserve(APP,CH,[ID]),/INVALID_RESPONSE/);assert.equal(calls,1);
  const malformed=client(async()=>Response.json({states:{}}));await assert.rejects(malformed.get(APP,CH,ID),/INVALID_RESPONSE/);
});

test('outage blocks destructive request and independent memory invalidation',async()=>{
  let posts=0,deletes=0;const journal=client(async()=>{posts++;throw new Error('injected');});
  const cleanup=new DiscordCleanup({journal,report:()=>{},rest:{},ownerId:'synthetic',live:()=>true});
  await assert.rejects(cleanup.remove(async()=>{deletes++;},APP,CH,[ID],false),/RECEIPT_UNAVAILABLE/);
  assert.equal(deletes,0);assert.equal(posts,1);assert.equal(await cleanup.isCleanupDelete(APP,CH,ID),true);
});

test('core rate limit is exposed and never retried by receipt client',async()=>{
  let calls=0;const c=client(async()=>{calls++;return new Response('',{status:429,headers:{'Retry-After':'7'}});});
  await assert.rejects(c.reserve(APP,CH,[ID]),e=>e.retryAfter==='7');assert.equal(calls,1);
});

test('remote selector is off by default and cannot fall back to a sqlite path',()=>{
  assert.equal(configuredCoreReceipts({},'synthetic'),null);
  assert.throws(()=>configuredCoreReceipts({AMORA_DISCORD_CLEANUP_CORE_V1:'1',AMORA_DISCORD_CLEANUP_RECEIPTS_PATH:'/tmp/unused'},'synthetic'),/MULTIPLE_BACKENDS/);
  assert.throws(()=>configuredCoreReceipts({AMORA_DISCORD_CLEANUP_CORE_V1:'1'},'synthetic'));
});

// The real Gateway handler must perform one lookup for an ordinary bulk event.
import { DiscordWorker } from '../workers/discord/worker.mjs';
const bulkIds = count => Array.from({length:count},(_,i)=>String(444444444444444440n+BigInt(i)));
function bulkWorker(journal) {
  const invalidated=[];
  const worker=new DiscordWorker({token:'synthetic-no-gateway',applicationId:APP,
    core:{invalidateSources:async data=>{invalidated.push(...data.items.map(item=>item.nativeMessageId));}},rest:{},
    cleanupReceiptsPath:null,imageGenerationConfig:{enabled:false}});
  worker.cleanup.journal=journal;
  return {worker,invalidated};
}

test('20 Gateway deletions use one lookup and invalidate only confirmed missing receipts',async()=>{
  let calls=0;const ids=bulkIds(20);
  const journal=client(async(url,options)=>{
    calls++;const {keys}=JSON.parse(options.body);
    return Response.json({states:Object.fromEntries(keys.map((k,i)=>[k,[null,'armed','accepted','uncertain'][i%4]]))});
  });
  const {worker,invalidated}=bulkWorker(journal);
  try {
    await worker.handleMessageBulkDelete({channel_id:CH,ids});
    assert.equal(calls,1);
    assert.deepEqual(invalidated,ids.filter((_,i)=>i%4===0));
    await worker.handleMessageBulkDelete({channel_id:CH,ids});
    assert.equal(calls,2); // re-delivery rechecks receipts; Core owns idempotence
  } finally {worker.stop();}
});

test('20 Gateway deletions fail closed on lookup outage with no retry or memory invalidation',async()=>{
  let calls=0;
  const {worker,invalidated}=bulkWorker(client(async()=>{calls++;return new Response('',{status:503});}));
  try {
    await worker.handleMessageBulkDelete({channel_id:CH,ids:bulkIds(20)});
    assert.equal(calls,1);assert.deepEqual(invalidated,[]);
  } finally {worker.stop();}
});

test('partial batch response never treats omitted states as missing receipts',async()=>{
  let calls=0;
  const {worker,invalidated}=bulkWorker(client(async(url,options)=>{
    calls++;const {keys}=JSON.parse(options.body);
    return Response.json({states:Object.fromEntries(keys.slice(0,-1).map(k=>[k,null]))});
  }));
  try {
    await worker.handleMessageBulkDelete({channel_id:CH,ids:bulkIds(20)});
    assert.equal(calls,1);assert.deepEqual(invalidated,[]);
  } finally {worker.stop();}
});

test('larger events serialize bounded lookups; late error blocks the whole event',async()=>{
  let calls=0,active=0,peak=0;
  const {worker,invalidated}=bulkWorker(client(async(url,options)=>{
    calls++;active++;peak=Math.max(peak,active);
    const {keys}=JSON.parse(options.body);assert.ok(keys.length<=100);
    await new Promise(resolve=>setTimeout(resolve,2));active--;
    if(calls===3)return new Response('',{status:503});
    return Response.json({states:Object.fromEntries(keys.map(k=>[k,null]))});
  }));
  try {
    await worker.handleMessageBulkDelete({channel_id:CH,ids:bulkIds(220)});
    assert.equal(calls,3);assert.equal(peak,1);assert.deepEqual(invalidated,[]);
  } finally {worker.stop();}
});

test('in-flight outcomes are awaited before bulk decisions without per-ID queries',async()=>{
  let calls=0,release;
  const ids=bulkIds(20);
  const {worker,invalidated}=bulkWorker(client(async(url,options)=>{
    calls++;const {keys}=JSON.parse(options.body);assert.equal(keys.length,18);
    return Response.json({states:Object.fromEntries(keys.map(k=>[k,null]))});
  }));
  const pending=new Promise(resolve=>{release=resolve;});
  worker.cleanup.inflight.set(`${APP}/${CH}/${ids[0]}`,pending);
  worker.cleanup.inflight.set(`${APP}/${CH}/${ids[1]}`,Promise.resolve(false));
  try {
    const event=worker.handleMessageBulkDelete({channel_id:CH,ids});
    await Promise.resolve();assert.equal(calls,0);assert.deepEqual(invalidated,[]);
    release(true);await event;
    assert.equal(calls,1);assert.deepEqual(invalidated,ids.slice(1));
  } finally {release(true);worker.stop();}
});

test('100 messages use one bounded invalidation and preserve revisions; 429 is surfaced, replay rechecks',async()=>{
  const ids=bulkIds(100);let lookups=0,batches=0,fail=true;
  const {worker}=bulkWorker(client(async(url,options)=>{
    lookups++;const {keys}=JSON.parse(options.body);
    return Response.json({states:Object.fromEntries(keys.map(k=>[k,null]))});
  }));
  worker.core.invalidateSources=async data=>{
    batches++;
    assert.deepEqual(data.items,ids.map(id=>({nativeMessageId:id,transportRevision:1})));
    if(fail)throw Object.assign(new Error('synthetic HTTP 429'),{status:429});
    return {status:'ok'};
  };
  try {
    await assert.rejects(worker.handleMessageBulkDelete({channel_id:CH,ids}),e=>e.status===429);
    assert.equal(batches,1);assert.equal(lookups,1); // no hidden retry
    fail=false;
    await worker.handleMessageBulkDelete({channel_id:CH,ids});
    assert.equal(batches,2);assert.equal(lookups,2);
  } finally {worker.stop();}
});

test('events larger than 100 serialize bounded invalidations after complete receipt lookup',async()=>{
  const ids=bulkIds(220);let lookups=0,active=0,peak=0;const sizes=[];
  const {worker}=bulkWorker(client(async(url,options)=>{
    lookups++;const {keys}=JSON.parse(options.body);
    return Response.json({states:Object.fromEntries(keys.map(k=>[k,null]))});
  }));
  worker.core.invalidateSources=async data=>{
    assert.equal(lookups,3);active++;peak=Math.max(peak,active);sizes.push(data.items.length);
    await new Promise(resolve=>setTimeout(resolve,1));active--;
  };
  try {
    await worker.handleMessageBulkDelete({channel_id:CH,ids});
    assert.deepEqual(sizes,[100,100,20]);assert.equal(peak,1);
  } finally {worker.stop();}
});
