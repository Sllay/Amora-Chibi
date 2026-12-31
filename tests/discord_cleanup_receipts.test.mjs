import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { CleanupReceipts, initializeCleanupReceipts } from '../workers/discord/cleanup-receipts.mjs';

const moduleUrl = new URL('../workers/discord/cleanup-receipts.mjs', import.meta.url).href;
const APP = '111111111111111111', CH = '222222222222222222', ID = '333333333333333333';

function fixture(t) {
  const dir = mkdtempSync(join(tmpdir(), 'amora-cleanup-journal-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

test('armed and accepted receipts survive a real Node process kill; journal contains hashes only', async t => {
  const dir = fixture(t), path = join(dir, 'receipts.sqlite'), otherId = '444444444444444444';
  initializeCleanupReceipts(path);
  const child = spawn(process.execPath, ['--input-type=module', '-e', `
    import {CleanupReceipts} from ${JSON.stringify(moduleUrl)};
    const journal = new CleanupReceipts(process.argv[1], 'primary');
    journal.reserve(${JSON.stringify(APP)}, ${JSON.stringify(CH)}, ${JSON.stringify([ID, otherId])});
    journal.settle(${JSON.stringify(APP)}, ${JSON.stringify(CH)}, ${JSON.stringify([otherId])}, 'accepted');
    console.log('committed');
    setInterval(() => {}, 1000);
  `, path], { stdio: ['ignore', 'pipe', 'pipe'] });
  t.after(() => { if (child.exitCode === null && child.signalCode === null) child.kill('SIGKILL'); });
  const winner = await Promise.race([
    once(child.stdout, 'data').then(([buf]) => String(buf)),
    once(child, 'exit').then(() => 'exited without committing'),
  ]);
  assert.match(winner, /committed/);
  const exit = once(child, 'exit');
  child.kill('SIGKILL');
  assert.equal((await exit)[1], 'SIGKILL');
  const replacement = new CleanupReceipts(path, 'primary');
  t.after(() => replacement.close());
  assert.equal(replacement.get(APP, CH, ID), 'armed');
  assert.equal(replacement.get(APP, CH, otherId), 'accepted');
  assert.equal(replacement.get(APP, '555555555555555555', ID), null);
  const onDisk = readFileSync(path);
  for (const value of [APP, CH, ID, otherId, 'primary']) assert.equal(onDisk.includes(value), false);
});

test('rejects an overlapping batch atomically; alternate scopes stay independent', t => {
  const dir = fixture(t), path = join(dir, 'journal.sqlite'), fresh = '555555555555555555';
  initializeCleanupReceipts(path);
  const a = new CleanupReceipts(path, 'primary'), b = new CleanupReceipts(path, 'primary');
  t.after(() => { a.close(); b.close(); });
  assert.deepEqual(a.reserve(APP, CH, [ID]), [ID]);
  assert.deepEqual(b.reserve(APP, CH, [fresh, ID]), []);
  assert.equal(a.get(APP, CH, fresh), null);
  a.settle(APP, CH, [ID], null);
  assert.deepEqual(b.reserve(APP, CH, [fresh, ID]), [fresh, ID]);
  b.settle(APP, CH, [fresh, ID], 'uncertain');
  assert.equal(a.get(APP, CH, fresh), 'uncertain');
  assert.equal(a.get(APP, '666666666666666666', fresh), null);
});

test('rejects unsafe file mode, symlink, and relative path', t => {
  const dir = fixture(t), publicFile = join(dir, 'wide.sqlite'), alias = join(dir, 'alias.sqlite');
  writeFileSync(publicFile, '', { mode: 0o644 });
  symlinkSync(publicFile, alias);
  assert.throws(() => new CleanupReceipts(publicFile, 'primary').get(APP, CH, ID), /UNSAFE_FILE/);
  assert.throws(() => new CleanupReceipts(alias, 'primary').get(APP, CH, ID), /UNSAFE_FILE/);
  assert.throws(() => new CleanupReceipts('ephemeral.sqlite', 'primary').get(APP, CH, ID), /PATH_REQUIRED/);
});

test('explicit initialization never replaces existing receipts', t => {
  const path = join(fixture(t), 'journal.sqlite');
  initializeCleanupReceipts(path);
  const journal = new CleanupReceipts(path, 'primary');
  t.after(() => journal.close());
  journal.reserve(APP, CH, [ID]);
  assert.throws(() => initializeCleanupReceipts(path), { code: 'EEXIST' });
  journal.close();
  assert.equal(journal.get(APP, CH, ID), 'armed');
});

test('SQLite bulk lookup uses one parameterized SELECT for 20 IDs', t => {
  const path=join(fixture(t),'bulk.sqlite');initializeCleanupReceipts(path);
  const journal=new CleanupReceipts(path,'primary');t.after(()=>journal.close());
  const ids=Array.from({length:20},(_,i)=>String(444444444444444440n+BigInt(i)));
  journal.reserve(APP,CH,ids.slice(0,3));journal.settle(APP,CH,[ids[1]],'accepted');journal.settle(APP,CH,[ids[2]],'uncertain');
  const db=journal.open(),prepare=db.prepare.bind(db);let selects=0;
  db.prepare=sql=>{
    selects++;assert.match(sql,/scope_hash IN \(\?(,\?){19}\)/);
    for(const id of ids)assert.equal(sql.includes(id),false);
    return prepare(sql);
  };
  const result=journal.getMany(APP,CH,ids);
  assert.equal(selects,1);
  assert.deepEqual(ids.map(id=>result.get(id)),['armed','accepted','uncertain',...Array(17).fill(null)]);
});
