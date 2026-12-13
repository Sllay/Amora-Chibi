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
