const VIEW = 1n << 10n;
const HISTORY = 1n << 16n;
const CONNECT = 1n << 20n;
const MANAGE_MESSAGES = 1n << 13n;
const MANAGE_THREADS = 1n << 34n;
const ADMIN = 1n << 3n;
const READ = VIEW | HISTORY;
export const THREAD = new Set([10, 11, 12]);
const HISTORY_CHANNEL = new Set([0, 2, 5, 13]);
const THREAD_PARENT = new Set([0, 5, 15, 16]);
export const snowflake = value => typeof value === 'string' && /^[1-9][0-9]{16,19}$/.test(value)
  && BigInt(value) <= (1n << 64n) - 1n;
export const has = (perms, requested) => (perms & requested) === requested;

function permissionBits(value) {
  if (typeof value !== 'string' || !/^[0-9]{1,24}$/.test(value)) throw new Error('PERMISSION_DATA');
  return BigInt(value);
}

function guildPermissions(guild, roles, member, id) {
  if (member?.user?.id !== id || !Array.isArray(member.roles) || !snowflake(guild.owner_id)) {
    throw new Error('MEMBER_SCOPE');
  }
  const roleIds = new Set(member.roles);
  const everyone = roles.get(guild.id);
  if (everyone === undefined) throw new Error('MISSING_EVERYONE');
  let bits = everyone;
  for (const id of roleIds) {
    if (!roles.has(id)) throw new Error('MISSING_ROLE');
    bits |= roles.get(id);
  }
  return { id, roleIds, bits, all: guild.owner_id === id || has(bits, ADMIN) };
}

function effective(channel, guildId, principal) {
  if (principal.all) return READ | CONNECT | MANAGE_MESSAGES | MANAGE_THREADS;
  const overrides = channel.permission_overwrites;
  if (!Array.isArray(overrides)) throw new Error('MISSING_OVERRIDES');
  const principalRole = row => row.type === 0 && principal.roleIds.has(row.id);
  const apply = (value, entries) => {
    let deny = 0n, allow = 0n;
    for (const row of entries) {
      deny |= permissionBits(row.deny);
      allow |= permissionBits(row.allow);
    }
    return (value & ~deny) | allow;
  };
  return apply(apply(apply(principal.bits,
    overrides.filter(row => row.type === 0 && row.id === guildId)),
    overrides.filter(principalRole)),
    overrides.filter(row => row.type === 1 && row.id === principal.id));
}

async function guildContext(request, scope, botId) {
  const path = `/guilds/${scope.guildId}`;
  const guild = await request(path);
  if (guild?.id !== scope.guildId || !Array.isArray(guild.roles)) throw new Error('GUILD_SCOPE');
  const roles = new Map(guild.roles.map(role => [role.id, permissionBits(role.permissions)]));
  const bot = guildPermissions(guild, roles, await request(`${path}/members/${botId}`), botId);
  const actor = guildPermissions(guild, roles, await request(`${path}/members/${scope.actorId}`), scope.actorId);
  return { bot, actor };
}

function inGuild(channel, guildId) {
  return snowflake(channel?.id) && channel.guild_id === guildId;
}

async function access(request, channel, scope, principals, parent, requireManage = true) {
  if (!inGuild(channel, scope.guildId)) return false;
  const thread = THREAD.has(channel.type);
  if (thread && (!parent || parent.id !== channel.parent_id || !inGuild(parent, scope.guildId)
      || !THREAD_PARENT.has(parent.type) || typeof channel.thread_metadata?.archived !== 'boolean')) return false;
  const permissionChannel = thread ? parent : channel;
  const botBits = effective(permissionChannel, scope.guildId, principals.bot);
  const actorBits = effective(permissionChannel, scope.guildId, principals.actor);
  const read = [2, 13].includes(permissionChannel.type) ? READ | CONNECT : READ;
  if (!has(botBits, requireManage ? read | MANAGE_MESSAGES : read) || !has(actorBits, read)) return false;
  if (requireManage && thread && channel.thread_metadata.archived && channel.thread_metadata.locked
      && !has(botBits, MANAGE_THREADS)) return false;
  if (channel.type === 12) {
    for (const [principal, bits] of [[principals.bot, botBits], [principals.actor, actorBits]]) {
      if (has(bits, MANAGE_THREADS)) continue;
      const member = await request(`/channels/${channel.id}/thread-members/${principal.id}`);
      if (member?.id !== channel.id || member.user_id !== principal.id) return false;
    }
  }
  return true;
}

export async function openScope(request, scope, botId) {
  const origin = await request(`/channels/${scope.channelId}`);
  if (origin?.id !== scope.channelId) throw new Error('CHANNEL_SCOPE');
  if (!scope.guildId) {
    if (origin.type !== 1 || origin.guild_id != null || origin.recipients?.length !== 1
        || origin.recipients[0].id !== scope.actorId) throw new Error('DIRECT_DM_REQUIRED');
    return { origin };
  }
  if (!inGuild(origin, scope.guildId)) throw new Error('GUILD_SCOPE');
  if (!HISTORY_CHANNEL.has(origin.type) && !THREAD.has(origin.type)
      && !(scope.mode === 'wipe' && THREAD_PARENT.has(origin.type))) throw new Error('CHANNEL_TYPE');
  const principals = await guildContext(request, scope, botId);
  const parent = THREAD.has(origin.type) && snowflake(origin.parent_id)
    ? await request(`/channels/${origin.parent_id}`) : null;
  if (!await access(request, origin, scope, principals, parent, scope.mode !== 'wipe')) throw new Error('PERMISSION_REQUIRED');
  return { origin, principals, parent };
}

export async function mayDeleteIn(request, scope, channelId, context) {
  if (!scope.guildId || scope.mode !== 'wipe') return channelId === context.origin.id;
  const current = await request(`/channels/${channelId}`);
  if (current?.id !== channelId || !(HISTORY_CHANNEL.has(current.type) || THREAD.has(current.type))) return false;
  const parent = THREAD.has(current.type) && snowflake(current.parent_id)
    ? await request(`/channels/${current.parent_id}`) : null;
  return access(request, current, scope, context.principals, parent);
}

const MAX_SCOPE_CHANNELS = 96;
const MAX_THREAD_PAGES = 4;

export async function discover(request, scope, context, gaps) {
  if (scope.mode !== 'wipe') return [context.origin];
  const { principals, origin, parent } = context;
  const channels = await request(`/guilds/${scope.guildId}/channels`);
  if (!Array.isArray(channels)) throw new Error('GUILD_CHANNELS');
  const parents = new Map([[origin.id, origin], ...(parent ? [[parent.id, parent]] : [])]);
  for (const channel of channels) {
    if (inGuild(channel, scope.guildId)) parents.set(channel.id, channel);
    else gaps.add('escopo não verificável');
  }
  const output = new Map();
  const add = async (channel, thread = false) => {
    if (!inGuild(channel, scope.guildId) || (thread && !THREAD.has(channel.type))) {
      gaps.add('escopo não verificável');
      return;
    }
    if (output.has(channel.id)) return;
    if (output.size >= MAX_SCOPE_CHANNELS) {
      gaps.add('limite de canais');
      return;
    }
    try {
      if (await access(request, channel, scope, principals, parents.get(channel.parent_id))) {
        output.set(channel.id, channel);
      } else gaps.add('canais ou tópicos sem acesso ou permissão');
    } catch {
      gaps.add('canais ou tópicos sem acesso ou permissão');
    }
  };
  if (HISTORY_CHANNEL.has(origin.type) || THREAD.has(origin.type)) await add(origin);
  for (const channel of parents.values()) {
    if (HISTORY_CHANNEL.has(channel.type)) await add(channel);
  }

  try {
    const active = await request(`/guilds/${scope.guildId}/threads/active`);
    if (!Array.isArray(active?.threads)) throw new Error('ACTIVE_THREADS');
    for (const thread of active.threads) await add(thread, true);
  } catch {
    gaps.add('tópicos ativos não enumeráveis');
  }

  for (const channel of parents.values()) {
    if (!THREAD_PARENT.has(channel.type)) continue;
    if (output.size >= MAX_SCOPE_CHANNELS) {
      gaps.add('limite de canais');
      break;
    }
    let botBits, actorBits;
    try {
      botBits = effective(channel, scope.guildId, principals.bot);
      actorBits = effective(channel, scope.guildId, principals.actor);
    } catch {
      gaps.add('permissões de tópicos não verificáveis');
      continue;
    }
    if (!has(botBits, READ) || !has(actorBits, READ)) {
      gaps.add('subescopos de tópicos sem acesso');
      continue;
    }
    const paths = [['threads/archived/public', false]];
    if (channel.type === 0) {
      if (has(botBits, MANAGE_THREADS)) paths.push(['threads/archived/private', false]);
      else {
        gaps.add('tópicos privados fora da enumeração do bot');
        paths.push(['users/@me/threads/archived/private', true]);
      }
    }
    for (const [path, joined] of paths) {
      try {
        let before = null;
        for (let page = 0; page < MAX_THREAD_PAGES; page++) {
          const cursor = before ? `&before=${encodeURIComponent(before)}` : '';
          const list = await request(`/channels/${channel.id}/${path}?limit=100${cursor}`);
          if (!Array.isArray(list?.threads) || typeof list.has_more !== 'boolean') throw new Error('ARCHIVES');
          for (const thread of list.threads) {
            if (thread.parent_id === channel.id) await add(thread, true);
            else gaps.add('escopo não verificável');
          }
          if (!list.has_more) break;
          if (!joined) gaps.add('possível empate no cursor de arquivos');
          const last = list.threads.at(-1);
          const next = joined ? last?.id : last?.thread_metadata?.archive_timestamp;
          if ((joined ? !snowflake(next) : !Number.isFinite(Date.parse(next))) || next === before) {
            gaps.add('cursor de arquivo indisponível');
            break;
          }
          if (page + 1 === MAX_THREAD_PAGES) gaps.add('limite de páginas de tópicos');
          before = next;
        }
      } catch {
        gaps.add('arquivos de tópicos não enumeráveis');
      }
    }
  }
  return [...output.values()];
}
