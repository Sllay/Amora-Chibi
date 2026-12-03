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
  constructor({ config, authorize, checkChannel, loadDriver = loadDiscordVoiceDriver, report = () => {},
    waitMs = WAIT_MS, sessionMs = SESSION_MS }) {
    this.config = config;
    this.intent = config ? VOICE_STATE : 0;
    this.authorize = authorize;
    this.checkChannel = checkChannel;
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
    if (!['call_join', 'call_leave'].includes(command.action)) return 'unavailable';
    const epoch = this.epoch;
    try {
      if (await this.authorize(command.actorId) !== true) return 'denied';
    } catch { return 'unavailable'; }
    if (!gateway.isCurrent() || epoch !== this.epoch) return 'unavailable';
    if (command.action === 'call_leave') {
      this.stop();
      return 'left';
    }
    if (this.pending || this.session) return 'busy';

    const attempt = new AbortController();
    this.pending = attempt;
    let session;
    try {
      if (await this.checkChannel?.(this.config) !== true
          || attempt.signal.aborted || !gateway.isCurrent()) return 'unavailable';
      let timeout;
      const driver = await Promise.race([
        this.loadDriver(),
        new Promise((_, reject) => {
          timeout = setTimeout(() => reject(new Error('VOICE_DRIVER_TIMEOUT')), this.waitMs);
        }),
      ]).finally(() => clearTimeout(timeout));
      if (attempt.signal.aborted || !gateway.isCurrent()) return 'unavailable';
      session = { gateway, attempt, methods: null, connection: null, joined: false, timer: null };
      this.session = session;
      session.connection = driver.joinVoiceChannel({
        channelId: this.config.channelId,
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
        selfDeaf: true,
        selfMute: true,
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
      if (this.session !== session || !gateway.isCurrent()) return 'unavailable';
      session.joined = true;
      session.timer = setTimeout(() => {
        if (this.session === session) this.stop();
      }, this.sessionMs);
      session.timer.unref?.();
      return 'joined';
    } catch {
      this.report('VOICE_PILOT_JOIN_FAILED');
      return 'unavailable';
    } finally {
      if (session && this.session === session && !session.joined) this.stop();
      if (this.pending === attempt) this.pending = null;
    }
  }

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
    if (!session?.methods || !session.gateway.isCurrent() || data?.guild_id !== this.config.guildId) return;
    if (type === 'VOICE_SERVER_UPDATE') {
      if (!data.endpoint) { this.stop(); return; }
      session.methods.onVoiceServerUpdate(data);
    }
    if (type === 'VOICE_STATE_UPDATE' && data.user_id === session.gateway.botId) {
      // Never follow a moderator move to another channel or remain undeafened.
      if (data.channel_id !== this.config.channelId || data.self_deaf !== true || data.self_mute !== true) {
        this.stop();
        return;
      }
      session.methods.onVoiceStateUpdate(data);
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
    try { session.connection?.destroy(); } catch {}
  }
}
