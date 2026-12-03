import assert from 'node:assert/strict';
import test from 'node:test';
import { nativeQuotedSticker } from '../workers/discord/quoted-sticker.mjs';
import { DiscordWorker } from '../workers/discord/worker.mjs';

const ids = {
  actor: '100000000000000001', chat: '100000000000000002', guild: '100000000000000003',
  current: '100000000000000004', original: '100000000000000005', asset: '100000000000000006',
  bot: '100000000000000007',
};

function packet() {
  return {
    id: ids.current, channel_id: ids.chat, guild_id: ids.guild, author: { id: ids.actor },
    mentions: [{ id: ids.bot }], content: 'Qual é a expressão dessa figurinha @Amora?',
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
    const gif = packet();
    gif.referenced_message.sticker_items[0].format_type = 4;
    await worker.deliverNormalized(gif);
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
