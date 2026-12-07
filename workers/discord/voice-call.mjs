import { Readable } from 'node:stream';
import { randomUUID } from 'node:crypto';
import { LiveCallRoster } from './live-call-roster.mjs';
import { attachLiveCall } from './live-call-session.mjs';

const ENV = 'AMORA_DISCORD_VOICE_PILOT';
const VOICE_STATE = 1 << 7;
const WAIT_MS = 12_000;
const SESSION_MS = 5 * 60_000;
const MAX_SNOWFLAKE = (1n << 64n) - 1n;

export function isDiscordSnowflake(id) {
  return typeof id === 'string' && /^[1-9]\d{16,19}$/.test(id) && BigInt(id) <= MAX_SNOWFLAKE;
}

export function discordVoicePilotConfig(env, stagingGuildId) {
  const guildId = env[`${ENV}_GUILD_ID`];
  const channelId = env[`${ENV}_CHANNEL_ID`];
  const ownerId = env[`${ENV}_OWNER_ID`];
  if (env[`${ENV}_ENABLED`] !== '1' || !isDiscordSnowflake(guildId)
      || !isDiscordSnowflake(ownerId) || guildId !== stagingGuildId || !isDiscordSnowflake(channelId) || channelId === guildId) {
    return null;
  }
  return { guildId, channelId, ownerId };
}

export async function loadDiscordVoiceDriver() {
  const [voice, dave] = await Promise.all([import('@discordjs/voice'), import('@snazzah/davey')]);
  if (typeof dave.DAVESession !== 'function') throw new Error('DAVE_NATIVE_UNAVAILABLE');
  return voice;
}

export class DiscordVoicePilot {
  constructor({ config, authorize, checkChannel, playback = false, renderProbe, live = false, follow = false, requestTurn, loadDriver = loadDiscordVoiceDriver, report = () => {},
    waitMs = WAIT_MS, sessionMs = SESSION_MS }) {
    this.config = config;
    this.live = !!(config && live && requestTurn);
    this.follow = !!(config && follow);
    this.requestTurn = requestTurn;
    this.roster = new LiveCallRoster(this.live || this.follow ? config : null);
    this.intent = config ? VOICE_STATE : 0;
    this.authorize = authorize;
    this.checkChannel = checkChannel;
    this.playback = playback;
    this.renderProbe = renderProbe;
    this.loadDriver = loadDriver;
    this.report = report;
    this.waitMs = waitMs;
    this.sessionMs = sessionMs;
    this.session = null;
    this.pending = null;
    this.epoch = 0;
    this.leavePending = false;
  }

  async command(command, gateway) {
    if (!this.config || command?.guildId !== this.config.guildId
        || !isDiscordSnowflake(command.actorId)
        || !gateway?.isCurrent() || !isDiscordSnowflake(gateway.botId)) return 'unavailable';
    if (command.actorId !== this.config.ownerId) return 'denied';
    if (command.actorId === gateway.botId) return 'denied';
    if (!['call_join', 'call_leave', 'call_join_playback', 'call_play_sample', 'call_live', 'call_follow'].includes(command.action)) return 'unavailable';
    if (['call_join_playback', 'call_play_sample'].includes(command.action) && !this.playback) return 'unavailable';
    const live = command.action === 'call_live';
    const follow = command.action === 'call_follow';
    const targetChannel = follow && this.follow ? this.roster.ownerChannel() : this.config.channelId;
    if (follow && (!this.follow || !isDiscordSnowflake(targetChannel))) return 'unavailable';
    const stillWithOwner = () => !follow || this.roster.ownerChannel() === targetChannel;
    const sourceCurrent = () => command.sourceCurrent?.() !== false;
    if (live && (!this.live || command.channelId !== this.config.channelId || !this.roster.solo(gateway.botId))) return 'unavailable';
    const epoch = this.epoch;
    try {
      if (await this.authorize(command.actorId) !== true) return 'denied';
    } catch { return 'unavailable'; }
    if (!gateway.isCurrent() || epoch !== this.epoch || !stillWithOwner() || !sourceCurrent()) return 'unavailable';
    if (command.action === 'call_leave') {
      this.stop();
      return 'left';
    }
    if (command.action === 'call_play_sample') return this.playProbe(command.actorId, gateway);
    if (this.pending || this.session || this.leavePending) return 'busy';

    const attempt = new AbortController();
    this.pending = attempt;
    let session;
    try {
      if (await this.checkChannel?.({ ...this.config, channelId: targetChannel }, { live, botId: gateway.botId }) !== true
          || attempt.signal.aborted || !gateway.isCurrent()) return 'unavailable';
      let timeout;
      const driver = await Promise.race([
        this.loadDriver(),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(new Error('VOICE_DRIVER_TIMEOUT')), this.waitMs);
        }),
      ]).finally(() => clearTimeout(timeout));
      if (attempt.signal.aborted || !gateway.isCurrent() || !stillWithOwner() || !sourceCurrent()) return 'unavailable';
      if (live && !this.roster.solo(gateway.botId)) return 'unavailable';
      session = { gateway, attempt, driver, live, follow, channelId: targetChannel, methods: null, connection: null, joined: false, timer: null,
        playCapable: command.action === 'call_join_playback', serverMuted: true, probeUsed: false, player: null };
      this.session = session;
      session.connection = driver.joinVoiceChannel({
        channelId: targetChannel,
        guildId: this.config.guildId,
        adapterCreator: (methods) => {
          session.methods = methods;
          return {
            sendPayload: (payload) => {
              const sent = gateway.isCurrent() && gateway.send(payload);
              if (payload?.op === 4 && payload.d?.channel_id === null) this.leavePending = !sent;
              return sent;
            },
            destroy: () => { session.methods = null; },
          };
        },
        selfDeaf: !live,
        selfMute: !(live || session.playCapable),
        daveEncryption: true,
      });
      session.connection.on('error', () => {
        if (this.session === session) this.stop();
        this.report('VOICE_PILOT_CONNECTION_ERROR');
      });
      session.connection.on(driver.VoiceConnectionStatus.Disconnected, () => {
        if (this.session === session) this.stop();
      });
      const cancelled = new Promise((_, reject) => {
        attempt.signal.addEventListener('abort', () => reject(new Error('VOICE_ATTEMPT_CANCELLED')), { once: true });
      });
      if (attempt.signal.aborted) return 'unavailable';
      await Promise.race([
        driver.entersState(session.connection, driver.VoiceConnectionStatus.Ready, this.waitMs),
        cancelled,
      ]);
      if (this.session !== session || !gateway.isCurrent() || !stillWithOwner() || !sourceCurrent()) return 'unavailable';
      if (live) {
        const callSession = randomUUID();
        const valid = () => this.session === session && gateway.isCurrent() &&
          !session.serverMuted && this.roster.solo(gateway.botId) &&
          session.connection.state?.status === driver.VoiceConnectionStatus.Ready;
        if (!valid()) return 'unavailable';
        session.dispose = attachLiveCall({
          session, actorId: command.actorId, valid, report: this.report, stop: () => this.stop(),
          requestTurn: (audio, signal, onTraceId) => {
            if (!valid()) return null;
            return this.requestTurn({ actorId: command.actorId, ...this.config, callSession, audio, signal, onTraceId });
          },
        });
      }
      session.joined = true;
      session.timer = setTimeout(() => {
        if (this.session === session) this.stop();
      }, this.sessionMs);
      session.timer.unref?.();
      return live ? 'joined_live' : session.playCapable ? 'joined_playback' : 'joined';
    } catch {
      this.report('VOICE_PILOT_JOIN_FAILED');
      return 'unavailable';
    } finally {
      if (session && this.session === session && !session.joined) this.stop();
      if (this.pending === attempt) this.pending = null;
    }
  }

  resetGateway() { this.roster.reset(); this.stop(); }

  reconcileGateway(send) {
    if (!this.leavePending || !this.config) return;
    // If the previous gateway closed before a leave could be sent, clear the
    // stale server-side voice state on the next ready gateway, never rejoin.
    const sent = send({ op: 4, d: { guild_id: this.config.guildId, channel_id: null,
      self_mute: true, self_deaf: true } });
    if (sent) this.leavePending = false;
  }

  receiveDispatch(type, data) {
    const session = this.session;
    if ((this.live || this.follow) && this.config && data?.id === (session?.channelId ?? this.config.channelId) &&
        (type === 'CHANNEL_UPDATE' || type === 'CHANNEL_DELETE')) {
      if (session?.live || session?.follow || this.pending) this.stop();
      return;
    }
    const rosterChanged = this.roster.dispatch(type, data);
    if (session?.follow && this.roster.ownerChannel() !== session.channelId) { this.stop(); return; }
    if (session?.live && rosterChanged && !this.roster.solo(session.gateway.botId)) { this.stop(); return; }
    if (!session?.methods || !session.gateway.isCurrent() || data?.guild_id !== this.config.guildId) return;
    if (type === 'VOICE_SERVER_UPDATE') {
      if (!data.endpoint) { this.stop(); return; }
      session.methods.onVoiceServerUpdate(data);
    }
    if (type === 'VOICE_STATE_UPDATE' && data.user_id === session.gateway.botId) {
      // Never follow a moderator move to another channel or remain undeafened.
      if (data.channel_id !== session.channelId || data.self_deaf !== !session.live || data.self_mute !== !(session.live || session.playCapable)) {
        this.stop();
        return;
      }
      session.serverMuted = data.mute !== false;
      if (session.live && (session.serverMuted || data.deaf !== false || data.suppress === true)) { this.stop(); return; }
      if (session.serverMuted) session.player?.stop(true);
      session.methods.onVoiceStateUpdate(data);
    }
  }

  async playProbe(actorId, gateway) {
    const session = this.session;
    if (!session?.playCapable || !session.joined || session.serverMuted || session.probeUsed
        || session.connection.state?.status !== session.driver.VoiceConnectionStatus.Ready) return 'unavailable';
    const stillReady = () => this.session === session && gateway.isCurrent() && !session.serverMuted
      && session.connection.state?.status === session.driver.VoiceConnectionStatus.Ready;
    session.probeUsed = true;
    const driver = session.driver;
    let player, source, resource, subscription, wav;
    try {
      wav = await this.renderProbe?.({ actorId, ...this.config });
      if (!stillReady() || !(wav instanceof Uint8Array) || wav.byteLength < 44 || wav.byteLength > 768 * 1024) {
        return 'unavailable';
      }
      source = Readable.from([wav]);
      player = driver.createAudioPlayer({ behaviors: { noSubscriber: driver.NoSubscriberBehavior.Stop } });
      session.player = player;
      const stateWaits = new AbortController();
      let failure;
      const stopped = new Promise((_, reject) => {
        failure = () => reject(new Error('DISCORD_CALL_PROBE_STOPPED'));
      });
      stopped.catch(() => {});
      const onAbort = () => { stateWaits.abort(); failure(); };
      session.attempt.signal.addEventListener('abort', onAbort, { once: true });
      player.on('error', failure);
      try {
        subscription = session.connection.subscribe(player);
        if (!subscription) return 'unavailable';
        resource = driver.createAudioResource(source, { inputType: driver.StreamType.Arbitrary, silencePaddingFrames: 0 });
        player.play(resource);
        const enter = async (state, ms) => {
          const timer = setTimeout(() => stateWaits.abort(), ms);
          try { await Promise.race([driver.entersState(player, state, stateWaits.signal), stopped]); }
          finally { clearTimeout(timer); }
        };
        await enter(driver.AudioPlayerStatus.Playing, 2500);
        await enter(driver.AudioPlayerStatus.Idle, 10_000);
        return stillReady() ? 'played' : 'unavailable';
      } finally {
        session.attempt.signal.removeEventListener('abort', onAbort);
        stateWaits.abort();
      }
    } catch {
      this.report('VOICE_PILOT_PROBE_FAILED');
      return 'unavailable';
    } finally {
      if (session.player === player) session.player = null;
      player?.stop(true);
      subscription?.unsubscribe();
      resource?.playStream?.destroy();
      source?.destroy();
      wav?.fill?.(0);
    }
  }

  stop() {
    this.epoch += 1;
    this.pending?.abort();
    this.pending = null;
    const session = this.session;
    this.session = null;
    if (!session) return;
    session.attempt.abort();
    clearTimeout(session.timer);
    try { session.dispose?.(); } catch {}
    try { session.connection?.destroy(); } catch {}
  }
}
