// Opt-in Core journal. Worker holds only a scoped service credential, never a DSN.
import { createHash } from 'node:crypto';
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const key = (app, account, channel, id) => createHash('sha256')
  .update(JSON.stringify([app, account, channel, id])).digest('hex');

export class CoreCleanupReceipts {
  constructor({ baseUrl, token, namespace, account, fetchImpl = fetch }) {
    const url = new URL(baseUrl);
    if (url.username || url.password || url.search || url.hash
        || (url.protocol !== 'https:' && !(url.protocol === 'http:' && url.hostname === '127.0.0.1'))
        || !token || token.length < 40 || !hex(namespace)) throw new Error('CLEANUP_CORE_CONFIG');
    this.url = url.origin; this.token = token; this.namespace = namespace;
    this.account = account; this.fetchImpl = fetchImpl;
  }
  open() {} // reserve/lookup are the authoritative availability checks
  close() {}
  async call(operation, body) {
    let response;
    try {
      response = await this.fetchImpl(`${this.url}/v1/internal/cleanup/${this.namespace}/${operation}`, {
        method: 'POST', redirect: 'error', signal: AbortSignal.timeout(5000),
        headers: { Authorization: `Bearer ${this.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
    } catch { throw new Error('CLEANUP_CORE_UNAVAILABLE'); }
    if (!response.ok) {
      const error = new Error('CLEANUP_CORE_UNAVAILABLE');
      error.retryAfter = response.headers.get('retry-after');
      throw error; // never transparently retry an ambiguous reservation
    }
    return response.json();
  }
  async reserve(app, channel, ids) {
    const keys = ids.map(id => key(app, this.account, channel, id));
    const result = await this.call('reserve', { keys });
    if (!Array.isArray(result.keys) || (result.keys.length && JSON.stringify(result.keys) !== JSON.stringify(keys))) {
      throw new Error('CLEANUP_CORE_INVALID_RESPONSE');
    }
    return result.keys.length ? ids : [];
  }
  async settle(app, channel, ids, state) {
    const result = await this.call('settle', { keys: ids.map(id => key(app, this.account, channel, id)), state });
    if (result.settled !== true) throw new Error('CLEANUP_CORE_INVALID_RESPONSE');
  }
  async get(app, channel, id) {
    return (await this.getMany(app, channel, [id])).get(id);
  }
  async getMany(app, channel, ids) {
    if (!Array.isArray(ids) || ids.length > 100 || new Set(ids).size !== ids.length) {
      throw new Error('CLEANUP_CORE_LOOKUP_BATCH_LIMIT');
    }
    if (!ids.length) return new Map();
    const keys = ids.map(id => key(app, this.account, channel, id));
    const result = await this.call('lookup', { keys });
    if (!result.states || typeof result.states !== 'object' || Array.isArray(result.states)
        || Object.keys(result.states).length !== keys.length
        || !keys.every(hash => Object.hasOwn(result.states, hash)
          && [null, 'armed', 'accepted', 'uncertain'].includes(result.states[hash]))) {
      throw new Error('CLEANUP_CORE_INVALID_RESPONSE');
    }
    return new Map(ids.map((id, i) => [id, result.states[keys[i]]]));
  }
}

export function configuredCoreReceipts(env, account) {
  if (env.AMORA_DISCORD_CLEANUP_CORE_V1 !== '1') return null;
  if (env.AMORA_DISCORD_CLEANUP_RECEIPTS_PATH) throw new Error('CLEANUP_MULTIPLE_BACKENDS_DENIED');
  return new CoreCleanupReceipts({ baseUrl: env.AMORA_DISCORD_CLEANUP_CORE_URL,
    token: env.AMORA_DISCORD_CLEANUP_CORE_TOKEN, namespace: env.AMORA_DISCORD_CLEANUP_NAMESPACE, account });
}
