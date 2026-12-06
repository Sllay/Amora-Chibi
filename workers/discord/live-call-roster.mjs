// Gateway voice state is the entitlement signal; never infer a roster from
// whoever happens to speak, Discord roles, or a partial/reconnected socket.
export class LiveCallRoster {
  constructor(config) { this.config = config; this.reset(); }
  reset() { this.states = null; this.revision = (this.revision || 0) + 1; }
  dispatch(type, data) {
    const cfg = this.config;
    if (!cfg || (data?.guild_id ?? data?.id) !== cfg.guildId) return false;
    if (type === 'GUILD_DELETE') { this.reset(); return true; }
    if (type === 'GUILD_CREATE') {
      this.reset();
      if (!data.unavailable && Array.isArray(data.voice_states)) {
        if (new Set(data.voice_states.map(x => x?.user_id)).size === data.voice_states.length
            && data.voice_states.every(x => typeof x?.user_id === 'string' && typeof x?.channel_id === 'string')) {
          this.states = new Map(data.voice_states.map(x => [x.user_id, x.channel_id]));
        }
      }
      return true;
    }
    if (type !== 'VOICE_STATE_UPDATE' || !this.states) return false;
    if (typeof data.user_id !== 'string' || !(data.channel_id === null || typeof data.channel_id === 'string')) {
      this.reset(); return true;
    }
    const was = this.states.get(data.user_id);
    if (data.channel_id === null) this.states.delete(data.user_id);
    else this.states.set(data.user_id, data.channel_id);
    const changed = was !== data.channel_id && (was === cfg.channelId || data.channel_id === cfg.channelId);
    if (changed) this.revision++;
    return changed;
  }
  ownerChannel() { return this.states?.get(this.config?.ownerId) ?? null; }
  solo(botId) {
    if (!this.states || this.states.get(this.config.ownerId) !== this.config.channelId) return false;
    return [...this.states].every(([user, channel]) => channel !== this.config.channelId
      || user === botId || user === this.config.ownerId);
  }
}

export function isPrivateLiveChannel(channel, { guildId, channelId, ownerId, botId }, guildRoles = []) {
  if (channel?.id !== channelId || channel?.guild_id !== guildId || channel?.type !== 2) return false;
  const privateBits = (1n << 10n) | (1n << 20n); // VIEW_CHANNEL | CONNECT
  const overwrites = channel.permission_overwrites;
  if (!Array.isArray(overwrites)) return false;
  const everyone = overwrites.filter(row => row?.id === guildId && row?.type === 0);
  if (everyone.length !== 1) return false;
  // Only a role Discord marks as managed by this exact bot is exclusive.
  // Names, arbitrary bot-held roles and copied IDs are not proof.
  const managedByBot = new Set((Array.isArray(guildRoles) ? guildRoles : [])
    .filter(role => role?.id && role.managed === true && role.tags?.bot_id === botId)
    .map(role => role.id));
  const bits = raw => {
    if (typeof raw !== 'string' || !/^\d{1,21}$/.test(raw)) throw new Error('DISCORD_PERMISSION_BITS');
    return BigInt(raw);
  };
  try {
    if ((bits(everyone[0].deny) & privateBits) !== privateBits) return false;
    return overwrites.every(row => (row.type === 1 && [ownerId, botId].includes(row.id))
      || (row.type === 0 && managedByBot.has(row.id))
      || (bits(row.allow) & privateBits) === 0n);
  } catch { return false; }
}
