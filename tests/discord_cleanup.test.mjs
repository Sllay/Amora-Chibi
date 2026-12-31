import assert from 'node:assert/strict';
import test, { after } from 'node:test';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { DiscordWorker } from '../workers/discord/worker.mjs';
import { initializeCleanupReceipts } from '../workers/discord/cleanup-receipts.mjs';
import { DiscordRestClient } from '../workers/discord/http.mjs';

const K = '111111111111111111', BOT = '222222222222222222', OTHER = '333333333333333333';
const APP = '444444444444444444', G = '555555555555555555', X = '666666666666666666';
const DM = '777777777777777777', ROOM = '888888888888888888', SECOND = '999999999999999991';
const FORUM = '999999999999999992', POST = '999999999999999993', ARCHIVE = '999999999999999994';
const HIDDEN = '999999999999999995', ROLE = '999999999999999996', FOREIGN = '999999999999999997';
const PRIVATE = '999999999999999998';
const BASE = Date.parse('2026-12-09T12:00:00Z'), EPOCH = 1_420_070_400_000, DAY = 86_400_000;
const idAt = (time, n = 0) => String((BigInt(time - EPOCH) << 22n) + BigInt(n));
const flags = { view: 1n << 10n, history: 1n << 16n, manage: 1n << 13n, threads: 1n << 34n };
const allow = String(flags.view | flags.history | flags.manage | flags.threads);
const everyone = String(flags.view | flags.history);
const editId = idAt(BASE, 900);
const fakeContent = 'synthetic message content must never leave Discord';

const fixtureDir = mkdtempSync(join(tmpdir(), 'amora-cleanup-test-'));
const workers = [];
let fixtureSequence = 0;
after(() => {
  for (const worker of workers) worker.cleanup.journal?.close();
  rmSync(fixtureDir, { recursive: true, force: true });
});

function lab({ ownerId = K, receiptFile = undefined,
  applicationId = APP, accountScope = 'primary' } = {}) {
  if (receiptFile === undefined) {
    receiptFile = join(fixtureDir, String(++fixtureSequence) + '.sqlite');
    initializeCleanupReceipts(receiptFile);
  }
  let now = BASE, seq = 0;
  const req = [], history = new Map(), deletes = [], edits = [], callbacks = [], rate = [];
  const unrelated = [];
  const channel = (id, type, extra = {}) => ({ id, type, guild_id: G, permission_overwrites: [], ...extra });
  const rooms = new Map([
    [DM, { id: DM, type: 1, recipients: [{ id: K }] }],
    [ROOM, channel(ROOM, 0)], [SECOND, channel(SECOND, 5)], [FORUM, channel(FORUM, 15)],
    [POST, channel(POST, 11, { parent_id: FORUM, thread_metadata: { archived: false, locked: false } })],
    [ARCHIVE, channel(ARCHIVE, 11, { parent_id: ROOM,
      thread_metadata: { archived: true, locked: true, archive_timestamp: '2026-12-01T00:00:00.000Z' } })],
    [PRIVATE, channel(PRIVATE, 12, { parent_id: ROOM,
      thread_metadata: { archived: false, locked: false } })],
    [HIDDEN, channel(HIDDEN, 0, { permission_overwrites: [{ id: BOT, type: 1, allow: '0', deny: String(flags.view) }] })],
    [FOREIGN, channel(FOREIGN, 0, { guild_id: X })],
  ]);
  const controls = { permissions: allow, owner: K, active: [POST, PRIVATE], archive: [ARCHIVE], onDelete: null, ackFail: false };
  const json = (value, status = 200, headers) => new Response(JSON.stringify(value), { status, headers });
  const rest = new DiscordRestClient({ token: 'synthetic', fetchImpl: async (url, options) => {
    const { pathname, searchParams } = new URL(url);
    const path = pathname.replace('/api/v10', '');
    const body = options.body ? JSON.parse(options.body) : null;
    req.push([options.method, path, String(searchParams)]);
    if (/^\/applications\//.test(path)) return json(body);
    if (/\/callback$/.test(path)) {
      callbacks.push(body);
      return controls.ackFail && body.type === 6 ? json({}, 500) : new Response(null, { status: 204 });
    }
    if (/^\/webhooks\//.test(path)) { edits.push(body); return json({ id: editId }); }
    if (path === `/guilds/${G}`) return json({
      id: G, owner_id: controls.owner,
      roles: [{ id: G, permissions: everyone }, { id: ROLE, permissions: controls.permissions }],
    });
    if (path === `/guilds/${G}/channels`) return json([ROOM, SECOND, FORUM, HIDDEN].map(id => rooms.get(id)));
    if (path === `/guilds/${G}/threads/active`) return json({ threads: controls.active.map(id => rooms.get(id)) });
    if (path.startsWith(`/guilds/${G}/members/`)) {
      const id = path.split('/').at(-1);
      return json({ user: { id }, roles: id === BOT ? [ROLE] : [] });
    }
    const [, , channelId, resource, detail] = path.split('/');
    if (!rooms.has(channelId)) return json({}, 404);
    if (!resource) return json(rooms.get(channelId));
    if (resource === 'thread-members') return json({ id: channelId, user_id: detail });
    if (resource === 'threads' || resource === 'users') {
      return json({ threads: channelId === ROOM && path.endsWith('/public') && !searchParams.has('before')
        ? controls.archive.map(id => rooms.get(id)) : [], has_more: false });
    }
    if (options.method === 'GET' && resource === 'messages') {
      return json([...(history.get(channelId) || [])].filter(item => BigInt(item.id) < BigInt(searchParams.get('before')))
        .sort((a, b) => BigInt(a.id) > BigInt(b.id) ? -1 : 1).slice(0, 100));
    }
    if (resource === 'messages' && (options.method === 'DELETE' || detail === 'bulk-delete')) {
      const ids = body?.messages || [detail];
      deletes.push({ channelId, ids, bulk: Boolean(body) });
      const override = await controls.onDelete?.({ channelId, ids, bulk: Boolean(body) });
      if (override) return json(override.body || {}, override.status, override.headers);
      return new Response(null, { status: 204 });
    }
    assert.fail(`unexpected fake route ${path}`);
  } });
  const core = new Proxy({}, { get: (_, prop) => {
    if (prop === 'invalidateSources') return async data => { unrelated.push(...data.items.map(item => ({ conversationId: data.conversationId, reason: data.reason, ...item }))); };
    if (prop === 'invalidateSource') return async data => { unrelated.push(data); };
    assert.fail(`cleanup must not access Core.${String(prop)}`);
  } });
  const worker = new DiscordWorker({ token: 'synthetic', applicationId, accountScope, cleanupOwnerId: ownerId,
    cleanupReceiptsPath: receiptFile, rest, core });
  workers.push(worker);
  worker.ready = true;
  worker.botUserId = BOT;
  worker.cleanup.now = () => now;
  worker.cleanup.sleep = async ms => { rate.push(ms); now += ms; };
  const send = (t, d) => worker.handleGatewayData(JSON.stringify({ op: 0, t, d }));
  const interaction = (name, room = ROOM, options = [{ name: 'all', type: 5, value: true }], user = K) => {
    const isDM = room === DM;
    const actor = { id: user, bot: false };
    return { id: idAt(now, ++seq), token: 'synthetic-interaction', application_id: APP,
      type: 2, context: isDM ? 1 : 0, guild_id: isDM ? undefined : G,
      authorizing_integration_owners: { '0': isDM ? '0' : G },
      channel_id: room, channel: { id: room, type: isDM ? 1 : rooms.get(room).type },
      ...(isDM ? { user: actor } : { member: { user: actor, permissions: '8' } }),
      data: { name, options, type: 1 },
    };
  };
  const invoke = (...args) => send('INTERACTION_CREATE', interaction(...args));
  const press = (action, { room = ROOM, user = K, button, messageId = editId } = {}) => {
    const packet = interaction('', room, [], user);
    packet.type = 3;
    packet.message = { id: messageId };
    packet.data = { component_type: 2, custom_id: button || edits.findLast(e => e.components.length)?.components[0].components[action === 'confirm' ? 0 : 1].custom_id };
    return send('INTERACTION_CREATE', packet);
  };
  const message = (room, age, n, author = OTHER, type = 0, extra = {}) => ({
    id: idAt(BASE - age, n), author: { id: author, bot: author === BOT }, channel_id: room,
    type, content: fakeContent, ...extra,
  });
  return { worker, req, history, rooms, controls, deletes, edits, callbacks, rate, unrelated, invoke, press, send, message,
    receiptFile, view: () => edits.at(-1)?.content, advance: ms => { now += ms; } };
}

test('registers only guild installation; DM and guild contexts are separate, no toggle', async () => {
  const labState = lab({ ownerId: '' });
  const definitions = [];
  const request = labState.worker.rest.request.bind(labState.worker.rest);
  labState.worker.rest.request = async (path, opts) => {
    definitions.push(opts.body);
    return request(path, opts);
  };
  labState.worker.reconcileReadyPresence = async () => null;
  const ready = { session_id: 'synthetic', user: { id: BOT }, application: { id: APP } };
  await labState.send('READY', ready);
  await labState.send('READY', ready);
  assert.deepEqual(definitions.map(d => [d.name, d.integration_types, d.contexts]),
    [['delete-voce', [0], [1]], ['delete', [0], [0]], ['wipe', [0], [0]]]);
  assert.deepEqual(definitions[2].options.map(o => o.name), ['usuario', 'all']);
  assert.ok(definitions.every(d => d.default_member_permissions === undefined));
});

test('authorized direct DM deletes only historical bot messages individually and isolates Core', async () => {
  const l = lab();
  const old = l.message(DM, 25 * DAY, 1, BOT), protectedType = l.message(DM, DAY, 2, BOT, 3);
  const own = l.message(DM, DAY, 3, K), anotherBot = l.message(DM, DAY, 4, OTHER);
  const webhook = l.message(DM, DAY, 5, BOT, 0, { webhook_id: OTHER });
  l.history.set(DM, [old, protectedType, own, anotherBot, webhook]);
  await l.invoke('delete-voce', DM, []);
  assert.match(l.view(), /1 mensagem\(ns\).*1 protegida/);
  assert.equal(l.callbacks[0].data.flags, 64);
  assert.equal(l.deletes.length, 0);
  l.history.get(DM).push(l.message(DM, 0, 500, BOT));
  await l.press('confirm', { room: DM });
  assert.deepEqual(l.deletes, [{ channelId: DM, ids: [old.id], bulk: false }]);
  await l.send('MESSAGE_DELETE', { channel_id: DM, id: old.id });
  assert.deepEqual(l.unrelated, []);
  assert.ok(!JSON.stringify(l.edits).includes(fakeContent));
});

test('configured King only, even against an admin; DM group and invalid configuration fail closed', async () => {
  for (const ownerId of ['', 'not-an-id', K]) {
    const l = lab({ ownerId });
    await l.invoke('wipe', ROOM, undefined, ownerId === K ? OTHER : K);
    assert.equal(l.callbacks[0].data.flags, 64);
    assert.match(l.callbacks[0].data.content, /indisponível/);
    assert.ok(l.req.every(([, path]) => path.endsWith('/callback')));
  }
  const l = lab();
  l.rooms.get(DM).type = 3;
  await l.invoke('delete-voce', DM, []);
  assert.match(l.view(), /Nenhuma exclusão/);
  assert.equal(l.deletes.length, 0);
  await l.invoke('wipe', DM, undefined);
  assert.match(l.callbacks.at(-1).data.content, /contexto/);
});

test('guild delete filters exact user and channel; another admin cannot cancel or confirm', async () => {
  const l = lab();
  const selected = l.message(ROOM, DAY, 1), mine = l.message(ROOM, DAY, 2, K);
  l.history.set(ROOM, [selected, mine]);
  l.history.set(SECOND, [l.message(SECOND, DAY, 3)]);
  await l.invoke('delete', ROOM, [{ type: 6, name: 'usuario', value: OTHER }]);
  assert.match(l.view(), /1 mensagem\(ns\)/);
  await l.press('cancel', { user: OTHER });
  await l.press('confirm', { user: OTHER });
  await l.press('confirm', { room: SECOND });
  await l.press('confirm', { messageId: idAt(BASE, 899) });
  assert.equal(l.deletes.length, 0);
  await Promise.all([l.press('confirm'), l.press('confirm')]);
  assert.deepEqual(l.deletes, [{ channelId: ROOM, ids: [selected.id], bulk: false }]);
  await l.press('confirm');
  assert.equal(l.deletes.length, 1);
});

test('cancel, expiry, concurrent previews and failed ACK never delete', async () => {
  const l = lab();
  l.history.set(ROOM, [l.message(ROOM, DAY, 1)]);
  await Promise.all([l.invoke('delete'), l.invoke('wipe')]);
  assert.equal(l.edits.filter(e => e.components.length).length, 1);
  await l.press('cancel');
  await l.press('confirm');
  assert.equal(l.deletes.length, 0);
  await l.invoke('delete');
  l.advance(60_001);
  await l.press('confirm');
  assert.equal(l.deletes.length, 0);
  await l.invoke('delete');
  l.controls.ackFail = true;
  await l.press('confirm');
  assert.equal(l.deletes.length, 0);
});

test('wipe spans eligible active and archived topics, reports partial access and protects starters', async () => {
  const l = lab();
  l.controls.active.push(FOREIGN);
  for (const [index, room] of [ROOM, SECOND, FORUM, POST, ARCHIVE, HIDDEN, FOREIGN, PRIVATE].entries()) {
    l.history.set(room, [l.message(room, DAY, index + 1)]);
  }
  l.history.get(POST).push(l.message(POST, DAY, 25, OTHER, 21));
  l.history.get(ROOM).push(l.message(ROOM, DAY, 26, OTHER, 0, { flags: 1 << 5 }));
  await l.invoke('wipe');
  assert.match(l.view(), /5 mensagem\(ns\).*5 canal\(is\).*2 protegida.*Cobertura parcial/);
  await l.press('confirm');
  assert.deepEqual(new Set(l.deletes.map(d => d.channelId)), new Set([ROOM, SECOND, POST, ARCHIVE, PRIVATE]));
  assert.ok(l.req.every(([method, path]) => method !== 'DELETE' || /\/messages\/\d+$/.test(path)));
});

test('permissions and parent overwrites rechecked on confirm; actor admin does not substitute bot access', async () => {
  const l = lab();
  l.history.set(ROOM, [l.message(ROOM, DAY, 1)]);
  l.rooms.get(ROOM).permission_overwrites = [{ id: G, type: 0, allow: '0', deny: String(flags.manage) },
    { id: ROLE, type: 0, allow: String(flags.manage), deny: '0' }];
  await l.invoke('delete');
  assert.match(l.view(), /1 mensagem\(ns\)/);
  l.rooms.get(ROOM).permission_overwrites.push({ id: BOT, type: 1, allow: '0', deny: String(flags.manage) });
  await l.press('confirm');
  assert.match(l.view(), /não_tentadas=1/);
  assert.equal(l.deletes.length, 0);
  await l.invoke('delete');
  assert.match(l.view(), /permissões não puderam/);
});

test('history pages by ID; recent bulk chunks contain 2–100 and age is checked on confirmation', async () => {
  const l = lab();
  const recent = Array.from({ length: 102 }, (_, index) => l.message(ROOM, DAY, index + 1));
  const atBoundary = l.message(ROOM, 14 * DAY - 65_000, 500);
  const old = l.message(ROOM, 30 * DAY, 501);
  l.history.set(ROOM, [...recent, atBoundary, old]);
  await l.invoke('delete');
  assert.match(l.view(), /104 mensagem\(ns\)/);
  const pages = l.req.filter(([, path]) => path.endsWith('/messages'));
  assert.equal(pages.length, 2);
  assert.match(pages[1][2], new RegExp(`before=${recent[2].id}`));
  l.advance(10_000);
  l.history.get(ROOM).push(l.message(ROOM, 0, 990));
  await l.press('confirm');
  assert.deepEqual(l.deletes.filter(d => d.bulk).map(d => d.ids.length), [100, 2]);
  assert.deepEqual(l.deletes.filter(d => !d.bulk).flatMap(d => d.ids), [atBoundary.id, old.id]);
  assert.equal(new Set(l.deletes.flatMap(d => d.ids)).size, 104);
});

test('repeated and long 429s wait and retry only the rejected message, keeping receipts disarmed while waiting', async () => {
  const l = lab();
  const xs = [l.message(ROOM, 40 * DAY, 1), l.message(ROOM, 41 * DAY, 2), l.message(ROOM, 42 * DAY, 3)];
  l.history.set(ROOM, xs);
  let count = 0;
  const advance = l.worker.cleanup.sleep;
  l.worker.cleanup.sleep = async ms => {
    assert.equal(l.worker.cleanup.journal.get(APP, ROOM, l.deletes.at(-1).ids[0]), null);
    await advance(ms);
  };
  l.controls.onDelete = () => {
    count++;
    if (count === 1) return { status: 429, headers: { 'Retry-After': '1.25' } };
    if (count === 2) return { status: 429, body: { retry_after: 30 } };
    if (count === 3) return { status: 404, body: { code: 10008 } };
  };
  await l.invoke('delete');
  await l.press('confirm');
  assert.deepEqual(l.rate, [1250, 30_000]);
  assert.deepEqual(l.deletes.map(d => d.ids[0]), [xs[0].id, xs[0].id, xs[0].id, xs[1].id, xs[2].id]);
  assert.match(l.view(), /aceitas=2 ausentes=1.*não_tentadas=0/);
  assert.ok(l.edits.some(e => e.content.includes('Limpeza em andamento')));
});

test('one confirmation finishes 400 old messages despite repeated rate limits, without sweeping new messages', async () => {
  const l = lab();
  const items = Array.from({ length: 400 }, (_, i) => l.message(ROOM, 30 * DAY, i + 1));
  l.history.set(ROOM, [...items]);
  const accepted = [];
  l.controls.onDelete = ({ ids, bulk }) => {
    assert.equal(bulk, false);
    if (accepted.length > 0 && accepted.length % 15 === 0 && l.deletes.at(-2)?.ids[0] !== ids[0]) {
      return { status: 429, body: { retry_after: 9 } };
    }
    accepted.push(ids[0]);
  };
  await l.invoke('delete');
  l.history.get(ROOM).push(l.message(ROOM, 0, 1234));
  await l.press('confirm');
  assert.equal(l.rate.length, 26);
  assert.ok(l.rate.every(ms => ms === 9000));
  assert.equal(accepted.length, 400);
  assert.deepEqual(new Set(accepted), new Set(items.map(item => item.id)));
  assert.match(l.view(), /aceitas=400.*não_tentadas=0/);
});

test('a retry past the interaction budget stays pending and does not repeat the DELETE', async () => {
  const l = lab();
  const xs = [l.message(ROOM, 40 * DAY, 1), l.message(ROOM, 41 * DAY, 2)];
  l.history.set(ROOM, xs);
  l.controls.onDelete = () => ({ status: 429, body: { retry_after: 13 * 60 } });
  await l.invoke('delete');
  await l.press('confirm');
  assert.deepEqual(l.rate, []);
  assert.equal(l.deletes.length, 1);
  assert.match(l.view(), /aceitas=0.*não_tentadas=2/);
  assert.match(l.view(), /limite de requisições/);
});

test('retry stops when the actor loses channel access during rate-limit wait', async () => {
  const l = lab();
  l.history.set(ROOM, [l.message(ROOM, 40 * DAY, 1)]);
  l.controls.onDelete = () => ({ status: 429, body: { retry_after: 10 } });
  const advance = l.worker.cleanup.sleep;
  l.worker.cleanup.sleep = async ms => {
    await advance(ms);
    l.controls.owner = OTHER;
    l.rooms.get(ROOM).permission_overwrites = [{ id: K, type: 1, allow: '0', deny: String(flags.history) }];
  };
  await l.invoke('delete');
  await l.press('confirm');
  assert.equal(l.deletes.length, 1);
  assert.match(l.view(), /não_tentadas=1.*escopo ou permissões mudaram/);
});

test('bulk candidates are recomputed after a long wait crosses the age boundary', async () => {
  const l = lab();
  const xs = [l.message(ROOM, 14 * DAY - 62_000, 1), l.message(ROOM, 14 * DAY - 63_000, 2)];
  l.history.set(ROOM, xs);
  l.controls.onDelete = ({ bulk }) => bulk ? { status: 429, body: { retry_after: 10 } } : null;
  await l.invoke('delete');
  await l.press('confirm');
  assert.deepEqual(l.deletes.map(d => d.bulk), [true, false, false]);
  assert.match(l.view(), /aceitas=2.*não_tentadas=0/);
});

test('bulk Gateway event arriving before REST completion is isolated; unrelated deletions follow normal routing', async () => {
  const l = lab();
  const a = l.message(ROOM, DAY, 1), b = l.message(ROOM, DAY, 2), unrelated = l.message(ROOM, DAY, 3);
  l.history.set(ROOM, [a, b]);
  let event;
  l.controls.onDelete = ({ ids, bulk }) => {
    assert.equal(bulk, true);
    event = l.send('MESSAGE_DELETE_BULK', { channel_id: ROOM, guild_id: G, ids: [...ids, unrelated.id] });
  };
  await l.invoke('delete');
  await l.press('confirm');
  await event;
  assert.deepEqual(l.unrelated.map(x => x.nativeMessageId), [unrelated.id]);
  const single = l.message(SECOND, 20 * DAY, 1);
  l.history.set(SECOND, [single]);
  l.controls.onDelete = ({ ids }) => {
    event = l.send('MESSAGE_DELETE', { channel_id: SECOND, guild_id: G, id: ids[0] });
    return { status: 404, body: { code: 10008 } };
  };
  await l.invoke('delete', SECOND);
  await l.press('confirm', { room: SECOND });
  await event;
  assert.deepEqual(l.unrelated.map(x => x.nativeMessageId), [unrelated.id, single.id]);
});

test('wipe user limits authors across channels and flags unenumerated private and oversized history', async () => {
  const l = lab();
  l.controls.permissions = String(flags.view | flags.history | flags.manage);
  l.controls.active = [POST];
  l.history.set(ROOM, Array.from({ length: 520 }, (_, index) => l.message(ROOM, DAY, index + 1)));
  l.history.set(SECOND, [l.message(SECOND, DAY, 1, K)]);
  await l.invoke('wipe', ROOM, [{ name: 'usuario', type: 6, value: OTHER }]);
  assert.match(l.view(), /500 mensagem\(ns\)/);
  assert.match(l.view(), /limite de 500 mensagens/);
  assert.match(l.view(), /tópicos privados fora da enumeração/);
  await l.press('confirm');
  assert.equal(l.deletes.flatMap(d => d.ids).length, 500);
  assert.ok(l.deletes.every(d => d.channelId === ROOM));
});

test('rejects user-installed and group DM contexts and keeps exact topic scope', async () => {
  const l = lab();
  l.history.set(POST, [l.message(POST, DAY, 1)]);
  l.history.set(FORUM, [l.message(FORUM, DAY, 2)]);
  const packet = { id: idAt(BASE, 901), application_id: APP, token: 'fixture', channel_id: DM,
    authorizing_integration_owners: { '1': K }, channel: { id: DM, type: 3 }, user: { id: K },
    context: 2, type: 2, data: { type: 1, name: 'delete-voce' } };
  await l.send('INTERACTION_CREATE', packet);
  assert.match(l.callbacks.at(-1).data.content, /indisponível/);
  await l.invoke('delete', POST);
  await l.press('confirm', { room: POST });
  assert.deepEqual(l.deletes.map(d => d.channelId), [POST]);
});

test('closed result counts permission loss, definite request failure and uncertain outcome separately', async () => {
  const l = lab();
  l.history.set(ROOM, Array.from({ length: 4 }, (_, index) => l.message(ROOM, (20 + index) * DAY, index + 1)));
  const errors = [{ status: 500 }, { status: 400 }, { status: 403 }];
  l.controls.onDelete = () => errors.shift();
  await l.invoke('delete');
  await l.press('confirm');
  assert.equal(l.deletes.length, 3);
  assert.match(l.view(), /aceitas=0 ausentes=0 permissão=1 falhas=1 incertas=1 não_tentadas=1/);
  assert.match(l.view(), /permissão removida/);
});

for (const [gatewayType, count, reason] of [
  ['MESSAGE_DELETE', 1, 'DISCORD_MESSAGE_DELETED'],
  ['MESSAGE_DELETE_BULK', 2, 'DISCORD_MESSAGE_BULK_DELETED'],
]) {
  test(`cleanup receipt survives worker replacement and late ${gatewayType}; untracked IDs still invalidate`, async () => {
    const active = lab();
    const messages = Array.from({ length: count }, (_, index) => active.message(ROOM, DAY, index + 1));
    active.history.set(ROOM, messages);
    await active.invoke('delete');
    await active.press('confirm');
    const ids = active.deletes[0].ids;
    assert.equal(ids.length, count);
    assert.equal(active.deletes[0].bulk, count > 1);
    const event = { channel_id: ROOM, guild_id: G, ...(count > 1 ? { ids } : { id: ids[0] }) };

    // After restart the in-memory message state is empty. Feed the event
    // directly; this does not assume Discord replays everything on login.
    active.worker.cleanup.journal.close();
    const receiver = lab({ receiptFile: active.receiptFile });
    assert.equal(receiver.worker.runtime.state(ROOM, ids[0]), null);
    receiver.advance(24 * 60 * 60_000);
    await receiver.send(gatewayType, event);
    await receiver.send(gatewayType, event);
    assert.deepEqual(receiver.unrelated, []);
    assert.equal(receiver.worker.runtime.state(ROOM, ids[0]).deleted, true);
    assert.deepEqual(receiver.worker.runtime.validateOutbound({
      conversation_id: ROOM, source_message_id: ids[0], metadata: { transport_revision: 1 },
    }), { ok: false, reason: 'SOURCE_DELETED' });

    const external = active.message(ROOM, DAY, 81).id;
    const third = lab({ receiptFile: active.receiptFile });
    await third.send(gatewayType, { channel_id: ROOM, guild_id: G,
      ...(count > 1 ? { ids: [ids[0], external] } : { id: external }) });
    assert.deepEqual(third.unrelated, [{ conversationId: ROOM, nativeMessageId: external,
      reason, transportRevision: 1 }]);

    const otherAccount = lab({ receiptFile: active.receiptFile, accountScope: 'alternate' });
    await otherAccount.send(gatewayType, event);
    assert.equal(otherAccount.unrelated.length, ids.length);
    const otherApp = lab({ receiptFile: active.receiptFile, applicationId: X });
    await otherApp.send(gatewayType, event);
    assert.equal(otherApp.unrelated.length, ids.length);

  });
}

test('a timed-out cleanup request suppresses its Gateway event while the receipt is live', async () => {
  const l = lab();
  const message = l.message(ROOM, DAY, 1);
  l.history.set(ROOM, [message]);
  let earlyEvent;
  l.controls.onDelete = ({ ids }) => {
    earlyEvent = l.send('MESSAGE_DELETE', { channel_id: ROOM, guild_id: G, id: ids[0] });
    throw new DOMException('synthetic timeout', 'AbortError');
  };
  await l.invoke('delete');
  await l.press('confirm');
  await earlyEvent;
  assert.match(l.view(), /incertas=1/);
  assert.equal(l.deletes.length, 1);
  assert.deepEqual(l.unrelated, []);
  assert.equal(l.worker.runtime.state(ROOM, message.id).deleted, true);
});

test('wipe confirmation rechecks a child against its current parent overwrite and reports partial coverage', async () => {
  const l = lab();
  const allowed = l.message(SECOND, DAY, 1);
  const revoked = l.message(POST, DAY, 2);
  l.history.set(SECOND, [allowed]);
  l.history.set(POST, [revoked]);
  await l.invoke('wipe');
  assert.match(l.view(), /2 mensagem\(ns\) em 2 canal\(is\)/);
  const confirmationStart = l.req.length;
  l.rooms.get(FORUM).permission_overwrites.push({ id: BOT, type: 1, allow: '0', deny: String(flags.manage) });
  await l.press('confirm');

  assert.deepEqual(l.deletes, [{ channelId: SECOND, ids: [allowed.id], bulk: false }]);
  for (const id of [SECOND, POST, FORUM]) {
    assert.ok(l.req.slice(confirmationStart).some(([method, path]) => method === 'GET' && path === `/channels/${id}`));
  }
  assert.match(l.view(), /aceitas=1.*não_tentadas=1.*Cobertura parcial/);
});

test('a missing or unwritable durable journal prevents Discord deletion', async () => {
  const disabled = lab({ receiptFile: null });
  await disabled.invoke('delete');
  assert.match(disabled.callbacks.at(-1).data.content, /sem registro durável/);
  assert.deepEqual(disabled.deletes, []);

  const unavailable = lab({ receiptFile: join(fixtureDir, 'missing-mount', 'records.sqlite') });
  unavailable.history.set(ROOM, [unavailable.message(ROOM, DAY, 77)]);
  await unavailable.invoke('delete');
  await unavailable.press('confirm');
  assert.deepEqual(unavailable.deletes, []);
  assert.match(unavailable.view(), /registro durável indisponível/);
});

test('a definite Discord rejection releases the durable receipt', async () => {
  const l = lab();
  const m = l.message(ROOM, 30 * DAY, 78);
  l.history.set(ROOM, [m]);
  l.controls.onDelete = () => ({ status: 403 });
  await l.invoke('delete');
  await l.press('confirm');
  l.worker.cleanup.journal.close();
  const receiver = lab({ receiptFile: l.receiptFile });
  await receiver.send('MESSAGE_DELETE', { channel_id: ROOM, guild_id: G, id: m.id });
  assert.deepEqual(receiver.unrelated.map(x => x.nativeMessageId), [m.id]);
});

test('a second confirmation does not reissue a destructive request for recorded IDs', async () => {
  const l = lab();
  const m = l.message(ROOM, DAY, 79);
  l.history.set(ROOM, [m]);
  await l.invoke('delete');
  await l.press('confirm');
  const replacement = lab({ receiptFile: l.receiptFile });
  replacement.history.set(ROOM, [m]);
  await replacement.invoke('delete');
  await replacement.press('confirm');
  assert.deepEqual(replacement.deletes, []);
  assert.match(replacement.view(), /seleção já registrada/);
});

test('if the process cannot settle after the REST call, the prewritten record protects memory', async () => {
  const l = lab();
  const m = l.message(ROOM, DAY, 80);
  l.history.set(ROOM, [m]);
  l.worker.cleanup.journal.settle = () => { throw new Error('mock disk write failure'); };
  await l.invoke('delete');
  await l.press('confirm');
  assert.equal(l.deletes.length, 1);
  assert.match(l.view(), /incertas=1/);
  l.worker.cleanup.journal.close();

  const receiver = lab({ receiptFile: l.receiptFile });
  assert.equal(receiver.worker.cleanup.journal.get(APP, ROOM, m.id), 'armed');
  await receiver.send('MESSAGE_DELETE', { channel_id: ROOM, guild_id: G, id: m.id });
  assert.deepEqual(receiver.unrelated, []);
});

test('does not invalidate memory when a configured receipt journal cannot be read', async () => {
  const l = lab({ receiptFile: join(fixtureDir, 'unavailable', 'journal.sqlite') });
  const m = l.message(ROOM, DAY, 82);
  await l.send('MESSAGE_DELETE', { channel_id: ROOM, guild_id: G, id: m.id });
  assert.equal(l.worker.runtime.state(ROOM, m.id).deleted, true);
  assert.deepEqual(l.unrelated, []);
});

for (const emptyFile of [false, true]) {
  test(`holds late cleanup invalidation when persistent storage is replaced (${emptyFile ? 'empty file' : 'missing file'})`, async () => {
    const original = lab();
    const message = original.message(ROOM, DAY, 83);
    original.history.set(ROOM, [message]);
    await original.invoke('delete');
    await original.press('confirm');
    assert.equal(original.deletes.length, 1);
    original.worker.cleanup.journal.close();

    const replacementPath = join(mkdirSync(join(fixtureDir, `replacement-${emptyFile}`), { recursive: true }), 'journal.sqlite');
    if (emptyFile) writeFileSync(replacementPath, '', { mode: 0o600 });
    const replacement = lab({ receiptFile: replacementPath });
    const warnings = [];
    replacement.worker.cleanup.report = code => warnings.push(code);
    await replacement.send('MESSAGE_DELETE', { channel_id: ROOM, guild_id: G, id: message.id });
    assert.deepEqual(replacement.unrelated, []);
    assert.equal(replacement.worker.runtime.state(ROOM, message.id).deleted, true);
    assert.ok(warnings.includes('CLEANUP_RECEIPT_READ_FAILED'));
    assert.equal(existsSync(replacementPath), emptyFile);
    replacement.history.set(ROOM, [replacement.message(ROOM, DAY, 84)]);
    await replacement.invoke('delete');
    await replacement.press('confirm');
    assert.equal(replacement.deletes.length, 0);
  });
}

test('drain rejects new requests and confirmations, waits for settlement, and exports exactly once', async () => {
  const { exportDrainedLedger } = await import('../workers/discord/cleanup-drain-export.mjs');
  const { createHash } = await import('node:crypto');
  const { readFileSync, statSync } = await import('node:fs');
  const { CleanupReceipts } = await import('../workers/discord/cleanup-receipts.mjs');
  const l = lab(), cleanup = l.worker.cleanup;
  const a = l.message(ROOM, DAY, 1), b = l.message(ROOM, DAY, 2);
  l.history.set(ROOM, [a, b]);
  let enter, release;
  const entered = new Promise(resolve => { enter = resolve; });
  const paused = new Promise(resolve => { release = resolve; });
  l.controls.onDelete = () => { enter(); return paused; };
  await l.invoke('delete');
  const active = l.press('confirm');
  await entered;
  cleanup.startDrain();
  const out = l.receiptFile + '.export';
  try {
    assert.equal(cleanup.drained, false);
    await assert.rejects(exportDrainedLedger(cleanup, cleanup.journal, out), /NOT_DRAINED/);
    await l.invoke('wipe');
    await l.press('confirm');
    assert.equal(l.deletes.length, 1);
    assert.ok(l.callbacks.slice(-2).every(x => x.data.content.includes('Limpeza pausada')));
  } finally { release(); }
  await active;
  assert.equal(cleanup.drained, true);
  const digest = await exportDrainedLedger(cleanup, cleanup.journal, out);
  assert.equal(statSync(out).mode & 0o777, 0o600);
  assert.equal(digest, createHash('sha256').update(readFileSync(out)).digest('hex'));
  const copy = new CleanupReceipts(out, 'primary');
  try {
    assert.equal(copy.get(APP, ROOM, a.id), 'accepted');
    assert.equal(copy.get(APP, ROOM, b.id), 'accepted');
  } finally { copy.close(); }
  await assert.rejects(exportDrainedLedger(cleanup, cleanup.journal, out), { code: 'EEXIST' });
  assert.equal(digest, createHash('sha256').update(readFileSync(out)).digest('hex'));
});

test('newly draining worker does not accept a pre-existing delete preview', async () => {
  const l = lab();
  l.history.set(ROOM, [l.message(ROOM, DAY, 1)]);
  await l.invoke('delete');
  l.worker.cleanup.startDrain();
  await l.press('confirm');
  assert.equal(l.deletes.length, 0);
  assert.equal(l.worker.cleanup.drained, true);
  assert.match(l.callbacks.at(-1).data.content, /Limpeza pausada/);
});
