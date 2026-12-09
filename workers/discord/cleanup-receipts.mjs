// This journal belongs to the Discord worker, not to conversation memory.
import { createHash } from 'node:crypto';
import { closeSync, constants, lstatSync, openSync } from 'node:fs';
import { createRequire } from 'node:module';
import { isAbsolute } from 'node:path';

const require = createRequire(import.meta.url);
const MAX_KEYS = 100_000;
const scopeKey = (application, account, channel, id) => createHash('sha256')
  .update(JSON.stringify([application, account, channel, id])).digest('hex');

export class CleanupReceipts {
  constructor(path, account) {
    this.path = path;
    this.account = account;
    this.db = null;
  }

  open() {
    if (this.db) return this.db;
    if (typeof this.path !== 'string' || !isAbsolute(this.path)) throw new Error('CLEANUP_JOURNAL_PATH_REQUIRED');
    // Seed the file without following symlinks and with no group/world access.
    try {
      closeSync(openSync(this.path, constants.O_WRONLY | constants.O_CREAT | constants.O_EXCL | constants.O_NOFOLLOW, 0o600));
    } catch (error) {
      if (error?.code !== 'EEXIST') throw error;
    }
    const info = lstatSync(this.path);
    if (!info.isFile() || (info.mode & 0o077)) throw new Error('CLEANUP_JOURNAL_UNSAFE_FILE');
    // Load lazily: an unconfigured worker has no journal or SQLite dependency at startup.
    const { DatabaseSync } = require('node:sqlite');
    const db = new DatabaseSync(this.path);
    try {
      db.exec('PRAGMA busy_timeout=500; PRAGMA trusted_schema=OFF; PRAGMA synchronous=FULL;');
      db.exec(`CREATE TABLE IF NOT EXISTS cleanup_receipt_v1 (
        scope_hash TEXT PRIMARY KEY NOT NULL CHECK(length(scope_hash)=64),
        state TEXT NOT NULL CHECK(state IN ('armed','accepted','uncertain'))
      ) WITHOUT ROWID;`);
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
    return this.open().prepare('SELECT state FROM cleanup_receipt_v1 WHERE scope_hash=?')
      .get(scopeKey(application, this.account, channel, id))?.state ?? null;
  }

  close() {
    if (this.db) this.db.close();
    this.db = null;
  }
}
