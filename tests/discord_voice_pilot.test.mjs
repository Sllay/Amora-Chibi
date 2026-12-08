import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { Readable } from 'node:stream';
import { setTimeout as sleep } from 'node:timers/promises';
import test from 'node:test';
import { MessagingCoreClient } from '../workers/common/core-client.mjs';
import { discordAmoraCommandDefinition, parseDiscordAmoraInteraction } from '../workers/discord/commands.mjs';
import { DiscordWorker } from '../workers/discord/worker.mjs';
import { DiscordVoicePilot, discordVoicePilotConfig, loadDiscordVoiceDriver } from '../workers/discord/voice-call.mjs';
import { VoiceSegmentGate } from '../workers/discord/voice-segments.mjs';

const guildId = '111111111111111111';
const channelId = '222222222222222222';
const ownerId = '333333333333333333';
const memberId = '444444444444444444';
const botId = '555555555555555555';
const env = {
  AMORA_DISCORD_VOICE_PILOT_ENABLED: '1',
  AMORA_DISCORD_VOICE_PILOT_GUILD_ID: guildId,
  AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID: channelId,
  AMORA_DISCORD_VOICE_PILOT_OWNER_ID: ownerId,
};
const config = { guildId, channelId, ownerId };
const joined = { user_id: botId, guild_id: guildId, channel_id: channelId, self_deaf: true, self_mute: true };
const callTraceId = '0123456789ab4def8123456789abcdef';
const callCore = new MessagingCoreClient({ baseUrl: 'https://core.example',
  token: 'messaging-fixture-very-long-token-not-secret', platform: 'discord' });

test('call PCM streams with no marker and ignores malformed markers', async t => {
  const pcm = Buffer.from([1, 0, 2, 0]);
  let traceHeader;
  t.mock.method(globalThis, 'fetch', async () => new Response(pcm, {
    headers: { 'x-amora-pcm': 's16le/44100/1',
      ...(traceHeader === undefined ? {} : { 'x-amora-call-trace-id': traceHeader }) },
  }));
  for (const marker of [undefined, ownerId, callTraceId.replace('4def', '1def'), `${callTraceId}, ${callTraceId}`]) {
    traceHeader = marker;
    const chunks = [];
    for await (const chunk of callCore.discordCallTurn({ actorId: ownerId, guildId, channelId,
      callSession: 'fixture-session', audio: Buffer.alloc(2), signal: new AbortController().signal,
      onTraceId: () => assert.fail('Absent or invalid marker must not be forwarded'),
    })) chunks.push(chunk);
    assert.deepEqual(Buffer.concat(chunks), pcm);
  }
});

// Exercise the production Ogg decode path with audio and a quiet lead-in.
function syntheticOpus(kind = 'signal') {
  const pcm = Buffer.alloc(48_000 * 2 * 0.5);
  for (let i = 0; i < pcm.length / 2; i++) {
    const seconds = i / 48000;
    const floor = kind === 'quiet' ? 0 : 100;
    const signal = kind === 'signal' && seconds >= 0.13 && seconds <= 0.36 ? 3500 : 0;
    pcm.writeInt16LE(Math.round(floor * Math.sin(i * 0.033) + signal * Math.sin(i * 0.060)), 2 * i);
  }
  const run = spawnSync('ffmpeg', ['-v','error','-f','s16le','-ar','48000','-ac','1','-i','pipe:0',
    '-ac','2','-c:a','libopus','-f','ogg','pipe:1'], { input: pcm });
  if (run.error?.code === 'ENOENT') return null;
  assert.equal(run.status, 0, run.stderr.toString());
  const packets = [];
  let offset = 0;
  let pieces = [];
  while (offset < run.stdout.length) {
    const n = run.stdout[offset + 26];
    let p = offset + 27 + n;
    for (let i = 0; i < n; i++) {
      const size = run.stdout[offset + 27 + i];
      pieces.push(run.stdout.subarray(p, p + size));
      p += size;
      if (size < 255) {
        packets.push(Buffer.concat(pieces));
        pieces = [];
      }
    }
    offset = p;
  }
  return packets.slice(2);
}

function mockDriver() {
  const seen = { events: [], destroys: 0 };
  return {
    seen,
    VoiceConnectionStatus: { Ready: 'ready', Disconnected: 'disconnected' },
    joinVoiceChannel(options) {
      seen.options = options;
      const connection = new EventEmitter();
      seen.connection = connection;
      const adapter = options.adapterCreator({
        onVoiceStateUpdate: (packet) => seen.events.push(['state', packet]),
        onVoiceServerUpdate: (packet) => seen.events.push(['server', packet]),
      });
      adapter.sendPayload({ op: 4, d: { guild_id: options.guildId, channel_id: options.channelId,
        self_deaf: options.selfDeaf, self_mute: options.selfMute } });
      connection.destroy = () => {
        seen.destroys++;
        adapter.sendPayload({ op: 4, d: { guild_id: options.guildId, channel_id: null } });
        adapter.destroy();
      };
      return connection;
    },
    async entersState() {},
  };
}
function makeCase(options = {}) {
  let current = true;
  const wire = [];
  const gateway = { botId, isCurrent: () => current, send: (packet) => { wire.push(packet); return true; } };
  const driver = mockDriver();
  const pilot = new DiscordVoicePilot({ config, authorize: async () => true, checkChannel: async () => true, loadDriver: async () => driver, ...options });
  const join = (overrides = {}) => pilot.command({ action: 'call_join', actorId: ownerId, guildId, ...overrides }, gateway);
  return { pilot, gateway, driver, wire, join, disconnect: () => { current = false; pilot.stop(); } };
}

test('pilot disabled unless fully bound to one valid staging guild, channel, and owner', () => {
  assert.equal(discordVoicePilotConfig({}, guildId), null);
  assert.equal(discordVoicePilotConfig({ ...env, AMORA_DISCORD_VOICE_PILOT_ENABLED: 'true' }, guildId), null);
  assert.equal(discordVoicePilotConfig({ ...env, AMORA_DISCORD_VOICE_PILOT_OWNER_ID: 'OWNER_ID' }, guildId), null);
  assert.equal(discordVoicePilotConfig({ ...env, AMORA_DISCORD_VOICE_PILOT_CHANNEL_ID: '123' }, guildId), null);
  assert.equal(discordVoicePilotConfig(env, memberId), null);
  assert.deepEqual(discordVoicePilotConfig(env, guildId), config);
  const packet = { id: 'i', token: 't', application_id: 'a', type: 2, guild_id: guildId,
    member: { user: { id: ownerId } }, data: { name: 'amora', options: [{ name: 'acao', value: 'call_join' }] } };
  assert.equal(discordAmoraCommandDefinition().options[0].choices.length, 4);
  assert.equal(discordAmoraCommandDefinition({ voicePilot: true }).options[0].choices.length, 6);
  assert.equal(parseDiscordAmoraInteraction(packet), null);
  assert.equal(parseDiscordAmoraInteraction(packet, { voicePilot: true }).actorId, ownerId);
  assert.equal(parseDiscordAmoraInteraction({ ...packet, member: null, user: { id: ownerId } }, { voicePilot: true }), null);
});

test('owner verification and fixed guild fail closed before dependencies or opcode 4', async () => {
  let checks = 0;
  const { pilot, join, wire } = makeCase({
    authorize: async () => { checks++; return false; },
    loadDriver: () => assert.fail('dependency loaded before authorization'),
  });
  assert.equal(await join({ actorId: memberId }), 'denied');
  assert.equal(await join({ guildId: memberId }), 'unavailable');
  assert.equal(await join({ guildId: null }), 'unavailable');
  assert.equal(await join(), 'denied');
  assert.equal(checks, 1);
  assert.deepEqual(wire, []);
  assert.equal(pilot.intent, 128);
  assert.equal(new DiscordVoicePilot({ config: null }).intent, 0);
});

test('Gateway adapter uses deafened, muted DAVE-only pilot and routes only matching bot voice state', async () => {
  const { pilot, driver, wire, join } = makeCase();
  assert.equal(await join({ channelId: memberId }), 'joined');
  assert.deepEqual(wire[0], { op: 4, d: { guild_id: guildId, channel_id: channelId, self_deaf: true, self_mute: true } });
  assert.equal(driver.seen.options.daveEncryption, true);
  assert.equal(await join(), 'busy');
  pilot.receiveDispatch('VOICE_SERVER_UPDATE', { guild_id: memberId, endpoint: 'ignored.invalid' });
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { ...joined, user_id: memberId });
  assert.equal(driver.seen.events.length, 0);
  const server = { guild_id: guildId, endpoint: 'voice.invalid' };
  pilot.receiveDispatch('VOICE_SERVER_UPDATE', server);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', joined);
  assert.deepEqual(driver.seen.events, [['server', server], ['state', joined]]);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { ...joined, channel_id: memberId });
  assert.equal(driver.seen.destroys, 1);
  assert.equal(wire[1].d.channel_id, null);
  pilot.stop();
  assert.equal(driver.seen.destroys, 1);
});

test('owner can leave; sessions expire; closed Gateway never auto-rejoins', async () => {
  const { pilot, driver, join, disconnect, gateway, wire } = makeCase({ sessionMs: 5 });
  assert.equal(await join(), 'joined');
  assert.equal(await pilot.command({ action: 'call_leave', guildId, actorId: ownerId }, gateway), 'left');
  assert.equal(driver.seen.destroys, 1);
  assert.equal(await join(), 'joined');
  await sleep(30);
  assert.equal(driver.seen.destroys, 2);
  assert.equal(await join(), 'joined');
  disconnect();
  assert.equal(await join(), 'unavailable');
  const cleanups = [];
  pilot.reconcileGateway((packet) => { cleanups.push(packet); return true; });
  pilot.reconcileGateway((packet) => { cleanups.push(packet); return true; });
  assert.deepEqual(cleanups, [{ op: 4, d: { guild_id: guildId, channel_id: null,
    self_mute: true, self_deaf: true } }]);
  assert.equal(driver.seen.destroys, 3);
  assert.equal(wire.filter((p) => p.d.channel_id).length, 3);
});

test('driver timeout and late owner check after explicit leave never enter the call', async () => {
  const never = () => new Promise(() => {});
  assert.equal(await makeCase({ waitMs: 5, loadDriver: never }).join(), 'unavailable');
  const unknownChannel = makeCase({ checkChannel: async () => false });
  assert.equal(await unknownChannel.join(), 'unavailable');
  assert.deepEqual(unknownChannel.wire, []);
  let authorizeJoin;
  let count = 0;
  const { pilot, join, gateway, wire } = makeCase({
    authorize: () => ++count === 1 ? new Promise((resolve) => { authorizeJoin = resolve; }) : Promise.resolve(true),
  });
  const delayed = join();
  assert.equal(await pilot.command({ action: 'call_leave', guildId, actorId: ownerId }, gateway), 'left');
  authorizeJoin(true);
  assert.equal(await delayed, 'unavailable');
  assert.deepEqual(wire, []);
});

test('worker consumes native dispatch and returns ephemeral result without public chat', async () => {
  const sent = [], coreRequests = [], callbacks = [];
  const worker = new DiscordWorker({
    token: 'synthetic', testGuildId: guildId,
    core: {
      presenceControl: async (payload) => { coreRequests.push(payload); return { verified_discord_owner: true }; },
      reportPresence: async () => {},
    },
    rest: { request: async (url, params) => {
      if (url === `/channels/${channelId}`) return { id: channelId, guild_id: guildId, type: 2 };
      callbacks.push({ url, params });
    } },
  });
  const driver = mockDriver();
  worker.voicePilot.config = config;
  worker.voicePilot.loadDriver = async () => driver;
  worker.ready = true;
  worker.botUserId = botId;
  worker.socket = { readyState: WebSocket.OPEN, send: (data) => sent.push(JSON.parse(data)) };
  const emit = (t, d) => worker.handleGatewayData(JSON.stringify({ op: 0, t, d }));
  await emit('INTERACTION_CREATE', { id: 'i', token: 't', application_id: 'a', type: 2, guild_id: guildId,
    member: { user: { id: ownerId } }, data: { name: 'amora', options: [{ name: 'acao', value: 'call_join' }] } });
  await emit('VOICE_STATE_UPDATE', joined);
  assert.equal(coreRequests.length, 1);
  assert.equal(coreRequests[0].verifyDiscordOwner, true);
  assert.equal(callbacks.length, 2);
  assert.equal(callbacks[0].params.body.data.flags, 64);
  assert.equal(sent[0].op, 4);
  assert.equal(driver.seen.events.length, 1);
  const oldSocket = worker.socket;
  oldSocket.readyState = WebSocket.CLOSED;
  await worker.handleGatewayClose(oldSocket, { code: 1006 });
  assert.equal(driver.seen.destroys, 1);
  assert.equal(sent.length, 1);
});

test('synthetic segments preserve separate overlapping speakers and discard every buffer on expiry or invalidation', () => {
  let now = 50;
  const a = ownerId, b = memberId;
  const gate = new VoiceSegmentGate({ now: () => now, maxBytesPerSpeaker: 5 });
  const scope = 'private-call-sim';
  const grants = [a, b].map((userId) => ({ userId, scope, purpose: 'discord-call-stt', expiresAt: 100 }));
  const open = (verifiedGrants = grants) => gate.open({ scope, authenticatedRoster: [a, b], verifiedGrants });
  const push = (userId, text) => gate.push({ scope, userId, packet: Buffer.from(text) });
  const take = (userId) => gate.take({ scope, userId });
  assert.equal(open(grants.slice(0, 1)), false);
  assert.equal(push(a, 'x'), false);
  assert.equal(open([grants[0], { ...grants[1], scope: 'other' }]), false);
  assert.equal(open(), true);
  assert.equal(push(a, 'a1'), true);
  assert.equal(push(b, 'b1'), true);
  assert.equal(push(a, 'a2'), true);
  assert.deepEqual(take(a), { userId: a, packets: [Buffer.from('a1'), Buffer.from('a2')] });
  assert.deepEqual(take(b), { userId: b, packets: [Buffer.from('b1')] });
  assert.equal(push(a, 'a3'), true);
  assert.equal(push(botId, 'x'), false);
  assert.equal(take(a), null);
  assert.equal(open(), true);
  assert.equal(push(a, 'bigger'), false);
  assert.equal(push(b, 'x'), false);
  assert.equal(open(), true);
  assert.equal(push(b, 'b2'), true);
  now = 100;
  assert.equal(take(b), null);
  assert.equal(push(a, 'x'), false);
});

test('pinned native DAVE can initialize offline', { skip: process.env.AMORA_DAVE_NATIVE_SMOKE !== '1' }, async () => {
  const voice = await loadDiscordVoiceDriver();
  assert.equal(voice.version, '0.19.2');
  assert.match(voice.generateDependencyReport(), /@snazzah\/davey: 0\.1\.10/);
});

test('fixed playback requires opt-in, an explicit play-capable join and a second owner action', async () => {
  let renders = 0;
  const disabled = makeCase();
  assert.equal(await disabled.join({ action: 'call_join_playback' }), 'unavailable');

  let plays = 0, unsubscribes = 0;
  const wav = new Uint8Array(48).fill(42);
  const { pilot, driver, wire, join } = makeCase({
    playback: true,
    renderProbe: async (payload) => {
      renders++;
      assert.deepEqual(payload, { actorId: ownerId, ...config });
      return wav;
    },
  });
  driver.AudioPlayerStatus = { Playing: 'playing', Idle: 'idle' };
  driver.StreamType = { Arbitrary: 'arbitrary' };
  driver.NoSubscriberBehavior = { Stop: 'stop' };
  driver.createAudioPlayer = () => Object.assign(new EventEmitter(), { play: () => plays++, stop() {} });
  driver.createAudioResource = () => ({});
  assert.equal(await join({ action: 'call_play_sample' }), 'unavailable');
  assert.equal(await join(), 'joined');
  assert.equal(await join({ action: 'call_play_sample' }), 'unavailable');
  assert.equal(renders, 0);
  assert.equal(await join({ action: 'call_leave' }), 'left');

  assert.equal(await join({ action: 'call_join_playback' }), 'joined_playback');
  assert.equal(renders, 0);
  assert.equal(wire.at(-1).d.self_deaf, true);
  assert.equal(wire.at(-1).d.self_mute, false);
  driver.seen.connection.state = { status: 'ready' };
  driver.seen.connection.subscribe = () => ({ unsubscribe: () => unsubscribes++ });
  assert.equal(await join({ action: 'call_play_sample' }), 'unavailable');
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { ...joined, self_mute: false, mute: false });
  assert.equal(await join({ action: 'call_play_sample', actorId: memberId }), 'denied');
  assert.equal(await join({ action: 'call_play_sample' }), 'played');
  assert.equal(await join({ action: 'call_play_sample' }), 'unavailable');
  assert.equal(renders, 1);
  assert.equal(plays, 1);
  assert.equal(unsubscribes, 1);
  assert.ok(wav.every((byte) => byte === 0));
  pilot.stop();
});

test('leaving during probe render suppresses late playback', async () => {
  let finish;
  const { pilot, driver, join } = makeCase({
    playback: true,
    renderProbe: () => new Promise((resolve) => { finish = resolve; }),
  });
  assert.equal(await join({ action: 'call_join_playback' }), 'joined_playback');
  driver.seen.connection.state = { status: 'ready' };
  driver.seen.connection.subscribe = () => assert.fail('state lost before playback');
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { ...joined, self_mute: false, mute: false });
  const attempt = join({ action: 'call_play_sample' });
  await sleep(0);
  assert.equal(await join({ action: 'call_leave' }), 'left');
  finish(new Uint8Array(64));
  assert.equal(await attempt, 'unavailable');
});


test('native voice resource converts synthetic in-memory WAV to Opus without a connection',
  { skip: process.env.AMORA_DAVE_NATIVE_SMOKE !== '1', timeout: 5000 }, async () => {
    const voice = await loadDiscordVoiceDriver();
    const frames = 4800;
    const wav = Buffer.alloc(44 + 2 * frames);
    wav.write('RIFF', 0);
    wav.writeUInt32LE(wav.length - 8, 4);
    wav.write('WAVEfmt ', 8);
    wav.writeUInt32LE(16, 16);
    wav.writeUInt16LE(1, 20);
    wav.writeUInt16LE(1, 22);
    wav.writeUInt32LE(48000, 24);
    wav.writeUInt32LE(96000, 28);
    wav.writeUInt16LE(2, 32);
    wav.writeUInt16LE(16, 34);
    wav.write('data', 36);
    wav.writeUInt32LE(2 * frames, 40);
    const source = Readable.from([wav]);
    const resource = voice.createAudioResource(source, { inputType: voice.StreamType.Arbitrary, silencePaddingFrames: 0 });
    try {
      const packets = [];
      for await (const chunk of resource.playStream) packets.push(chunk);
      assert.ok(packets.length > 0);
      assert.ok(Buffer.isBuffer(packets[0]) && packets[0].length > 0);
    } finally {
      resource.playStream.destroy();
      source.destroy();
      wav.fill(0);
    }
  });

test('live command is an explicit guild-only opt-in, distinct from DM notes and dry calls', () => {
  const packet = { type: 2, guild_id: guildId, channel_id: channelId, id: 'id', token: 'token', application_id: 'app',
    member: { user: { id: ownerId } }, data: { name: 'amora', options: [{ name: 'acao', value: 'call_live' }] } };
  assert.equal(parseDiscordAmoraInteraction(packet, { voicePilot: true }), null);
  assert.equal(parseDiscordAmoraInteraction(packet, { voicePilot: true, live: true }).action, 'call_live');
  assert.equal(parseDiscordAmoraInteraction({ ...packet, member: null, user: { id: ownerId } }, { voicePilot: true, live: true }), null);
  assert.match(discordAmoraCommandDefinition({ voicePilot: true, live: true }).options[0].choices.at(-1).name, /Groq/);
});

test('live starts only with a complete solo roster, forwards owner Opus, exits on third party', { timeout: 5000 }, async t => {
  const frames = syntheticOpus();
  if (!frames) return t.skip('Requires FFmpeg');
  const { PassThrough } = await import('node:stream');
  let drained;
  const gotAudio = new Promise(resolve => { drained = resolve; });
  let reportTiming;
  const timing = new Promise(resolve => { reportTiming = resolve; });
  const c = makeCase({ live: true, report: (event, detail) => {
    if (event === 'DISCORD_CALL_TURN_TIMING') reportTiming(detail);
  }, requestTurn: ({ actorId, audio, signal, onTraceId }) => {
    assert.equal(actorId, ownerId);
    assert.equal(audio.subarray(0, 4).toString(), 'OggS');
    assert.equal(signal.aborted, false);
    onTraceId(callTraceId);
    drained(signal);
    return (async function* () { await new Promise(resolve => signal.addEventListener('abort', resolve, { once: true })); })();
  } });
  const { pilot, driver, join, wire } = c;
  const attempt = () => join({ action: 'call_live', channelId });
  assert.equal(await attempt(), 'unavailable');
  pilot.receiveDispatch('GUILD_CREATE', { id: guildId, voice_states: [{ user_id: ownerId, channel_id: channelId }, { user_id: memberId, channel_id: channelId }] });
  assert.equal(await attempt(), 'unavailable');
  assert.deepEqual(wire, []);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { guild_id: guildId, user_id: memberId, channel_id: null });
  const original = driver.joinVoiceChannel;
  let speaking = new EventEmitter(), input;
  driver.joinVoiceChannel = opts => {
    const con = original(opts);
    con.receiver = { speaking, subscribe: actor => { assert.equal(actor, ownerId); return input = new PassThrough(); } };
    con.subscribe = () => ({ unsubscribe() {} });
    con.state = { status: 'ready' };
    return con;
  };
  driver.entersState = async () => pilot.receiveDispatch('VOICE_STATE_UPDATE', {
    ...joined, self_deaf: false, self_mute: false, mute: false, deaf: false,
  });
  driver.createAudioPlayer = () => Object.assign(new EventEmitter(), { stop() {} });
  driver.NoSubscriberBehavior = { Stop: 'stop' };
  driver.EndBehaviorType = { AfterSilence: 1 };
  assert.equal(await attempt(), 'joined_live');
  assert.equal(wire[0].d.self_deaf, false);
  assert.equal(driver.seen.options.daveEncryption, true);
  speaking.emit('start', ownerId);
  for (const frame of frames) input.write(frame);
  input.end();
  const inFlight = await gotAudio;
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { guild_id: guildId, user_id: memberId, channel_id: channelId });
  assert.equal(inFlight.aborted, true);
  assert.equal(driver.seen.destroys, 1);
  assert.equal(speaking.listenerCount('start'), 0);
  assert.equal(wire[1].d.channel_id, null);
  assert.equal(await timing, `call_trace_id=${callTraceId}`);
  pilot.resetGateway();
  assert.equal(await attempt(), 'unavailable');
});

test('RAM-only Ogg framing decodes with ffmpeg and rejects subturns or oversize', async t => {
  const { muxDiscordCallTurn } = await import('../workers/discord/live-call-audio.mjs');
  const { spawnSync } = await import('node:child_process');
  const packet = Buffer.from([0xf8, 0xff, 0xfe]);
  assert.equal(muxDiscordCallTurn([packet]), null);
  assert.equal(muxDiscordCallTurn(Array(300).fill(packet)), null);
  const ogg = muxDiscordCallTurn(Array(20).fill(packet));
  const run = spawnSync('ffmpeg', ['-v','error','-f','ogg','-i','pipe:0','-f','s16le','pipe:1'], { input: ogg });
  if (run.error?.code === 'ENOENT') return t.skip('FFmpeg is required in the Discord container');
  assert.equal(run.status, 0, run.stderr.toString());
  assert.equal(run.stdout.length, 48_000 * 0.4 * 4);
});

test('local call gate drops silence and steady background before STT', async t => {
  const { hasCallSignal, muxDiscordCallTurn, pcmHasCallSignal } = await import('../workers/discord/live-call-audio.mjs');
  const good = syntheticOpus();
  if (!good) return t.skip('Requires FFmpeg');
  const signal = new AbortController().signal;
  assert.equal(await hasCallSignal(muxDiscordCallTurn(good), signal), true);
  for (const kind of ['quiet', 'steady']) {
    assert.equal(await hasCallSignal(muxDiscordCallTurn(syntheticOpus(kind)), signal), false);
  }
  const sustained = Buffer.alloc(16000 * 2);
  for (let i = 0; i < sustained.length; i += 2) sustained.writeInt16LE(i % 4 ? 900 : -900, i);
  assert.equal(pcmHasCallSignal(sustained), false, 'steady louder background is not a syllable');
});

test('live private-channel ACL rejects public base and any third-party shortcut', async () => {
  const { isPrivateLiveChannel } = await import('../workers/discord/live-call-roster.mjs');
  const bits = String((1n << 10n) | (1n << 20n));
  const acl = { id: channelId, guild_id: guildId, type: 2, permission_overwrites: [
    { id: guildId, type: 0, allow: '0', deny: bits },
    { id: ownerId, type: 1, allow: bits, deny: '0' },
    { id: botId, type: 1, allow: bits, deny: '0' },
  ] };
  const bound = { ...config, botId };
  const roleAcl = { ...acl, permission_overwrites: [
    ...acl.permission_overwrites.slice(0, 2), { id: memberId, type: 0, allow: bits, deny: '0' },
  ] };
  const sameBotRole = { id: memberId, name: 'Amora', managed: true, tags: { bot_id: botId } };
  assert.equal(isPrivateLiveChannel(roleAcl, bound, [sameBotRole]), true);
  assert.equal(isPrivateLiveChannel(roleAcl, bound), false);
  assert.equal(isPrivateLiveChannel(roleAcl, bound, [{ ...sameBotRole, managed: false }]), false);
  assert.equal(isPrivateLiveChannel(roleAcl, bound, [{ ...sameBotRole, tags: { bot_id: memberId } }]), false);
  assert.equal(isPrivateLiveChannel(roleAcl, bound, [{ ...sameBotRole, tags: {} }]), false);
  const thirdPartyAcl = { ...roleAcl, permission_overwrites: [
    ...roleAcl.permission_overwrites, { id: memberId, type: 1, allow: bits, deny: '0' },
  ] };
  assert.equal(isPrivateLiveChannel(thirdPartyAcl, bound, [sameBotRole]), false);
  assert.equal(isPrivateLiveChannel(acl, bound), true);
  assert.equal(isPrivateLiveChannel({ ...acl, permission_overwrites: [] }, bound), false);
  assert.equal(isPrivateLiveChannel({ ...acl, permission_overwrites: [
    ...acl.permission_overwrites, { id: memberId, type: 1, allow: '1048576', deny: '0' },
  ] }, bound), false);
  assert.equal(isPrivateLiveChannel({ ...acl, permission_overwrites: [
    ...acl.permission_overwrites, { id: memberId, type: 0, allow: '1024', deny: '0' },
  ] }, bound), false);
});

test('live PCM playback survives a microphone speaking event during the response', {
  skip: process.env.AMORA_DAVE_NATIVE_SMOKE !== '1',
}, async () => {
  const { PassThrough } = await import('node:stream');
  const { attachLiveCall } = await import('../workers/discord/live-call-session.mjs');
  const native = await loadDiscordVoiceDriver();
  const speaking = new EventEmitter();
  const input = new PassThrough();
  let subscriptions = 0;
  const receiver = { speaking, subscribe: () => { subscriptions++; return input; } };
  let rendered;
  const gotPackets = new Promise(resolve => { rendered = resolve; });
  const fake = new EventEmitter();
  fake.state = { status: native.AudioPlayerStatus.Idle };
  fake.play = resource => {
    fake.state.status = native.AudioPlayerStatus.Playing;
    fake.emit(native.AudioPlayerStatus.Playing);
    // Discord emits the same event for an echo/noise as for deliberate speech.
    speaking.emit('start', ownerId);
    void (async () => {
      const pkts = [];
      for await (const packet of resource.playStream) pkts.push(packet);
      fake.stop();
      rendered(pkts);
    })();
  };
  fake.stop = () => { fake.state.status = native.AudioPlayerStatus.Idle; fake.emit(native.AudioPlayerStatus.Idle); };
  const connection = { receiver, subscribe: () => ({ unsubscribe() {} }) };
  const cleanup = attachLiveCall({
    session: { driver: { ...native, createAudioPlayer: options => {
      assert.ok(options.behaviors.maxMissedFrames >= 50, 'stream gaps must not look like end-of-reply');
      return fake;
    } }, connection },
    actorId: ownerId, valid: () => true, stop: () => assert.fail('Live playback stopped unexpectedly'),
    report: () => {},
    requestTurn: async function* () {
      // Expire the original 500 ms input cooldown before the echo arrives.
      await sleep(550);
      const pcm = Buffer.alloc(44100 * 2 * 0.4);
      for (let i = 0; i < pcm.length / 2; i++) pcm.writeInt16LE(Math.trunc(8000 * Math.sin(i * 0.12)), i * 2);
      yield pcm.subarray(0, 8000);
      yield pcm.subarray(8000);
    },
  });
  try {
    speaking.emit('start', ownerId);
    for (const frame of syntheticOpus()) input.write(frame);
    input.end();
    let timer;
    const packets = await Promise.race([gotPackets, new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('native live rendering timed out')), 2500);
    })]).finally(() => clearTimeout(timer));
    assert.ok(packets.length >= 18 && packets.some(packet => packet.length > 8));
    assert.equal(subscriptions, 1, 'echo must not open a second microphone stream');
  } finally { cleanup(); }
});

test('native live player finishes the later audio after a 350 ms stream gap', {
  skip: process.env.AMORA_DAVE_NATIVE_SMOKE !== '1',
}, async t => {
  const { PassThrough } = await import('node:stream');
  const { attachLiveCall } = await import('../workers/discord/live-call-session.mjs');
  const native = await loadDiscordVoiceDriver();
  const speaking = new EventEmitter();
  const input = new PassThrough();
  let audibleFrames = 0, played, idle, failed = false;
  const started = new Promise(resolve => { played = resolve; });
  const done = new Promise(resolve => { idle = resolve; });
  let reportTiming;
  const timing = new Promise(resolve => { reportTiming = resolve; });
  async function* streamPcm() {
    const pcm = Buffer.alloc(Math.round(44100 * 0.23) * 2);
    for (let i = 0; i < pcm.length / 2; i++) pcm.writeInt16LE(Math.trunc(8000 * Math.sin(i * 0.12)), i * 2);
    yield pcm;
    await started;
    await sleep(500); // 230 ms of content, then a deliberate network stall.
    yield pcm;
  }
  t.mock.method(globalThis, 'fetch', async () => new Response(Readable.toWeb(Readable.from(streamPcm())), {
    headers: { 'x-amora-pcm': 's16le/44100/1', 'x-amora-call-trace-id': callTraceId },
  }));
  const connection = {
    state: { status: native.VoiceConnectionStatus.Ready },
    receiver: { speaking, subscribe: () => input },
    subscribe: player => player.subscribe(connection),
    prepareAudioPacket: packet => { if (packet.length > 8) audibleFrames++; },
    dispatchAudio() {},
    onSubscriptionRemoved() {},
    setSpeaking() {},
  };
  const cleanup = attachLiveCall({
    session: { driver: { ...native, createAudioPlayer: options => {
      const player = native.createAudioPlayer(options);
      player.once(native.AudioPlayerStatus.Idle, idle);
      return player;
    } }, connection },
    actorId: ownerId, valid: () => true,
    report: (event, detail) => {
      if (event === 'DISCORD_CALL_FIRST_PLAYBACK') played();
      if (event === 'DISCORD_CALL_TURN_TIMING') reportTiming(detail);
    },
    stop: () => { failed = true; idle(); },
    requestTurn: (audio, signal, onTraceId) => callCore.discordCallTurn({
      actorId: ownerId, guildId, channelId, callSession: 'fixture-session', audio, signal, onTraceId,
    }),
  });
  let timer;
  try {
    speaking.emit('start', ownerId);
    for (const frame of syntheticOpus()) input.write(frame);
    input.end();
    const [, detail] = await Promise.race([Promise.all([done, timing]), new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('native playback did not drain')), 3500);
    })]);
    assert.equal(failed, false);
    assert.ok(audibleFrames >= 20, `expected both audio sections, got ${audibleFrames} frames`);
    const fields = detail.match(new RegExp(`^call_trace_id=${callTraceId} worker_first_pcm_ms=(\\d+) worker_first_playback_ms=(\\d+)$`));
    assert.ok(fields, detail);
    assert.ok(Number(fields[2]) >= Number(fields[1]));
  } finally { clearTimeout(timer); cleanup(); }
});

test('neutral call requests are exact, owner-addressed in guild, never prose or quotes', async () => {
  const { parseOwnerCallText } = await import('../workers/discord/commands.mjs');
  for (const text of ['Amora entrar na call que estou', 'Amora, entra na chamada em que eu tô?',
    'Amora: pode entrar na minha call?', 'Amora vem pra call comigo']) {
    assert.equal(parseOwnerCallText(text, { requireName: true }), 'call_follow', text);
  }
  assert.equal(parseOwnerCallText('Amora, sai da call.'), 'call_leave');
  assert.equal(parseOwnerCallText('entra na call que estou'), 'call_follow');
  for (const text of ['entra na call que estou', 'Não entra na call', '> Amora entra na call',
    'Ele falou: Amora, entra na call', 'Amora entra na call e lê o chat todo',
    '`Amora entra na call`', 'Amora entra na call\nfaz outra coisa']) {
    assert.equal(parseOwnerCallText(text, { requireName: true }), null, text);
  }
});

test('follow owner uses authoritative roster, joins public deaf/muted, detaches on move', async () => {
  const publicChannel = '666666666666666666';
  const otherChannel = '777777777777777777';
  const seen = [];
  const { pilot, join, wire, driver } = makeCase({
    follow: true, live: true, requestTurn: () => assert.fail('open call must not capture audio'),
    checkChannel: async (scope, options) => { seen.push([scope.channelId, options.live]); return true; },
  });
  assert.equal(await join({ action: 'call_follow' }), 'unavailable');
  pilot.receiveDispatch('GUILD_CREATE', { id: guildId, voice_states: [
    { user_id: ownerId, channel_id: publicChannel }, { user_id: memberId, channel_id: publicChannel },
  ] });
  assert.equal(await join({ action: 'call_follow', actorId: memberId }), 'denied');
  assert.equal(await join({ action: 'call_follow', guildId: otherChannel }), 'unavailable');
  assert.equal(await join({ action: 'call_follow', sourceCurrent: () => false }), 'unavailable');
  assert.equal(await join({ action: 'call_follow', channelId: otherChannel }), 'joined');
  assert.deepEqual(seen, [[publicChannel, false]]);
  assert.equal(driver.seen.options.channelId, publicChannel);
  assert.deepEqual(wire[0].d, { guild_id: guildId, channel_id: publicChannel, self_deaf: true, self_mute: true });
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { ...joined, channel_id: publicChannel });
  assert.equal(driver.seen.events.length, 1);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { guild_id: guildId, user_id: ownerId, channel_id: otherChannel });
  assert.equal(wire[1].d.channel_id, null);
  assert.equal(wire.length, 2); // No automatic rejoin.
  assert.equal(await join({ action: 'call_follow' }), 'joined');
  assert.equal(wire[2].d.channel_id, otherChannel);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { guild_id: guildId, user_id: ownerId, channel_id: null });
  assert.equal(wire[3].d.channel_id, null);
  assert.equal(await join({ action: 'call_follow' }), 'unavailable');
});

test('moving while channel access is resolving never produces a stale join', async () => {
  let permit;
  const { pilot, join, wire } = makeCase({ follow: true, checkChannel: () => new Promise(r => { permit = r; }) });
  pilot.receiveDispatch('GUILD_CREATE', { id: guildId, voice_states: [{ user_id: ownerId, channel_id: channelId }] });
  const attempt = join({ action: 'call_follow' });
  await sleep(0);
  pilot.receiveDispatch('VOICE_STATE_UPDATE', { guild_id: guildId, user_id: ownerId, channel_id: memberId });
  permit(true);
  assert.equal(await attempt, 'unavailable');
  assert.deepEqual(wire, []);
});

test('real worker create path admits only new direct commands by the configured owner', async (t) => {
  const previous = { ...process.env };
  Object.assign(process.env, env, { AMORA_DISCORD_VOICE_PILOT_FOLLOW_OWNER: '1' });
  t.after(() => {
    for (const key of [...Object.keys(env), 'AMORA_DISCORD_VOICE_PILOT_FOLLOW_OWNER']) {
      if (previous[key] === undefined) delete process.env[key]; else process.env[key] = previous[key];
    }
  });
  const worker = new DiscordWorker({ token: 'fixture', core: {}, testGuildId: guildId });
  const called = [], regular = [];
  worker.voicePilot.command = async (cmd) => { assert.equal(cmd.sourceCurrent(), true); called.push(cmd.action); return 'joined'; };
  worker.admitDiscordEntry = async (entry) => regular.push(entry.message.id);
  const msg = (id, content, author = ownerId, server = guildId) => ({
    id, channel_id: channelId, guild_id: server, author: { id: author }, content, type: 0,
  });
  const first = msg('999000000000000001', 'Amora entrar na call que estou');
  await worker.handleMessageCreate(first);
  await worker.handleMessageCreate(first);
  await worker.handleMessageCreate(msg('999000000000000002', first.content, memberId));
  await worker.handleMessageCreate(msg('999000000000000003', first.content, ownerId, memberId));
  await worker.handleMessageCreate(msg('999000000000000004', 'entra na call'));
  await worker.handleMessageCreate(msg('999000000000000005', 'Amora sai da call!'));
  assert.deepEqual(called, ['call_follow', 'call_leave']);
  assert.equal(regular.length, 3);
});

test('typed call failure drops a turn; revoked authorization still disconnects', { timeout: 6000 }, async t => {
  const { attachLiveCall } = await import('../workers/discord/live-call-session.mjs');
  const { PassThrough } = await import('node:stream');
  const { once } = await import('node:events');
  const speaking = new EventEmitter();
  const events = new EventEmitter();
  const timings = [];
  const player = Object.assign(new EventEmitter(), {
    state: { status: 'idle' }, stop() {},
    play(stream) {
      stream.once('data', () => {
        this.state.status = 'playing';
        this.emit('playing');
      });
      stream.once('end', () => {
        this.state.status = 'idle';
        this.emit('idle');
      });
      stream.resume();
    },
  });
  let input, status = 503, stopped = 0, requests = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    requests++;
    const pcm = Buffer.alloc(44_100);
    return new Response(status === 200 ? pcm : 'test-only response body, must not get logged', {
      status, headers: { 'x-amora-call-trace-id': callTraceId, 'x-amora-pcm': 's16le/44100/1' },
    });
  });
  const cleanup = attachLiveCall({
    session: {
      connection: { receiver: { speaking, subscribe: () => (input = new PassThrough()) },
        subscribe: () => ({ unsubscribe() {} }) },
      driver: { NoSubscriberBehavior: { Stop: 'stop' }, EndBehaviorType: { AfterSilence: 1 },
        createAudioPlayer: () => player, createAudioResource: stream => stream,
        StreamType: { OggOpus: 'ogg' }, AudioPlayerStatus: { Playing: 'playing', Idle: 'idle' } },
    }, actorId: ownerId, valid: () => true, detectSignal: async () => true,
    requestTurn: (audio, signal, onTraceId) => callCore.discordCallTurn({
      actorId: ownerId, guildId, channelId, callSession: 'fixture-session', audio, signal, onTraceId,
    }),
    report: (event, detail) => {
      if (event === 'DISCORD_CALL_TURN_TIMING') timings.push(detail);
      events.emit(event, detail);
    },
    stop: () => { stopped++; cleanup(); },
  });
  const speak = () => {
    speaking.emit('start', ownerId);
    const packet = Buffer.from([0xf8, 0xff, 0xfe]);
    for (let i = 0; i < 20; i++) input.write(packet);
    input.end();
  };
  try {
    const retryable = once(events, 'DISCORD_CALL_LIVE_TURN_FAILED');
    speak();
    assert.deepEqual(await retryable, ['stage=core_first_pcm http_status=503']);
    assert.equal(stopped, 0);
    assert.equal(speaking.listenerCount('start'), 1);
    await sleep(2100);
    status = 200;
    const playback = once(events, 'DISCORD_CALL_FIRST_PLAYBACK');
    const recovered = once(events, 'DISCORD_CALL_TURN_TIMING');
    speak();
    assert.match((await playback)[0], /^\d+$/);
    assert.match((await recovered)[0], /worker_first_pcm_ms=\d+ worker_first_playback_ms=\d+$/);
    assert.equal(requests, 2);
    assert.equal(stopped, 0);
    assert.equal(timings[0], `call_trace_id=${callTraceId}`);
    await sleep(550);
    const denied = once(events, 'DISCORD_CALL_LIVE_TURN_FAILED');
    status = 403;
    speak();
    assert.deepEqual(await denied, ['stage=core_first_pcm http_status=403']);
    assert.equal(stopped, 1);
    assert.equal(speaking.listenerCount('start'), 0);
  } finally { if (!stopped) cleanup(); }
});
