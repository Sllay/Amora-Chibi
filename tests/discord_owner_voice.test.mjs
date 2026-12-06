import assert from 'node:assert/strict';
import test from 'node:test';
import { DiscordWorker } from '../workers/discord/worker.mjs';
import { collectDiscordVoiceNote } from '../workers/discord/incoming-voice.mjs';
import { DiscordExpressionWorker } from '../workers/discord/expression-worker.mjs';
import { MessagingCoreClient } from '../workers/common/core-client.mjs';

const item = {
  id: '12345678-0123-4123-8123-123456789012', platform: 'discord',
  target_entity_id: 'PERSON_BK', conversation_id: '123456789012345678',
  source_message_id: '123456789012345670', reply_to_message_id: '123456789012345670',
  text: 'O mar guarda histórias.',
  metadata: { discord_owner_voice_v1: true, discord_voice_lease: '2026-12-03T09:00:00+00:00' },
};
const bytes = Buffer.alloc(46);
bytes.write('RIFF');
bytes.write('WAVE', 8);
const sent = { id: '123456789012345698', channel_id: item.conversation_id };

function setup(t, { fetchAudio = async () => bytes, request, valid = () => true, enabled = '1' } = {}) {
  const before = process.env.AMORA_DISCORD_OWNER_VOICE;
  process.env.AMORA_DISCORD_OWNER_VOICE = enabled;
  t.after(() => {
    if (before === undefined) delete process.env.AMORA_DISCORD_OWNER_VOICE;
    else process.env.AMORA_DISCORD_OWNER_VOICE = before;
  });
  const calls = [];
  const voice = [];
  const worker = new DiscordWorker({
    token: 'fixture', core: {
      async discordVoiceAttachment(...params) {
        voice.push(params);
        return fetchAudio(...params);
      },
    }, rest: { async request(path, options) {
      calls.push([path, options]);
      if (request) return request(path, options);
      return { ...sent, attachments: options.multipart ? [
        { id: 'asset', filename: 'amora-voz.wav', size: bytes.length },
      ] : [] };
    } },
  });
  worker.runtime.validateOutbound = () => valid() ? { ok: true, reason: 'SOURCE_CURRENT' }
    : { ok: false, reason: 'SOURCE_REVISION_CHANGED' };
  worker.runtime.rememberBotMessage = () => {};
  return { worker, calls, voice };
}

test('upload is one enclosed WAV in the same private reply, with checked Discord receipt', async (t) => {
  const { worker, calls, voice } = setup(t);
  assert.equal(await worker.sendVoiceOutbound(item), sent.id);
  assert.deepEqual(voice, [[item.id, item.metadata.discord_voice_lease]]);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], `/channels/${item.conversation_id}/messages`);
  const options = calls[0][1];
  assert.equal(options.maxAttempts, 1);
  const payload = JSON.parse(options.multipart.get('payload_json'));
  assert.equal(payload.message_reference.message_id, item.source_message_id);
  assert.equal(payload.content, undefined);
  assert.equal(payload.enforce_nonce, true);
  assert.deepEqual(payload.allowed_mentions.parse, []);
  assert.equal(options.multipart.get('files[0]').type, 'audio/wav');
});

test('explicit tool disable or definitive Fish error becomes truthful text', async (t) => {
  const { worker, calls } = setup(t, { fetchAudio: async () => { throw { status: 503 }; } });
  assert.equal(await worker.sendVoiceOutbound(item), sent.id);
  assert.equal(calls.length, 1);
  assert.match(calls[0][1].body.content, /Não consegui enviar o áudio.*\n\nO mar guarda histórias/);
  assert.equal(calls[0][1].multipart, undefined);
});

test('uncertain Discord upload never sends another message or fallback', async (t) => {
  const { worker, calls } = setup(t, { request: async () => { throw { status: 502, retryable: true }; } });
  await assert.rejects(worker.sendVoiceOutbound(item), (error) => error.status === 502);
  assert.equal(calls.length, 1);
});

test('edit or deletion during synthesis cancels upload and text', async (t) => {
  let valid = true;
  const { worker, calls } = setup(t, { valid: () => valid, fetchAudio: async () => {
    valid = false;
    return bytes;
  } });
  await assert.rejects(worker.sendVoiceOutbound(item), { code: 'DISCORD_VOICE_SOURCE_STALE' });
  assert.equal(calls.length, 0);
});

test('worker-flag-disabled compatibility does not request audio', async (t) => {
  const { worker, calls, voice } = setup(t, { enabled: '0' });
  await worker.sendVoiceOutbound(item);
  assert.equal(voice.length, 0);
  assert.equal(calls.length, 1);
  assert.match(calls[0][1].body.content, /Vai em texto/);
});

test('Core client checks declared WAV length and does not follow redirects', async (t) => {
  const client = new MessagingCoreClient({ baseUrl: 'https://core.example',
    token: 'messaging-fixture-very-long-token-not-secret', platform: 'discord' });
  const before = globalThis.fetch;
  t.after(() => { globalThis.fetch = before; });
  let contentLength = bytes.length;
  globalThis.fetch = async (url, options) => {
    assert.match(url, /\/discord-voice$/);
    assert.equal(options.redirect, 'error');
    assert.equal(options.method, 'POST');
    assert.deepEqual(JSON.parse(options.body), { account_scope: 'primary', lease: 'lease' });
    return new Response(bytes, {
      headers: { 'content-length': String(contentLength), 'content-type': 'audio/wav' },
    });
  };
  assert.deepEqual(Buffer.from(await client.discordVoiceAttachment(item.id, 'lease')), bytes);
  contentLength -= 1;
  await assert.rejects(client.discordVoiceAttachment(item.id, 'lease'), /DISCORD_VOICE_BINARY_INVALID/);
});

const ownerId = '111111111111111111';
const channel = '111111111111111112';
const asset = '111111111111111113';
const data = Buffer.alloc(100, 0);
data.write('OggS');
const voice = { id:'111111111111111114', channel_id:channel,
  author:{id:ownerId}, content:'', flags:1<<13,
  attachments:[{id:asset, content_type:'audio/ogg; codecs=opus', size:data.length,
    duration_secs:1, url:`https://cdn.discordapp.com/attachments/${channel}/${asset}/voice-message.ogg?ex=1`}] };

test('only native same-channel voice from the selected owner can download', async () => {
  let calls = 0;
  const fetchImpl = async (url, opts) => {
    calls++;
    assert.equal(url.hostname, 'cdn.discordapp.com');
    assert.equal(opts.redirect, 'error');
    assert.equal(opts.headers, undefined);
    return new Response(data);
  };
  assert.deepEqual(await collectDiscordVoiceNote(voice,{ownerId,fetchImpl}), {
    attachment_id:asset, duration_seconds:1, content_base64:data.toString('base64'),
  });
  for (const invalid of [{...voice, guild_id:channel}, {...voice, flags:0}, {...voice, author:{id:channel}}]) {
    assert.equal(await collectDiscordVoiceNote(invalid, {ownerId,fetchImpl}), null);
  }
  for (const patch of [{url:'https://evil.example/voice.ogg'},
      {url:`https://cdn.discordapp.com/attachments/${asset}/${asset}/voice.ogg`},
      {duration_secs:61}, {size:2*1024*1024}]) {
    const invalid = {...voice, attachments:[{...voice.attachments[0], ...patch}]};
    assert.deepEqual(await collectDiscordVoiceNote(invalid, {ownerId,fetchImpl}), {attachment_id:asset});
  }
  assert.equal(calls, 1);
  assert.deepEqual(await collectDiscordVoiceNote(voice, {
    ownerId, fetchImpl: async () => new Response(Buffer.alloc(101)),
  }), {attachment_id:asset});
});

test('actual entry worker does not let a later DM pass an audio awaiting its CDN', async (t) => {
  const env = {...process.env};
  const originalFetch = globalThis.fetch;
  process.env.AMORA_DISCORD_DM_AUDIO = '1';
  process.env.AMORA_DISCORD_DM_AUDIO_OWNER_ID = ownerId;
  t.after(() => {
    globalThis.fetch = originalFetch;
    for (const key of ['AMORA_DISCORD_DM_AUDIO','AMORA_DISCORD_DM_AUDIO_OWNER_ID']) {
      if (env[key] === undefined) delete process.env[key];
      else process.env[key] = env[key];
    }
  });
  let release, started;
  const fetching = new Promise(resolve => { started = resolve; });
  globalThis.fetch = async () => { started(); return await new Promise(resolve => { release = resolve; }); };
  const submitted = [];
  const worker = new DiscordExpressionWorker({
    token:'fixture', remoteProcessingAllowed:true,
    core:{async inbound(message) { submitted.push(message); return {outbound:[]}; }},
  });
  const first = worker.handleMessageCreate(voice);
  const later = worker.handleMessageCreate({...voice, id:'111111111111111115',
    flags:0, attachments:[], content:'texto depois do áudio'});
  await fetching;
  assert.deepEqual(submitted, []);
  release(new Response(data));
  await Promise.all([first,later]);
  assert.equal(submitted.length, 2);
  assert.equal(submitted[0].attachments[0].media_type, 'audio/ogg');
  assert.equal(submitted[0].incoming_voice_note.attachment_id, asset);
  assert.equal(submitted[0].attachments[0].url, undefined);
  assert.equal(submitted[1].text, 'texto depois do áudio');
});

test('typed audio tag obeys DM audio flag independently of the old sample flag', async (t) => {
  const before = process.env.AMORA_DISCORD_DM_AUDIO;
  t.after(() => {
    if (before === undefined) delete process.env.AMORA_DISCORD_DM_AUDIO;
    else process.env.AMORA_DISCORD_DM_AUDIO = before;
  });
  const { worker, calls, voice } = setup(t, { enabled: '0' });
  const tag = { ...item, metadata: { ...item.metadata, discord_owner_voice_tag_v1: true } };
  process.env.AMORA_DISCORD_DM_AUDIO = '1';
  assert.equal(await worker.sendVoiceOutbound(tag), sent.id);
  assert.equal(voice.length, 1);
  assert.ok(calls[0][1].multipart);
  process.env.AMORA_DISCORD_DM_AUDIO = '0';
  await worker.sendVoiceOutbound(tag);
  assert.equal(voice.length, 1);
  assert.match(calls[1][1].body.content, /Vai em texto/);
});
