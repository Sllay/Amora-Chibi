// This journal belongs to the Discord worker, not to conversation memory.
import { createHash } from 'node:crypto';
import { closeSync, constants, lstatSync, openSync } from 'node:fs';
import { createRequire } from 'node:module';
import { isAbsolute } from 'node:path';

const require = createRequire(import.meta.url);
const MAX_KEYS = 100_000;
const scopeKey = (application, account, channel, id) => createHash('sha256')
  .update(JSON.stringify([application, account, channel, id])).digest('hex');

const schema = `CREATE TABLE cleanup_receipt_v1 (
  scope_hash TEXT PRIMARY KEY NOT NULL CHECK(length(scope_hash)=64),
  state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain'))
) WITHOUT ROWID;`;

function validatePath(path) {
  if (typeof path !== 'string' || !isAbsolute(path)) throw new Error('CLEANUP_JOURNAL_PATH_REQUIRED');
}

// One-time operator action, never invoked by the worker or at deployment.
// Refuse existing files rather than replacing evidence or granting access.
export function initializeCleanupReceipts(path) {
  validatePath(path);
  const { DatabaseSync } = require('node:sqlite');
  closeSync(openSync(path, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600));
  const db = new DatabaseSync(path);
  try {
    db.exec('PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL;');
    db.exec(schema);
  } finally {
    db.close();
  }
}

export class CleanupReceipts {
  constructor(path, account) {
    this.path = path;
    this.account = account;
    this.db = null;
  }

  open() {
    if (this.db) return this.db;
    validatePath(this.path);
    // Lost or empty journals are not replacements for the last known journal.
    const info = lstatSync(this.path);
    if (!info.isFile() || (info.mode & 0o077)) throw new Error('CLEANUP_JOURNAL_UNSAFE_FILE');
    // Load lazily: an unconfigured worker has no journal or SQLite dependency at startup.
    const { DatabaseSync } = require('node:sqlite');
    const db = new DatabaseSync(this.path);
    try {
      db.exec('PRAGMA busy_timeout=500; PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL;');
      const registered = db.prepare("SELECT 1 AS present FROM sqlite_schema WHERE type='table' AND name='cleanup_receipt_v1'").get();
      if (!registered) throw new Error('CLEANUP_JOURNAL_UNINITIALIZED');
      // Also check the existing columns before allowing Gateway processing.
      db.prepare('SELECT scope_hash, state FROM cleanup_receipt_v1 LIMIT 0').all();
      this.db = db;
      return db;
    } catch (error) {
      db.close();
      throw error;
    }
  }

  transaction(write) {
    const db = this.open();
    db.exec('BEGIN IMMEDIATE');
    try {
      const result = write(db);
      db.exec('COMMIT');
      return result;
    } catch (error) {
      try { db.exec('ROLLBACK'); } catch { /* Keep the original failure. */ }
      throw error;
    }
  }

  reserve(application, channel, ids) {
    const keys = new Set(ids.map(id => scopeKey(application, this.account, channel, id)));
    return this.transaction(db => {
      const find = db.prepare('SELECT 1 AS present FROM cleanup_receipt_v1 WHERE scope_hash=?');
      const newKeys = [...keys].filter(key => !find.get(key));
      if (!newKeys.length || newKeys.length !== ids.length) return [];
      const { count } = db.prepare('SELECT COUNT(*) AS count FROM cleanup_receipt_v1').get();
      if (count + newKeys.length > MAX_KEYS) throw new Error('RECEIPT_CAPACITY');
      const insert = db.prepare("INSERT INTO cleanup_receipt_v1(scope_hash,state) VALUES (?,'armed')");
      for (const key of newKeys) insert.run(key);
      return ids;
    });
  }

  settle(application, channel, ids, state) {
    this.transaction(db => {
      const statement = state === null
        ? db.prepare("DELETE FROM cleanup_receipt_v1 WHERE scope_hash=? AND state='armed'")
        : db.prepare("UPDATE cleanup_receipt_v1 SET state=? WHERE scope_hash=? AND state='armed'");
      for (const id of ids) {
        const key = scopeKey(application, this.account, channel, id);
        if (state === null) statement.run(key);
        else statement.run(state, key);
      }
    });
  }

  get(application, channel, id) {
    return this.getMany(application, channel, [id]).get(id);
  }

  getMany(application, channel, ids) {
    if (!Array.isArray(ids) || ids.length > 100 || new Set(ids).size !== ids.length) {
      throw new Error('CLEANUP_LOOKUP_BATCH_LIMIT');
    }
    if (!ids.length) return new Map();
    const keys = ids.map(id => scopeKey(application, this.account, channel, id));
    const rows = this.open().prepare(
      `SELECT scope_hash,state FROM cleanup_receipt_v1 WHERE scope_hash IN (${keys.map(() => '?').join(',')})`,
    ).all(...keys);
    const found = new Map(rows.map(row => [row.scope_hash, row.state]));
    return new Map(ids.map((id, i) => [id, found.get(keys[i]) ?? null]));
  }

  close() {
    if (this.db) this.db.close();
    this.db = null;
  }
}
