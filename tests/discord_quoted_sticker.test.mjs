import assert from 'node:assert/strict';
import test from 'node:test';
import { inspectNativeQuotedSticker, nativeQuotedSticker } from '../workers/discord/quoted-sticker.mjs';
import { DiscordWorker } from '../workers/discord/worker.mjs';

const ids = {
  actor: '100000000000000001', chat: '100000000000000002', guild: '100000000000000003',
  current: '100000000000000004', original: '100000000000000005', asset: '100000000000000006',
  bot: '100000000000000007',
};

function packet() {
  return {
    id: ids.current, channel_id: ids.chat, guild_id: ids.guild, author: { id: ids.actor },
    mentions: [{ id: ids.bot }], content: '<@100000000000000007> amora veja essa figurinha',
    message_reference: { type: 0, channel_id: ids.chat, message_id: ids.original },
    referenced_message: {
      id: ids.original, channel_id: ids.chat, author: { id: ids.actor },
      sticker_items: [{ id: ids.asset, format_type: 1, name: 'Kkk1' }],
    },
  };
}

test('uses only native same-author same-channel sticker ref and does not carry its guessed name', () => {
  assert.deepEqual(nativeQuotedSticker(packet(), ids.bot), {
    source_message_id: ids.original, source_actor_id: ids.actor, channel_id: ids.chat,
    guild_id: ids.guild, sticker_id: ids.asset, format_type: 1,
  });
  for (const text of ['@Amora, o que aparece nessa figurinha?', '@Amora, vê essa figurinha?']) {
    assert.equal(nativeQuotedSticker({ ...packet(), content: text }, ids.bot).sticker_id, ids.asset);
  }
  const mutations = [
    x => { x.referenced_message = null; },
    x => { x.referenced_message.author.id = ids.bot; },
    x => { x.referenced_message.edited_timestamp = '2026-12-03T01:42:00Z'; },
    x => { x.referenced_message.channel_id = ids.guild; },
    x => { x.referenced_message.guild_id = ids.chat; },
    x => { x.message_reference.type = 1; },
    x => { x.message_reference.message_id = ids.asset; },
    x => { x.mentions = []; },
    x => { x.content = 'Obrigado pela figurinha!'; },
    x => { x.content = 'Não veja essa figurinha'; },
    x => { x.content = 'Eu vi essa figurinha'; },
    x => { x.referenced_message.sticker_items.push({id: ids.bot, format_type: 1}); },
  ];
  for (const mutate of mutations) {
    const edited = packet();
    mutate(edited);
    assert.equal(nativeQuotedSticker(edited, ids.bot), null);
  }
});

test('real worker delivery attaches the one narrowly authorized reference only when enabled', async () => {
  const before = process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
  const envelopes = [];
  const worker = new DiscordWorker({
    token: 'test', core: { inbound: async m => { envelopes.push(m); return {}; } },
    rest: { request: async () => ({}) }, remoteProcessingAllowed: false,
  });
  worker.botUserId = ids.bot;
  try {
    delete process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
    await worker.deliverNormalized(packet());
    process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = '1';
    await worker.deliverNormalized(packet());
    assert.equal(envelopes.length, 2);
    assert.equal(envelopes[0].quoted_sticker, undefined);
    assert.equal(envelopes[1].quoted_sticker.sticker_id, ids.asset);
    assert.equal(envelopes[1].quoted_sticker.image, undefined);
    assert.equal(JSON.stringify(envelopes[1]).includes('Kkk1'), false);
  } finally {
    if (before === undefined) delete process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
    else process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = before;
  }
});

test('opted-in worker fetches only the sticker CDN PNG with bounded body and no redirects', async () => {
  const prior = process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
  const priorFetch = globalThis.fetch;
  const bytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC3sAAAAASUVORK5CYII=', 'base64');
  const received = [];
  let calls = 0;
  const worker = new DiscordWorker({
    token: 'test', core: { inbound: async m => { received.push(m); return {}; } },
    rest: { request: async () => ({}) }, remoteProcessingAllowed: true,
  });
  worker.botUserId = ids.bot;
  process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = '1';
  globalThis.fetch = async (url, options) => {
    assert.equal(url, 'https://cdn.discordapp.com/stickers/' + ids.asset + '.png');
    assert.equal(options.redirect, 'error');
    assert.ok(options.signal instanceof AbortSignal);
    calls += 1;
    return new Response(bytes, { status: 200, headers: { 'content-type': 'image/png' } });
  };
  try {
    const good = packet();
    good.referenced_message.sticker_items[0].url = 'https://example.invalid/not-used';
    await worker.deliverNormalized(good);
    const lottie = packet();
    lottie.referenced_message.sticker_items[0].format_type = 3;
    await worker.deliverNormalized(lottie);
    assert.equal(calls, 1);
    assert.equal(received[0].quoted_sticker.image.content_base64, bytes.toString('base64'));
    assert.equal(received[0].quoted_sticker.image.source_url, undefined);
    assert.equal(received[1].quoted_sticker.image, undefined);
  } finally {
    if (prior === undefined) delete process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
    else process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = prior;
    globalThis.fetch = priorFetch;
  }
});

test('official wire shape allows omitted guild and exact local Gateway fallback, never null or edited sources', async () => {
  const original = packet();
  original.type = 19;
  delete original.message_reference.guild_id;
  const target = original.referenced_message;
  delete original.referenced_message;
  const runtime = { state: (channel, id) => channel === ids.chat && id === ids.original
    ? { message: target, revision: 1 } : null };
  assert.equal(inspectNativeQuotedSticker(original, ids.bot).reason, 'SOURCE_NOT_INCLUDED_OR_OBSERVED');
  assert.equal(inspectNativeQuotedSticker(original, ids.bot, runtime).reason, 'LOCAL_GATEWAY_BOUND');
  assert.equal(inspectNativeQuotedSticker(
    { ...original, referenced_message: null }, ids.bot, runtime,
  ).reason, 'SOURCE_DELETED_OR_CHANGED');
  assert.equal(inspectNativeQuotedSticker(original, ids.bot, {
    state: () => ({ message: target, revision: 2 }),
  }).reason, 'SOURCE_DELETED_OR_CHANGED');
  const envelopes = [];
  const worker = new DiscordWorker({
    token: 'test', core: { inbound: async value => { envelopes.push(value); return {}; } },
    rest: { request: async () => { assert.fail('must not fetch other messages'); } },
    runtime, remoteProcessingAllowed: false,
  });
  worker.botUserId = ids.bot;
  const prior = process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
  process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = '1';
  try {
    await worker.deliverNormalized(original);
    assert.equal(envelopes[0].quoted_sticker.sticker_id, ids.asset);
    assert.equal(envelopes[0].reply_to_author_identifiers[0].external_actor_id, ids.actor);
  } finally {
    if (prior === undefined) delete process.env.AMORA_DISCORD_QUOTED_STICKER_VISION;
    else process.env.AMORA_DISCORD_QUOTED_STICKER_VISION = prior;
  }
});

test('one current native sticker binds a direct mention and a verified reply without ping', async () => {
  const payloads = [];
  const dualFlag = 'AMORA_DISCORD_CURRENT_STICKER_VISION';
  const quotedFlag = 'AMORA_DISCORD_QUOTED_STICKER_VISION';
  const priorFlags = [process.env[dualFlag], process.env[quotedFlag]];
  process.env[dualFlag] = '1';
  process.env[quotedFlag] = '1';
  const worker = new DiscordWorker({
    token: 'test', core: { inbound: async value => { payloads.push(value); return {}; } },
    rest: { request: async () => { assert.fail('must not fetch other messages'); } },
    remoteProcessingAllowed: false,
  });
  worker.botUserId = ids.bot;
  const direct = packet();
  direct.sticker_items = direct.referenced_message.sticker_items;
  delete direct.message_reference;
  delete direct.referenced_message;
  const reply = {
    ...direct, type: 19, mentions: [],
    message_reference: { type: 0, channel_id: ids.chat, message_id: ids.original },
    referenced_message: { id: ids.original, channel_id: ids.chat, author: { id: ids.bot, bot: true } },
  };
  try {
    await worker.deliverNormalized(direct);
    await worker.deliverNormalized(reply);
    await worker.deliverNormalized(packet()); // quoted path stands
    await worker.deliverNormalized({ ...reply, referenced_message: {
      ...reply.referenced_message, channel_id: ids.guild,
    } });
    await worker.deliverNormalized({ ...direct, attachments: [{ id: ids.original, filename: 'other.png' }] });
    delete process.env[dualFlag];
    await worker.deliverNormalized(direct);
    assert.equal(payloads[0].current_sticker.source_message_id, ids.current);
    assert.equal(payloads[0].current_sticker.sticker_id, ids.asset);
    assert.equal(payloads[0].quoted_sticker, undefined);
    assert.equal(payloads[1].mentions_amora, false);
    assert.equal(payloads[1].reply_to_amora, true);
    assert.equal(payloads[1].current_sticker.source_message_id, ids.current);
    assert.equal(payloads[2].quoted_sticker.source_message_id, ids.original);
    assert.equal(payloads[3].current_sticker, undefined);
    assert.equal(payloads[4].current_sticker, undefined);
    assert.equal(payloads[5].current_sticker, undefined);
    assert.equal(payloads[0].current_sticker.image, undefined);
  } finally {
    [dualFlag, quotedFlag].forEach((flag, i) => {
      if (priorFlags[i] === undefined) delete process.env[flag];
      else process.env[flag] = priorFlags[i];
    });
  }
});

test('Gateway accepts literal Amora with exactly current or cited PNG without fabricating a ping', async (t) => {
  const flags = ['AMORA_DISCORD_QUOTED_STICKER_VISION', 'AMORA_DISCORD_CURRENT_STICKER_VISION'];
  const prior = flags.map(flag => process.env[flag]);
  const fetchBefore = globalThis.fetch;
  const bytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC3sAAAAASUVORK5CYII=', 'base64');
  const inbound = [];
  const worker = new DiscordWorker({
    token: 'test', core: { inbound: async m => { inbound.push(m); return {}; } },
    rest: { request: async () => { assert.fail('no Discord REST read'); } },
    remoteProcessingAllowed: true,
  });
  worker.botUserId = ids.bot;
  const cited = { ...packet(), type: 19, mentions: [], content: 'Amora, o que tu vê nessa figurinha?' };
  const same = { ...cited, id: ids.original, type: 0, content: '  Amora, o que você vê nesta figurinha?',
    message_reference: undefined, referenced_message: undefined, sticker_items: cited.referenced_message.sticker_items };
  const requests = [];
  globalThis.fetch = async (url) => {
    requests.push(url);
    return new Response(bytes, { headers: { 'content-type': 'image/png' } });
  };
  try {
    for (const flag of flags) delete process.env[flag];
    await worker.handleMessageCreate({ ...cited, id: '100000000000000020' });
    assert.equal(inbound[0].quoted_sticker, undefined);
    assert.equal(requests.length, 0);
    for (const flag of flags) process.env[flag] = '1';
    await worker.handleMessageCreate(cited);
    await worker.handleMessageCreate(same);
    assert.equal(inbound[1].quoted_sticker.source_message_id, ids.original);
    assert.equal(inbound[2].current_sticker.source_message_id, same.id);
    for (const [index, field] of [[1, 'quoted_sticker'], [2, 'current_sticker']]) {
      assert.equal(inbound[index].mentions_amora, false);
      assert.equal(inbound[index].reply_to_amora, false);
      assert.equal(inbound[index][field].image.content_base64, bytes.toString('base64'));
    }
    for (const [index, [field, message]] of [
      ['quoted_sticker', cited], ['current_sticker', same],
    ].entries()) {
      await t.test(`infinitive ver with ${field}`, async () => {
        const content = 'Amora ver essa figurinha';
        const send = (offset, text) => worker.handleMessageCreate({
          ...message, id: String(100000000000000050n + BigInt(index * 3 + offset)), content: text,
        });
        const downloads = requests.length;
        process.env[flags[0]] = '0';
        await send(0, content);
        assert.equal(inbound.at(-1)[field], undefined);
        process.env[flags[0]] = '1';
        await send(1, 'ver essa figurinha');
        assert.equal(inbound.at(-1)[field], undefined);
        assert.equal(requests.length, downloads);
        await send(2, content);
        assert.equal(inbound.at(-1)[field]?.image.content_base64, bytes.toString('base64'));
        assert.equal(requests.length, downloads + 1);
      });
    }
    for (const [i, patch] of [
      { content: 'Eu perguntei a Amora sobre a expressão da figurinha' },
      { content: 'Amorax vê essa figurinha' },
      { content: 'Amora, obrigada pela figurinha!' },
      { content: 'Amora, o que tu vêem nessa figurinha?' },
      { mentions: [{ id: ids.original }] },
      { referenced_message: { ...cited.referenced_message, author: { id: ids.original } } },
      { sticker_items: cited.referenced_message.sticker_items },
    ].entries()) {
      await worker.handleMessageCreate({ ...cited, ...patch, id: String(100000000000000030n + BigInt(i)) });
      assert.equal(inbound.at(-1).quoted_sticker, undefined);
      assert.equal(inbound.at(-1).current_sticker, undefined);
    }
    assert.deepEqual(requests, Array(4).fill('https://cdn.discordapp.com/stickers/' + ids.asset + '.png'));
  } finally {
    for (const [i, flag] of flags.entries()) {
      if (prior[i] === undefined) delete process.env[flag];
      else process.env[flag] = prior[i];
    }
    globalThis.fetch = fetchBefore;
  }
});

test('owner DM sticker-only and same-author native reply reach vision with exact pixels', async () => {
  const priorFetch = globalThis.fetch;
  const before = process.env.AMORA_DISCORD_DM_STICKER_VISION;
  delete process.env.AMORA_DISCORD_DM_STICKER_VISION;
  const bytes = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC3sAAAAASUVORK5CYII=', 'base64');
  const received = [];
  let verified = true, downloads = 0;
  const worker = new DiscordWorker({
    token: 'test', core: {
      presenceControl: async input => {
        assert.equal(input.verifyDiscordOwner, true);
        assert.equal(input.senderIdentifiers[0].external_actor_id, ids.actor);
        return { verified_discord_owner: verified };
      },
      inbound: async m => { received.push(m); return {}; },
    },
    rest: { request: async () => ({}) }, remoteProcessingAllowed: true,
  });
  worker.botUserId = ids.bot;
  globalThis.fetch = async (url, options) => {
    assert.equal(url, 'https://cdn.discordapp.com/stickers/' + ids.asset + '.png');
    assert.equal(options.redirect, 'error');
    downloads++;
    return new Response(bytes, { status: 200, headers: { 'content-type': 'image/png' } });
  };
  const group = packet();
  const direct = { ...group.referenced_message, content: '', mentions: [] };
  const cited = { ...group, guild_id: undefined, mentions: [], content: 'O que tu vê aqui?' };
  try {
    await worker.deliverNormalized(direct);
    assert.equal(received[0].current_sticker.guild_id, null);
    assert.equal(received[0].current_sticker.source_message_id, direct.id);
    assert.equal(received[0].current_sticker.image.content_base64, bytes.toString('base64'));
    await worker.deliverNormalized(cited);
    assert.equal(received[1].quoted_sticker.source_message_id, direct.id);
    assert.equal(received[1].quoted_sticker.image.content_base64, bytes.toString('base64'));
    await worker.deliverNormalized({ ...cited, referenced_message: { ...direct, channel_id: ids.guild } });
    await worker.deliverNormalized({ ...cited, referenced_message: { ...direct, author: { id: ids.bot, bot: true } } });
    await worker.deliverNormalized({ ...cited, attachments: [{ id: ids.guild, content_type: 'text/plain' }] });
    verified = false;
    await worker.deliverNormalized(direct);
    assert.equal(received.at(-1).current_sticker, undefined);
    assert.equal(downloads, 2);
    verified = true;
    process.env.AMORA_DISCORD_DM_STICKER_VISION = '0';
    await worker.deliverNormalized(direct);
    assert.equal(downloads, 2);
  } finally {
    if (before === undefined) delete process.env.AMORA_DISCORD_DM_STICKER_VISION;
    else process.env.AMORA_DISCORD_DM_STICKER_VISION = before;
    globalThis.fetch = priorFetch;
  }
});
