import assert from 'node:assert/strict';
import { setTimeout as sleep } from 'node:timers/promises';
import test from 'node:test';
import { crc32, deflateSync } from 'node:zlib';
import { DiscordWorker } from '../workers/discord/worker.mjs';
import { DiscordRestClient } from '../workers/discord/http.mjs';
import { pollinationsConfig } from '../workers/discord/pollinations.mjs';

const APP = '111111111111111111', BOT = '222222222222222222';
const ACTOR = '333333333333333333', OTHER = '444444444444444444';
const ROOM = '555555555555555555', MESSAGE = '666666666666666666';
const PROMPT = 'Um balão lilás sobre um planeta fictício';
const CONFIG = pollinationsConfig({
  AMORA_DISCORD_POLLINATIONS_ENABLED: '1',
  AMORA_DISCORD_POLLINATIONS_KEY: 'sk_fixture_not_a_real_key',
});
const JPEG = '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAAIAAgBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAAAP/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AP//Z';
const imageReply = (media_type = 'image/jpeg', b64_json = JPEG) => Response.json({
  data: [{ media_type, b64_json, revised_prompt: 'REMOTO_NAO_EXIBIR' }],
}, { headers: { Link: '<https://media.pollinations.ai/synthetic>; rel="enclosure"' } });

function widePng() {
  const header = Buffer.alloc(13);
  const width = 1025, height = 16;
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  const chunk = (type, bytes) => {
    const body = Buffer.concat([Buffer.from(type), bytes]);
    const size = Buffer.alloc(4);
    const checksum = Buffer.alloc(4);
    size.writeUInt32BE(bytes.length);
    checksum.writeUInt32BE(crc32(body));
    return Buffer.concat([size, body, checksum]);
  };
  return Buffer.concat([
    Buffer.from('89504e470d0a1a0a', 'hex'),
    chunk('IHDR', header),
    chunk('IDAT', deflateSync(Buffer.alloc((width + 1) * height))),
    chunk('IEND', Buffer.alloc(0)),
  ]).toString('base64');
}

function lab({ config = CONFIG, ownerId = ACTOR, provider = () => imageReply(), referenceFetch, timeoutMs } = {}) {
  const interactions = [], edits = [], registrations = [], submitted = [], leaked = [];
  let seq = 0, now = 100_000, rejectAck = false;
  const core = new Proxy({}, { get: (_, name) => {
    leaked.push(name);
    assert.fail('Image handling touched the Core');
  } });
  const rest = new DiscordRestClient({ token: 'synthetic_discord_token', fetchImpl: async (url, { body, headers }) => {
    const path = new URL(url).pathname;
    assert.equal(new URL(url).hostname, 'discord.com');
    if (path.endsWith('/commands')) {
      registrations.push(JSON.parse(body));
      return Response.json({});
    }
    assert.equal(headers.Authorization, undefined);
    if (path.endsWith('/callback')) {
      const payload = JSON.parse(body);
      interactions.push(payload);
      if (rejectAck && payload.type === 6) return Response.json({}, { status: 500 });
      return new Response(null, { status: 204 });
    }
    assert.match(path, /\/webhooks\/\d+\/.+\/messages\/@original$/);
    if (body instanceof FormData) {
      const file = body.get('files[0]');
      edits.push({ ...JSON.parse(body.get('payload_json')), file, headers });
    } else edits.push(JSON.parse(body));
    return Response.json({ id: MESSAGE });
  } });
  const worker = new DiscordWorker({
    token: 'synthetic', core, rest, applicationId: APP, imageGenerationConfig: config, imageOwnerId: ownerId, imageTimeoutMs: timeoutMs,
    imageFetcher: async (url, options) => {
      if (options.method === 'GET') return referenceFetch(url, options);
      submitted.push({ url, ...options, body: JSON.parse(options.body) });
      return provider(options);
    },
  });
  worker.ready = true;
  worker.botUserId = BOT;
  worker.imageGeneration.now = () => now;
  const interaction = (args = {}) => ({
    id: String(800000000000000000n + BigInt(++seq)), token: 'fixture_token', application_id: APP,
    context: 1, channel_id: ROOM, channel: { id: ROOM, type: 1 },
    user: { id: ACTOR }, authorizing_integration_owners: { '0': '0' }, ...args,
  });
  const send = payload => worker.handleGatewayData(JSON.stringify({ op: 0, t: 'INTERACTION_CREATE', d: payload }));
  const command = (prompt = PROMPT, args) => interaction({
    type: 2, data: { name: 'imagem', type: 1, options: [{ name: 'prompt', type: 3, value: prompt }] }, ...args,
  });
  const button = (action, args) => {
    const custom_id = edits.findLast(edit => edit.components?.length)?.components[0].components[action === 'confirm' ? 0 : 1].custom_id;
    return interaction({ type: 3, data: { custom_id, component_type: 2 }, message: { id: MESSAGE }, ...args });
  };
  return { worker, send, command, button, registrations, interactions, edits, submitted, leaked,
    advance: ms => { now += ms; }, rejectAck: () => { rejectAck = true; } };
}

test('disabled by default, requires opt-in, supported model and a secret key', async () => {
  assert.equal(pollinationsConfig({}), null);
  assert.equal(pollinationsConfig({ AMORA_DISCORD_POLLINATIONS_ENABLED: '1' }), null);
  assert.equal(pollinationsConfig({ AMORA_DISCORD_POLLINATIONS_ENABLED: '1',
    AMORA_DISCORD_POLLINATIONS_KEY: 'pk_public_fixture' }), null);
  assert.equal(pollinationsConfig({ AMORA_DISCORD_POLLINATIONS_ENABLED: '1',
    AMORA_DISCORD_POLLINATIONS_KEY: 'sk_fixture', AMORA_DISCORD_POLLINATIONS_MODEL: 'community/owner/model' }), null);
  const l = lab({ config: null });
  await l.worker.imageGeneration.register(APP);
  await l.send(l.command());
  assert.equal(l.registrations.length, 0);
  assert.equal(l.submitted.length, 0);
  assert.match(l.interactions[0].data.content, /indisponível/);
  assert.equal(l.interactions[0].data.flags, 64);
  assert.deepEqual(l.leaked, []);
});

test('without a valid configured owner registration and commands fail closed', async () => {
  for (const ownerId of [null, '', 'invalid', '0']) {
    const l = lab({ ownerId });
    await l.worker.imageGeneration.register(APP);
    await l.send(l.command());
    assert.equal(l.registrations.length, 0);
    assert.equal(l.submitted.length, 0);
    assert.equal(l.edits.length, 0);
    assert.match(l.interactions[0].data.content, /indisponível/);
  }
});

test('another DM user cannot start a request or confirm/cancel the owner preview', async () => {
  const l = lab();
  const other = { user: { id: OTHER } };
  await l.send(l.command(PROMPT, other));
  assert.equal(l.edits.length, 0);
  assert.match(l.interactions.at(-1).data.content, /exclusivo do proprietário/);
  await l.send(l.command());
  for (const action of ['confirm', 'cancel']) {
    await l.send(l.button(action, other));
    assert.match(l.interactions.at(-1).data.content, /exclusivo do proprietário/);
  }
  assert.equal(l.submitted.length, 0);
  await l.send(l.button('confirm'));
  assert.equal(l.submitted.length, 1);
});

test('READY registers the command for installed bot DMs, with no user install', async () => {
  const l = lab();
  l.worker.reconcileReadyPresence = async () => null;
  const ready = { op: 0, t: 'READY', d: { user: { id: BOT }, application: { id: APP } } };
  await l.worker.handleGatewayData(JSON.stringify(ready));
  await l.worker.handleGatewayData(JSON.stringify(ready));
  const images = l.registrations.filter(definition => definition.name === 'imagem');
  assert.equal(images.length, 1);
  const [command] = images;
  assert.equal(command.name, 'imagem');
  assert.deepEqual(command.integration_types, [0]);
  assert.deepEqual(command.contexts, [1]);
  assert.equal(command.options[0].max_length, 400);
});

test('Gateway asks for ephemeral consent before a single authenticated POST and delivers validated multipart', async () => {
  const l = lab({ provider: () => imageReply() });
  await l.send(l.command(PROMPT, {
    history: ['PRIVATE_HISTORY'], message: { attachments: [{ url: 'https://else.invalid/person' }] },
    data: { name: 'imagem', type: 1, options: [{ name: 'prompt', type: 3, value: PROMPT }],
      resolved: { attachments: { synthetic: { url: 'https://else.invalid/person' } } } },
  }));
  assert.equal(l.submitted.length, 0);
  assert.equal(l.interactions[0].data.flags, 64);
  assert.match(l.edits[0].content, /Pollinations.*saldo.*armazenada.*efêmera/);
  assert.ok(!l.edits[0].content.includes(PROMPT));
  const confirmation = l.button('confirm');
  await Promise.all([l.send(confirmation), l.send(l.button('confirm')), l.send(confirmation)]);
  assert.equal(l.submitted.length, 1);
  const [result] = l.submitted;
  assert.equal(result.url, 'https://gen.pollinations.ai/v1/images/generations');
  assert.equal(result.method, 'POST');
  assert.equal(result.redirect, 'error');
  assert.equal(result.headers.Authorization, 'Bearer sk_fixture_not_a_real_key');
  assert.deepEqual(result.body, {
    model: 'black-forest-labs/flux.1-schnell', prompt: PROMPT, size: '1024x1024', n: 1,
    response_format: 'b64_json', safe: 'privacy,secrets,sexual,violence,shield',
  });
  const message = l.edits.at(-1);
  assert.equal(message.file.type, 'image/jpeg');
  assert.equal(message.file.name, 'amora-imagem.jpg');
  assert.deepEqual(Buffer.from(await message.file.arrayBuffer()), Buffer.from(JPEG, 'base64'));
  assert.equal(message.headers['Content-Type'], undefined);
  assert.deepEqual(message.components, []);
  assert.ok(!JSON.stringify(message).includes('pollinations.ai'));
  assert.ok(!JSON.stringify(message).includes('REMOTO_NAO_EXIBIR'));
  assert.deepEqual(l.leaked, []);
});

test('consent is bound to actor, DM, application and preview; cancellation, expiry and ACK failure do not generate', async () => {
  const l = lab();
  await l.send(l.command(PROMPT, { context: 2, channel: { id: ROOM, type: 3 } }));
  assert.match(l.interactions.at(-1).data.content, /DM direta/);
  await l.send(l.command(PROMPT, { authorizing_integration_owners: { '1': ACTOR } }));
  assert.match(l.interactions.at(-1).data.content, /DM direta/);
  await l.send(l.command());
  for (const mutations of [
    { user: { id: OTHER } }, { message: { id: OTHER } },
    { channel: { id: OTHER, type: 1 }, channel_id: OTHER }, { application_id: OTHER },
  ]) await l.send(l.button('confirm', mutations));
  await l.send(l.button('cancel'));
  assert.match(l.edits.at(-1).content, /antes do envio/);
  await l.send(l.button('confirm'));
  await l.send(l.command());
  l.advance(60_001);
  await l.send(l.button('confirm'));
  await l.send(l.command());
  l.rejectAck();
  await l.send(l.button('confirm'));
  assert.deepEqual(l.submitted, []);
  assert.deepEqual(l.leaked, []);
});

test('rejects oversize, control characters and obvious credentials or links locally', async () => {
  const l = lab();
  for (const invalid of ['x'.repeat(401), '漢'.repeat(400) + 'x', 'https://example.invalid',
    'um contato a@evil.invalid', 'uma chave sk_abcd111', 'pessoa\u0000oculta', 'ligue 91234-1234', '  ']) {
    await l.send(l.command(invalid));
    assert.match(l.interactions.at(-1).data.content, /descrição fictícia/);
  }
  assert.equal(l.edits.length, 0);
  assert.equal(l.submitted.length, 0);
});

for (const [status, code, expected] of [
  [401, '', /credencial/], [402, '', /orçamento/], [403, '', /permissão/],
  [400, 'content_blocked', /recusou/], [422, '', /recusou/],
  [429, '', /limitou/], [500, '', /indisponível/],
]) {
  test(`provider HTTP ${status} produces a closed response and no retries`, async () => {
    const l = lab({ provider: () => Response.json({ error: { code, message: 'PRIVATE_REMOTE' } },
      { status, headers: { 'Retry-After': '90' } }) });
    await l.send(l.command());
    await l.send(l.button('confirm'));
    assert.match(l.edits.at(-1).content, expected);
    assert.ok(!JSON.stringify(l.edits).includes('PRIVATE_REMOTE'));
    assert.equal(l.submitted.length, 1);
    if (status === 429) {
      l.advance(61_000);
      await l.send(l.command());
      await l.send(l.button('confirm'));
      assert.equal(l.submitted.length, 1);
      assert.match(l.interactions.at(-1).data.content, /intervalo/);
    }
  });
}

for (const [label, reply, expected] of [
  ['URL only', () => Response.json({ data: [{ url: 'https://evil.invalid/image.jpg' }] }), /imagem válida/],
  ['MIME mismatch', () => imageReply('image/png'), /imagem válida/],
  ['bad raster with JPEG signature', () => imageReply('image/jpeg', '/9j/AAAA'), /imagem válida/],
  ['SVG', () => imageReply('image/svg+xml'), /imagem válida/],
  ['oversize geometry in a decodable PNG', () => imageReply('image/png', widePng()), /imagem válida/],
  ['non-JSON body', () => new Response(Buffer.from(JPEG, 'base64'), {
    headers: { 'Content-Type': 'image/jpeg' },
  }), /imagem válida/],
  ['noncanonical Base64', () => imageReply('image/jpeg', JPEG.replace(/./, '%')), /imagem válida/],
  ['large encoded file', () => imageReply('image/jpeg', 'A'.repeat(3_400_000)), /limite de tamanho/],
  ['oversize streaming response', () => new Response(new ReadableStream({
    start(controller) {
      for (let i = 0; i < 8; i++) controller.enqueue(Buffer.alloc(500_000));
      controller.close();
    },
  }), { headers: { 'Content-Type': 'application/json' } }), /limite de tamanho/],
  ['redirect', () => new Response(null, { status: 302, headers: { Location: 'https://evil.invalid' } }), /indisponível/],
]) {
  test(`rejects ${label} without downloading any provider link`, async () => {
    const l = lab({ provider: reply });
    await l.send(l.command());
    await l.send(l.button('confirm'));
    assert.equal(l.submitted.length, 1);
    assert.match(l.edits.at(-1).content, expected);
    assert.equal(l.edits.at(-1).file, undefined);
  });
}

function stalled(signal) {
  return new Promise((_, reject) => {
    signal.addEventListener('abort', () => reject(new Error('synthetic abort')), { once: true });
  });
}

test('timeout and explicit cancellation abort the transport without another generation', async () => {
  const closes = [];
  const timed = lab({ provider: ({ signal }) => stalled(signal), timeoutMs: 20 });
  await timed.send(timed.command());
  closes.push(timed.send(timed.button('confirm')));
  await sleep(35); // AbortSignal.timeout uses an unref'ed timer.
  await Promise.all(closes);
  assert.equal(timed.submitted.length, 1);
  assert.equal(timed.submitted[0].signal.aborted, true);
  assert.match(timed.edits.at(-1).content, /tempo de espera/);

  let start;
  const started = new Promise(resolve => { start = resolve; });
  const cancelled = lab({ provider: ({ signal }) => { start(); return stalled(signal); } });
  await cancelled.send(cancelled.command());
  const pending = cancelled.send(cancelled.button('confirm'));
  await started;
  await cancelled.send(cancelled.button('cancel'));
  await pending;
  assert.equal(cancelled.submitted.length, 1);
  assert.equal(cancelled.submitted[0].signal.aborted, true);
  assert.match(cancelled.edits.at(-1).content, /cancelada aqui/);
});

test('owner cooldown blocks repeat requests; other users cannot generate', async () => {
  const l = lab({ provider: () => Response.json({}, { status: 500 }) });
  await l.send(l.command());
  await l.send(l.button('confirm'));
  await l.send(l.command());
  assert.match(l.interactions.at(-1).data.content, /recente/);
  for (const id of [OTHER, '777777777777777777', '999999999999999999']) {
    await l.send(l.command(PROMPT, { user: { id } }));
    await l.send(l.button('confirm', { user: { id } }));
  }
  assert.equal(l.submitted.length, 1);
  assert.match(l.interactions.at(-1).data.content, /exclusivo do proprietário/);
});

const REF = '777777777777777777', REF2 = '888888888888888888';
const EDIT_MODEL = 'black-forest-labs/flux.2-klein-4b';
const FREE_KEY = { valid: true, type: 'secret', questPollenOnly: true, pollenBudget: 0.1,
  permissions: { models: [EDIT_MODEL, 'black-forest-labs/flux.1-schnell'] } };
const REF_CONFIG = { ...CONFIG, references: true };
const refAttachment = (id = REF, extra = {}) => ({
  id, size: Buffer.from(JPEG, 'base64').length, content_type: 'image/jpeg',
  url: `https://cdn.discordapp.com/attachments/${ROOM}/${id}/PRIVATE_NAME.jpg?ex=fixture`, ...extra,
});
function attached(l, refs = [refAttachment()]) {
  return l.command(PROMPT, { data: {
    name: 'imagem', type: 1,
    options: [{ name: 'prompt', type: 3, value: PROMPT },
      ...refs.map((r, i) => ({ name: i ? 'referencia2' : 'referencia', type: 11, value: r.id }))],
    resolved: { attachments: Object.fromEntries(refs.map(r => [r.id, r])) },
  } });
}
function refLab({ key = FREE_KEY, cdn, provider, enabled = true } = {}) {
  const lookups = [];
  const l = lab({ config: enabled ? REF_CONFIG : CONFIG, provider, referenceFetch: async (url, options) => {
    lookups.push(url);
    assert.equal(options.redirect, 'error');
    if (url === 'https://gen.pollinations.ai/account/key') {
      assert.equal(options.headers.Authorization, 'Bearer sk_fixture_not_a_real_key');
      return Response.json(key);
    }
    assert.ok(['cdn.discordapp.com', 'media.discordapp.net'].includes(new URL(url).hostname));
    assert.equal(options.headers, undefined);
    return cdn ? cdn() : new Response(Buffer.from(JPEG, 'base64'), { headers: { 'Content-Type': 'image/jpeg' } });
  } });
  return { ...l, lookups };
}

test('references are opt-in and consent precedes all attachment downloads and generation', async () => {
  const off = refLab({ enabled: false });
  await off.worker.imageGeneration.register(APP);
  assert.deepEqual(off.registrations[0].options.map(x => x.name), ['prompt']);
  await off.send(attached(off));
  assert.deepEqual(off.lookups, []);
  assert.equal(off.edits.length, 0);
  const l = refLab();
  await l.worker.imageGeneration.register(APP);
  assert.deepEqual(l.registrations[0].options.map(x => [x.name, x.type]), [['prompt', 3], ['referencia', 11], ['referencia2', 11]]);
  await l.send(attached(l, [refAttachment(), refAttachment(REF2)]));
  assert.match(l.edits[0].content, /anexos selecionados/);
  assert.deepEqual(l.lookups, []);
  assert.equal(l.submitted.length, 0);
  await l.send(l.button('confirm'));
  assert.equal(l.lookups.length, 3);
  assert.equal(l.submitted.length, 1);
  const [{ url, body }] = l.submitted;
  assert.equal(url, 'https://gen.pollinations.ai/v1/images/edits');
  assert.equal(body.model, EDIT_MODEL);
  assert.equal(body.prompt, PROMPT);
  assert.equal(body.safe, 'privacy,secrets,sexual,violence,shield');
  assert.equal(body.image.length, 2);
  for (const item of body.image) {
    assert.deepEqual(Object.keys(item), ['image_url']);
    assert.match(item.image_url, /^data:image\/jpeg;base64,/);
  }
  assert.doesNotMatch(JSON.stringify(body), /cdn\.discord|PRIVATE_NAME|\?ex=/);
  assert.equal(l.edits.at(-1).file?.type, 'image/jpeg');
  assert.deepEqual(l.leaked, []);
});

test('cancelled and unverified reference interactions do not fetch files', async () => {
  for (const ref of [
    refAttachment(REF, { url: 'https://else.invalid/image' }),
    refAttachment(REF, { url: refAttachment(REF2).url }),
    refAttachment(REF, { url: refAttachment().url.replace(ROOM, OTHER) }),
    refAttachment(REF, { size: 2_500_001 }),
    refAttachment(REF, { content_type: 'image/svg+xml' }),
  ]) {
    const l = refLab();
    await l.send(attached(l, [ref]));
    assert.equal(l.edits.length, 0);
    assert.deepEqual(l.lookups, []);
  }
  const l = refLab();
  await l.send(attached(l));
  await l.send(l.button('confirm', { user: { id: OTHER } }));
  await l.send(l.button('cancel'));
  assert.deepEqual(l.lookups, []);
  assert.equal(l.submitted.length, 0);
});

test('provider must attest Quest-only and model scope before any reference leaves Discord', async () => {
  for (const [key, reason] of [
    [{ ...FREE_KEY, questPollenOnly: false }, /créditos grátis/],
    [{ ...FREE_KEY, questPollenOnly: undefined }, /créditos grátis/],
    [{ ...FREE_KEY, pollenBudget: 0 }, /orçamento/],
    [{ ...FREE_KEY, permissions: { models: ['black-forest-labs/flux.1-schnell'] } }, /permissão/],
  ]) {
    const l = refLab({ key });
    await l.send(attached(l));
    await l.send(l.button('confirm'));
    assert.deepEqual(l.lookups, ['https://gen.pollinations.ai/account/key']);
    assert.equal(l.submitted.length, 0);
    assert.match(l.edits.at(-1).content, reason);
  }
});

test('reference download and provider failure do not downgrade or retry', async () => {
  for (const [cdn, provider, expected, count] of [
    [() => new Response(null, { status: 404 }), undefined, /anexos/, 0],
    [() => new Response('<html/>'), undefined, /anexos/, 0],
    [undefined, () => Response.json({ error: { code: 'INSUFFICIENT_BALANCE' } }, { status: 402 }), /saldo/, 1],
  ]) {
    const l = refLab({ cdn, provider });
    await l.send(attached(l));
    await l.send(l.button('confirm'));
    assert.equal(l.submitted.length, count);
    assert.ok(l.submitted.every(x => x.url.endsWith('/images/edits')));
    assert.match(l.edits.at(-1).content, expected);
  }
});

test('bare text in the pilot still uses Schnell and requires Quest-only', async () => {
  const l = refLab();
  await l.send(l.command());
  await l.send(l.button('confirm'));
  assert.deepEqual(l.lookups, ['https://gen.pollinations.ai/account/key']);
  assert.equal(l.submitted[0].url, 'https://gen.pollinations.ai/v1/images/generations');
  assert.equal(l.submitted[0].body.model, 'black-forest-labs/flux.1-schnell');
  assert.ok(!('image' in l.submitted[0].body));
});

test('reference output strips embedded metadata before transmission', async () => {
  const raw = Buffer.from(JPEG, 'base64');
  const text = Buffer.from('PRIVATE_GPS_AND_AUTHOR_COMMENT');
  const com = Buffer.from([0xff, 0xfe, 0, text.length + 2]);
  const withMetadata = Buffer.concat([raw.subarray(0, 2), com, text, raw.subarray(2)]);
  const l = refLab({ cdn: () => new Response(withMetadata) });
  await l.send(attached(l, [refAttachment(REF, { size: withMetadata.length })]));
  await l.send(l.button('confirm'));
  assert.equal(l.submitted.length, 1);
  const encoded = l.submitted[0].body.image[0].image_url.split(',')[1];
  assert.equal(Buffer.from(encoded, 'base64').includes(text), false);
});

test('resolved ephemeral PNG without MIME reaches the edit only after owner consent', async () => {
  const png = Buffer.from(widePng(), 'base64');
  for (const scope of [APP, ROOM]) {
    const l = refLab({ cdn: () => new Response(png) });
    const url = `https://cdn.discordapp.com/ephemeral-attachments/${scope}/${REF}/24%20Sem%20Título.png?ex=fixture`;
    await l.send(attached(l, [refAttachment(REF, {
      url, content_type: undefined, filename: '24 Sem Título.PNG', size: png.length,
    })]));
    assert.match(l.edits[0].content, /anexos selecionados/);
    assert.equal(l.lookups.length, 0);
    await l.send(l.button('confirm'));
    assert.equal(l.submitted.length, 1);
    assert.equal(l.submitted[0].body.image.length, 1);
    assert.doesNotMatch(JSON.stringify(l.submitted[0].body), /discordapp|Título/);
  }
});

test('ephemeral reference rejects unrelated scopes, wrong IDs and unexpected MIME or bytes', async () => {
  for (const [scope, id, content_type] of [[OTHER, REF], [APP, REF2], [APP, REF, 'image/svg+xml']]) {
    const l = refLab();
    await l.send(attached(l, [refAttachment(REF, {
      url: `https://cdn.discordapp.com/ephemeral-attachments/${scope}/${id}/fixture.png`,
      filename: 'fixture.png', content_type,
    })]));
    assert.match(l.interactions.at(-1).data.content, /validar os anexos/);
    assert.equal(l.lookups.length, 0);
  }
  const l = refLab();
  await l.send(attached(l, [refAttachment(REF, { content_type: undefined, filename: 'not-a-png.png' })]));
  await l.send(l.button('confirm'));
  assert.match(l.edits.at(-1).content, /baixar ou ler os anexos/);
  assert.equal(l.submitted.length, 0);
});

const signedCdnQuery = `ex=68dc7ce1&is=68db2b61&hm=${'ab'.repeat(32)}&`;

test('ephemeral CDN scope need not equal DM or application, and the native proxy can supply the same attachment', async () => {
  const png = Buffer.from(widePng(), 'base64');
  const path = `/ephemeral-attachments/${OTHER}/${REF}/24%20Arte.png?${signedCdnQuery}`;
  const primary = 'https://cdn.discordapp.com' + path;
  const proxy = 'https://media.discordapp.net' + path;
  for (const [url, proxy_url, expected] of [[primary, proxy, primary], [undefined, proxy, proxy]]) {
    const l = refLab({ cdn: () => new Response(png) });
    await l.send(attached(l, [refAttachment(REF, {
      url, proxy_url, ephemeral: true, filename: '24 Arte.png', content_type: 'image/png', size: png.length,
    })]));
    assert.match(l.edits[0].content, /anexos selecionados/);
    assert.deepEqual(l.lookups, []);
    await l.send(l.button('confirm'));
    assert.equal(l.lookups[1], expected);
    assert.equal(l.submitted.length, 1);
    assert.match(l.submitted[0].url, /\/images\/edits$/);
    assert.doesNotMatch(JSON.stringify(l.submitted[0].body), /discordapp|24%20Arte/);
  }
});

test('media proxy cannot substitute another attachment, conversation, origin or unsigned opaque scope', async () => {
  const origin = 'https://media.discordapp.net';
  const cases = [
    [origin, `/attachments/${OTHER}/${REF}/a.png`, 'CHANNEL'],
    [origin, `/ephemeral-attachments/${OTHER}/${REF2}/a.png?${signedCdnQuery}`, 'ATTACHMENT_ID'],
    [origin, `/ephemeral-attachments/${OTHER}/${REF}/a.png`, 'EPHEMERAL_SIGNATURE'],
    [origin, `/ephemeral-attachments/${OTHER}/${REF}/a.png?${signedCdnQuery}ex=deadbeef`, 'EPHEMERAL_SIGNATURE'],
    ['https://example.invalid', `/ephemeral-attachments/${OTHER}/${REF}/a.png?${signedCdnQuery}`, 'ORIGIN'],
  ];
  for (const [host, path, reason] of cases) {
    const l = refLab();
    const diagnostics = [];
    l.worker.imageGeneration.report = (...args) => diagnostics.push(args);
    await l.send(attached(l, [refAttachment(REF, { url: undefined, proxy_url: host + path, ephemeral: true })]));
    assert.match(l.interactions.at(-1).data.content, /REF_URL/);
    assert.deepEqual(l.lookups, []);
    assert.deepEqual(diagnostics.at(-1), ['POLLINATIONS_REFERENCE_URL_DETAIL', `primary=MISSING_OR_LENGTH proxy=${reason}`]);
  }
});

test('reference rejection codes distinguish Discord metadata failures without leaking it', async () => {
  const privateValue = 'PRIVATE_SIGNED_VALUE';
  const valid = () => refAttachment(REF, { filename: 'PRIVATE_FILENAME.png' });
  for (const [code, mutate] of [
    ['REF_DISABLED', () => {}],
    ['REF_OPTION', d => { d.options[1].type = 3; d.options[1].value = privateValue; }],
    ['REF_MISSING', d => { delete d.resolved.attachments[REF]; }],
    ['REF_ID', d => { d.resolved.attachments[REF].id = REF2; }],
    ['REF_TYPE', d => { d.resolved.attachments[REF].content_type = `image/${privateValue}`; }],
    ['REF_SIZE', d => { d.resolved.attachments[REF].size = 2_500_001; }],
    ['REF_URL', d => { d.resolved.attachments[REF].url = `https://example.invalid/${privateValue}`; }],
  ]) {
    const l = refLab({ enabled: code !== 'REF_DISABLED' });
    const diagnostics = [];
    l.worker.imageGeneration.report = (...args) => diagnostics.push(args);
    const packet = attached(l, [valid()]);
    mutate(packet.data);
    await l.send(packet);
    assert.deepEqual(diagnostics, [
      ['POLLINATIONS_REFERENCE_REJECTED', `code=${code}`],
      ...(code === 'REF_URL' ? [['POLLINATIONS_REFERENCE_URL_DETAIL', 'primary=ORIGIN proxy=MISSING_OR_LENGTH']] : []),
    ]);
    assert.match(l.interactions.at(-1).data.content, new RegExp(code));
    assert.equal(l.interactions.at(-1).data.flags, 64);
    assert.doesNotMatch(JSON.stringify([diagnostics, l.interactions]), /PRIVATE_|fixture_token|2_500_001/);
    assert.deepEqual(l.lookups, []);
    assert.equal(l.submitted.length, 0);
    assert.equal(l.edits.length, 0);
  }
});
