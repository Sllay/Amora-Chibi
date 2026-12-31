import { createHash } from 'node:crypto';
import { createReadStream, constants, closeSync, fsyncSync, linkSync, lstatSync, openSync, unlinkSync } from 'node:fs';
import { dirname, isAbsolute, relative, sep } from 'node:path';
import { createRequire } from 'node:module';
import { randomUUID } from 'node:crypto';

const require = createRequire(import.meta.url);

// Operator-only switch in the same private persistent directory as the existing
// ledger. When explicitly configured, fail closed on any export error.
export function installCleanupDrain(worker, enabled, report, ledgerPath) {
  if (!enabled) return () => {};
  if (typeof ledgerPath !== 'string' || !isAbsolute(ledgerPath)
      || !relative('/data', ledgerPath) || !relative('/data', ledgerPath).split(sep).every(x => x && x !== '..')) {
    throw new Error('CLEANUP_DRAIN_PRIVATE_LEDGER_REQUIRED');
  }
  const marker = ledgerPath + '.cutover-request';
  const output = ledgerPath + '.cutover.sqlite3';
  const source = worker.cleanup.journal;
  if (source?.path !== ledgerPath) throw new Error("CLEANUP_DRAIN_SQLITE_SOURCE_REQUIRED");
  let attempted = false;
  let announced = false;
  const check = async () => {
    if (attempted) return;
    let st;
    try { st = lstatSync(marker); }
    catch (error) {
      if (error?.code === 'ENOENT') return;
      worker.cleanup.startDrain();
      attempted = true;
      report('CLEANUP_CUTOVER_MARKER_FAILED');
      return;
    }
    worker.cleanup.startDrain();
    if (!announced) {
      announced = true;
      report('CLEANUP_CUTOVER_ADMISSION_CLOSED');
    }
    if (!st.isFile() || st.size !== 0) {
      attempted = true;
      report('CLEANUP_CUTOVER_MARKER_INVALID');
      return;
    }
    if (!worker.cleanup.drained || !worker.ready || !/^\d{17,20}$/.test(worker.applicationId ?? '')) return;
    attempted = true;
    try {
      const binding = createHash('sha256').update(JSON.stringify([
        'amora-discord-cleanup-v1', worker.applicationId, worker.accountScope,
      ])).digest('hex');
      const sha256 = await exportDrainedLedger(worker.cleanup, source, output);
      report('CLEANUP_CUTOVER_EXPORTED', `namespace=${binding} sha256=${sha256}`);
    } catch {
      report('CLEANUP_CUTOVER_EXPORT_FAILED');
    }
  };
  void check();
  const interval = setInterval(check, 500);
  interval.unref();
  return () => clearInterval(interval);
}

export async function exportDrainedLedger(cleanup, source, output) {
  if (!cleanup.drained || !source || source !== cleanup.journal) throw new Error('CLEANUP_NOT_DRAINED');
  const { DatabaseSync, backup } = require('node:sqlite');
  const tmp = `${output}.${randomUUID()}.tmp`;
  const fd = openSync(tmp, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600);
  closeSync(fd);
  try {
    await backup(source.open(), tmp);
    const db = new DatabaseSync(tmp, { readOnly: true });
    try {
      db.exec('PRAGMA trusted_schema=OFF');
      if (db.prepare('PRAGMA integrity_check').get().integrity_check !== 'ok') throw new Error('CLEANUP_SNAPSHOT_CORRUPT');
      db.prepare('SELECT scope_hash, state FROM cleanup_receipt_v1 LIMIT 0').all();
    } finally { db.close(); }
    const digest = createHash('sha256');
    for await (const bytes of createReadStream(tmp)) digest.update(bytes);
    const file = openSync(tmp, constants.O_RDONLY);
    try { fsyncSync(file); } finally { closeSync(file); }
    linkSync(tmp, output);
    const folder = openSync(dirname(output), constants.O_RDONLY);
    try { fsyncSync(folder); } finally { closeSync(folder); }
    return digest.digest('hex');
  } finally {
    unlinkSync(tmp);
  }
}
