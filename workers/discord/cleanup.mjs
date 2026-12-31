import { randomBytes } from 'node:crypto';
import { discordInteractionEdit } from './commands.mjs';
import { discover, mayDeleteIn, openScope, snowflake, THREAD } from './cleanup-scope.mjs';

const PREFIX = 'amora-cleanup:';
const NAMES = new Set(['delete-voce', 'delete', 'wipe']);
const EPOCH = 1_420_070_400_000;
const DAY = 86_400_000;
const PREVIEW_TTL = 60_000;
const INTERACTION_REPLAY_TTL = 15 * 60_000;
const MAX_MESSAGES = 500;
const MAX_PAGES = 8;
// Keep the final private edit comfortably inside the 15-minute interaction window.
const EXECUTION_WINDOW = 12 * 60_000;
const EXECUTION_REQUESTS = 2_000;
// The documented deletable types. Future/unknown types and thread starters stay untouched.
const DELETABLE = new Set([0, 6, 7, 8, 9, 10, 11, 12, 14, 15, 16, 17, 18,
  19, 20, 22, 23, 24, 25, 26, 27, 28, 29, 31, 32, 36, 37, 38, 39, 44, 46]);
const createdAt = id => Number(BigInt(id) >> 22n) + EPOCH;
const silence = { parse: [] };

export function cleanupCommands() {
  return [
    { name: 'delete-voce', type: 1, description: 'Apagar mensagens da Amora nesta DM',
      integration_types: [0], contexts: [1] },
    ...['delete', 'wipe'].map(name => ({
      name, type: 1, integration_types: [0], contexts: [0],
      description: name === 'delete' ? 'Limpar mensagens neste canal ou tópico' : 'Limpar mensagens neste servidor',
      options: [
        { type: 6, name: 'usuario', description: 'Apagar só as mensagens deste usuário' },
        { type: 5, name: 'all', description: 'Apagar mensagens de todos os autores elegíveis' },
      ],
    })),
  ];
}

function intent(interaction, ownerId, applicationId) {
  const dm = interaction.context === 1 && interaction.guild_id == null && interaction.channel?.type === 1;
  const guild = interaction.context === 0 && snowflake(interaction.guild_id)
    && (interaction.channel?.guild_id == null || interaction.channel.guild_id === interaction.guild_id);
  const installation = interaction.authorizing_integration_owners?.['0'];
  if (installation !== (guild ? interaction.guild_id : '0')) return null;
  const user = dm ? interaction.user : guild ? interaction.member?.user : null;
  const channelId = interaction.channel_id ?? interaction.channel?.id;
  if (!snowflake(ownerId) || user?.id !== ownerId || user.bot === true
      || !snowflake(channelId) || (interaction.channel?.id && interaction.channel.id !== channelId)
      || !snowflake(interaction.id) || !snowflake(applicationId) || applicationId !== interaction.application_id) return null;
  return { actorId: ownerId, guildId: guild ? interaction.guild_id : null, channelId };
}

function target(interaction, scope, botId) {
  const mode = interaction.data.name;
  const options = interaction.data.options ?? [];
  if (interaction.data.type !== 1 || !Array.isArray(options)) return null;
  if (mode === 'delete-voce') return !scope.guildId && options.length === 0 ? { mode, authorId: botId } : null;
  if (!scope.guildId || options.length !== 1) return null;
  const [option] = options;
  if (option?.name === 'usuario' && option.type === 6 && snowflake(option.value)) return { mode, authorId: option.value };
  if (option?.name === 'all' && option.type === 5 && option.value === true) return { mode, authorId: null };
  return null;
}

function previewText(scope, found) {
  const goal = scope.mode === 'delete-voce' ? 'mensagens da Amora'
    : scope.authorId ? `mensagens de <@${scope.authorId}>` : 'todos os autores elegíveis';
  const location = !scope.guildId ? 'esta DM'
    : scope.mode === 'wipe' ? 'este servidor, nos canais e tópicos acessíveis' : 'somente este canal ou tópico';
  const coverage = found.gaps.size ? `Cobertura parcial: ${[...found.gaps].join('; ')}.` : 'Escopo enumerado dentro dos limites.';
  return `Prévia · ${goal} · ${location}\n${found.count} mensagem(ns) em ${found.groups.length} canal(is) com resultados. `
    + `${found.protectedCount} protegida(s) ou de tipo desconhecido. ${coverage}\n`
    + (found.count ? 'A confirmação vale por 60 segundos, apenas para esta seleção.' : 'Nada selecionado para apagar.');
}

export class DiscordCleanup {
  constructor({ rest, ownerId, live, report, journal = null, now = Date.now, sleep = ms => new Promise(resolve => setTimeout(resolve, ms)) }) {
    this.rest = rest;
    this.ownerId = snowflake(ownerId) ? ownerId : null;
    this.live = live;
    this.report = report;
    this.now = now;
    this.sleep = sleep;
    this.preview = null;
    this.busy = false;
    this.draining = false;
    this.journal = journal;
    this.inflight = new Map();
    this.seen = new Map();
    this.cooldownUntil = 0;
  }

  startDrain() {
    this.draining = true;
    this.preview = null;
  }

  get drained() {
    return this.draining && !this.busy && this.inflight.size === 0;
  }

  sweep() {
    const now = this.now();
    if (this.preview?.expires <= now) this.preview = null;
    for (const [key, value] of this.seen) if (value <= now) this.seen.delete(key);
  }

  async isCleanupDelete(applicationId, channel, id) {
    if (!this.journal) return false;
    if (!snowflake(applicationId)) {
      this.report('CLEANUP_RECEIPT_SCOPE_UNAVAILABLE');
      return true;
    }
    const pending = this.inflight.get(`${applicationId}/${channel}/${id}`);
    if (pending) return pending;
    try {
      const state = await this.journal.get(applicationId, channel, id);
      if (state === 'armed' || state === 'uncertain') this.report('CLEANUP_RECEIPT_AMBIGUOUS_EVENT');
      return state !== null;
    } catch {
      // Do not irreversibly invalidate memory when a configured journal
      // cannot attest that this event is independent of a cleanup.
      this.report('CLEANUP_RECEIPT_READ_FAILED');
      return true;
    }
  }

  async cleanupDeletes(applicationId, channel, ids) {
    const unique = [...new Set(ids)];
    if (!this.journal || !unique.length) return new Set();
    if (!snowflake(applicationId)) {
      this.report('CLEANUP_RECEIPT_SCOPE_UNAVAILABLE');
      return new Set(unique);
    }
    const blocked = new Set(), lookup = [];
    try {
      // Snapshot current in-flight promises before any await. A confirmed
      // rejection releases its receipt; all other outcomes protect memory.
      const pending = unique.map(id => [id, this.inflight.get(`${applicationId}/${channel}/${id}`)]);
      for (const [id, outcome] of pending) {
        if (!outcome) lookup.push(id);
        else if (await outcome !== false) blocked.add(id);
      }
      // Gateway batches normally fit 100. Larger input is serialized, never
      // Promise.all against the bounded PG pool. Validate ALL before delivery.
      for (let offset = 0; offset < lookup.length; offset += 100) {
        const batch = lookup.slice(offset, offset + 100);
        const states = await this.journal.getMany(applicationId, channel, batch);
        if (!(states instanceof Map) || !batch.every(id => states.has(id)
            && [null, 'armed', 'accepted', 'uncertain'].includes(states.get(id)))) {
          throw new Error('CLEANUP_RECEIPT_INVALID_RESPONSE');
        }
        for (const id of batch) {
          const state = states.get(id);
          if (state === 'armed' || state === 'uncertain') this.report('CLEANUP_RECEIPT_AMBIGUOUS_EVENT');
          if (state !== null) blocked.add(id);
        }
      }
      return blocked;
    } catch {
      this.report('CLEANUP_RECEIPT_READ_FAILED');
      return new Set(unique); // including earlier chunks: no partial invalidation
    }
  }

  io(deadline, current, { continuing = false } = {}) {
    let budget = continuing ? EXECUTION_REQUESTS : 320;
    const limited = () => Object.assign(new Error('COOLDOWN'), { status: 429 });
    const waitForCooldown = async () => {
      if (!current() || budget <= 0 || this.now() >= deadline) throw new Error('WORK_LIMIT');
      while (this.cooldownUntil > this.now()) {
        if (!continuing || this.cooldownUntil >= deadline) throw limited();
        await this.sleep(this.cooldownUntil - this.now());
        if (!current() || this.now() >= deadline) throw new Error('WORK_LIMIT');
      }
    };
    const request = async (path, options = {}) => {
      for (let attempt = 0; continuing || attempt < 2; attempt++) {
        await waitForCooldown();
        if (!current() || budget-- <= 0 || this.now() >= deadline) throw new Error('WORK_LIMIT');
        try {
          return await this.rest.request(path, {
            ...options, maxAttempts: 1, timeoutMs: Math.min(4000, deadline - this.now()),
          });
        } catch (error) {
          if (error?.status !== 429) throw error;
          const delay = Number.isFinite(error.retryAfterMs) ? Math.max(250, Math.ceil(error.retryAfterMs)) : 1000;
          this.cooldownUntil = Math.max(this.cooldownUntil, this.now() + delay);
          // On a rejected write, release the durable reservation before waiting.
          // Only the execution loop may retry it, after rechecking scope and age.
          if (continuing) {
            if (options.method && options.method !== 'GET') throw error;
          } else {
            if (attempt || delay > 8000 || this.cooldownUntil >= deadline) throw error;
            await this.sleep(delay);
          }
        }
      }
    };
    request.waitForCooldown = waitForCooldown;
    return request;
  }

  callback(interaction, type, data) {
    return this.rest.request(`/interactions/${interaction.id}/${encodeURIComponent(interaction.token)}/callback`,
      { method: 'POST', auth: false, maxAttempts: 1, timeoutMs: 1500, body: { type, ...(data && { data }) } });
  }

  edit(interaction, text, components = []) {
    return this.rest.request(`/webhooks/${interaction.application_id}/${encodeURIComponent(interaction.token)}/messages/@original`,
      { method: 'PATCH', auth: false, maxAttempts: 1, timeoutMs: 3500,
        body: { ...discordInteractionEdit(text), components } });
  }

  async handle(interaction, applicationId, botId) {
    const component = interaction?.type === 3 && typeof interaction.data?.custom_id === 'string'
      && interaction.data.custom_id.startsWith(PREFIX);
    const command = interaction?.type === 2 && NAMES.has(interaction.data?.name);
    if (!component && !command) return false;
    if (typeof interaction.token !== 'string' || !interaction.token || !snowflake(interaction.id)) return true;
    this.sweep();
    const respond = message => this.callback(interaction, 4, { content: message, flags: 64, allowed_mentions: silence });
    const scope = intent(interaction, this.ownerId, applicationId);
    const current = () => this.ownerId === scope?.actorId && this.live(applicationId, botId);
    try {
      if (!scope || !snowflake(botId) || !current()) {
        await respond('Limpeza indisponível para esta conta ou neste contexto.');
        return true;
      }
      if (this.draining) {
        await respond('Limpeza pausada durante a migração. Nenhuma nova exclusão foi iniciada.');
        return true;
      }
      if (!this.journal) {
        await respond('Limpeza indisponível sem registro durável configurado.');
        return true;
      }
      if (this.seen.has(interaction.id) || this.seen.size >= 2048) return true;
      this.seen.set(interaction.id, this.now() + INTERACTION_REPLAY_TTL);
      if (component) {
        await this.button(interaction, scope, current, botId, respond);
      } else {
        const selection = target(interaction, scope, botId);
        if (!selection) await respond('Escolha exatamente um alvo (usuario ou all:true) no contexto do comando.');
        else if (this.busy || this.preview) await respond('Já há uma limpeza em andamento ou aguardando confirmação.');
        else await this.offer(interaction, { ...scope, ...selection }, current, botId);
      }
    } catch {
      this.report('CLEANUP_INTERACTION_FAILED');
    }
    return true;
  }

  async offer(interaction, scope, current, botId) {
    this.busy = true;
    try {
      await this.callback(interaction, 5, { flags: 64 });
      const request = this.io(this.now() + 35_000, current);
      let found;
      try {
        const context = await openScope(request, scope, botId);
        found = await this.snapshot(request, scope, context, interaction.id);
      } catch (error) {
        await this.edit(interaction, error?.status === 429 ? 'Limite de requisições do Discord. Nenhuma exclusão iniciada.'
          : 'Escopo ou permissões não puderam ser verificados. Nenhuma exclusão iniciada.');
        return;
      }
      const nonce = randomBytes(18).toString('hex');
      const buttons = found.count ? [{ type: 1, components: [
        { type: 2, style: 4, label: 'Confirmar exclusão', custom_id: `${PREFIX}${nonce}:confirm` },
        { type: 2, style: 2, label: 'Cancelar', custom_id: `${PREFIX}${nonce}:cancel` },
      ] }] : [];
      const preview = await this.edit(interaction, previewText(scope, found), buttons);
      if (!this.draining && found.count && snowflake(preview?.id) && current()) {
        this.preview = { nonce, messageId: preview.id, scope, found, botId, applicationId: interaction.application_id, expires: this.now() + PREVIEW_TTL };
      }
      this.report('CLEANUP_PREVIEW', `selected=${found.count} channels=${found.groups.length} partial=${Boolean(found.gaps.size)}`);
    } finally {
      this.busy = false;
    }
  }

  async button(interaction, scope, current, botId, respond) {
    const preview = this.preview;
    const prefix = preview && `${PREFIX}${preview.nonce}:`;
    const action = prefix && interaction.data.custom_id.startsWith(prefix)
      ? interaction.data.custom_id.slice(prefix.length) : null;
    if (interaction.data.component_type !== 2 || !preview || !['confirm', 'cancel'].includes(action) || interaction.message?.id !== preview.messageId
        || preview.botId !== botId || preview.applicationId !== interaction.application_id || scope.channelId !== preview.scope.channelId
        || scope.guildId !== preview.scope.guildId || scope.actorId !== preview.scope.actorId) {
      await respond('Prévia indisponível, expirada ou já utilizada.');
      return;
    }
    // Claim synchronously before awaiting Discord, so only one button can win.
    this.preview = null;
    this.busy = true;
    try {
      await this.callback(interaction, 6);
      if (action === 'cancel') {
        await this.edit(interaction, 'Limpeza cancelada. Nenhuma mensagem foi apagada por esta prévia.');
        this.report('CLEANUP_CANCELLED');
        return;
      }
      await this.edit(interaction, 'Limpeza em andamento, só para as mensagens da prévia. '
        + 'Se o Discord limitar as requisições, vou aguardar e continuar.').catch(() => {});
      const result = await this.execute(preview, current);
      const { accepted, absent, denied, failed, uncertain, unattempted } = result;
      const summary = `aceitas=${accepted} ausentes=${absent} permissão=${denied} falhas=${failed} incertas=${uncertain} não_tentadas=${unattempted}`;
      const coverage = [...preview.found.gaps, ...result.gaps];
      this.report('CLEANUP_RESULT', summary);
      await this.edit(interaction, `Resultado: ${summary}. Solicitações em lote aceitas não confirmam a remoção individual. `
        + (coverage.length ? `Cobertura parcial: ${[...new Set(coverage)].join('; ')}.` : 'A execução ficou restrita à seleção da prévia.'));
    } finally {
      this.busy = false;
    }
  }

  async snapshot(request, scope, context, beforeId) {
    const gaps = new Set();
    const channels = await discover(request, scope, context, gaps);
    const found = { count: 0, protectedCount: 0, groups: [], gaps };
    for (const channel of channels) {
      if (found.count >= MAX_MESSAGES) { gaps.add('limite de 500 mensagens'); break; }
      const ids = [];
      let before = beforeId;
      try {
        for (let page = 0; page < MAX_PAGES; page++) {
          const body = await request(`/channels/${channel.id}/messages?limit=100&before=${before}`);
          if (!Array.isArray(body) || body.length > 100) throw new Error('HISTORY');
          if (!body.length) break;
          let next = before;
          const seen = new Set();
          for (const message of body) {
            const { id, channel_id, type, author, flags, webhook_id } = message;
            if (!snowflake(id) || channel_id !== channel.id || BigInt(id) >= BigInt(before) || seen.has(id)) {
              gaps.add('histórico com página inconsistente');
              continue;
            }
            seen.add(id);
            if (BigInt(id) < BigInt(next)) next = id;
            if (!snowflake(author?.id)) { gaps.add('autor indisponível no histórico'); continue; }
            if (scope.authorId && (author.id !== scope.authorId || webhook_id != null)) continue;
            if (scope.mode === 'delete-voce' && author.bot !== true) continue;
            if (!DELETABLE.has(type) || (THREAD.has(channel.type) && id === channel.id)
                || (Number.isInteger(flags) && (flags & (1 << 5)) !== 0)) {
              found.protectedCount++;
              continue;
            }
            ids.push(id);
            found.count++;
            if (found.count >= MAX_MESSAGES) break;
          }
          if (found.count >= MAX_MESSAGES) { gaps.add('limite de 500 mensagens'); break; }
          if (body.length < 100) break;
          if (next === before) { gaps.add('cursor de histórico indisponível'); break; }
          if (page + 1 === MAX_PAGES) gaps.add('limite de páginas de histórico');
          before = next;
        }
      } catch (error) {
        gaps.add(error?.status === 429 ? 'limite de requisições' : 'histórico não enumerável ou limite de trabalho');
      }
      if (ids.length) found.groups.push({ channelId: channel.id, ids });
    }
    return found;
  }

  async remove(request, applicationId, channelId, ids, bulk) {
    let reserved;
    try {
      reserved = await this.journal.reserve(applicationId, channelId, ids);
    } catch (error) {
      this.report('CLEANUP_RECEIPT_RESERVE_FAILED');
      throw new Error(error?.message === 'RECEIPT_CAPACITY' ? 'RECEIPT_CAPACITY' : 'RECEIPT_UNAVAILABLE');
    }
    if (reserved.length !== ids.length) {
      // A reservation is all-or-nothing. Never repeat an already submitted
      // or ambiguous destructive request, including an overlapping batch.
      throw new Error('RECEIPT_ALREADY_RECORDED');
    }
    let resolve;
    const outcome = new Promise(done => { resolve = done; });
    const keys = ids.map(id => `${applicationId}/${channelId}/${id}`);
    for (const key of keys) this.inflight.set(key, outcome);

    let error = null;
    let state = 'accepted';
    try {
      if (bulk) await request(`/channels/${channelId}/messages/bulk-delete`, { method: 'POST', body: { messages: ids } });
      else await request(`/channels/${channelId}/messages/${ids[0]}`, { method: 'DELETE' });
    } catch (cause) {
      error = cause;
      state = cause?.code === 'NETWORK_ERROR' || cause?.code === 'TIMEOUT' || cause?.status >= 500
        ? 'uncertain' : null;
    }
    try {
      await this.journal.settle(applicationId, channelId, ids, state);
    } catch {
      // The durable armed record still protects against later invalidation.
      this.report('CLEANUP_RECEIPT_SETTLE_FAILED');
      state = 'uncertain';
      error = Object.assign(new Error('RECEIPT_OUTCOME_UNCERTAIN'), { code: 'RECEIPT_OUTCOME_UNCERTAIN' });
    } finally {
      resolve(state !== null);
      for (const key of keys) this.inflight.delete(key);
    }
    if (error) throw error;
  }

  async execute(preview, current) {
    const { scope, found, botId, applicationId } = preview;
    const result = { accepted: 0, absent: 0, denied: 0, failed: 0, uncertain: 0,
      unattempted: found.count, gaps: new Set() };
    const request = this.io(this.now() + EXECUTION_WINDOW, current, { continuing: true });
    let context;
    try {
      context = await openScope(request, scope, botId);
    } catch (error) {
      result.gaps.add(error?.status === 429 ? 'limite de requisições' : 'escopo ou permissões mudaram');
      return result;
    }
    for (const { channelId, ids } of found.groups) {
      try {
        if (!await mayDeleteIn(request, scope, channelId, context)) throw new Error('SCOPE_CHANGED');
      } catch (error) {
        result.gaps.add(error?.status === 429 ? 'limite de requisições' : 'canal sem acesso ou fora do escopo');
        continue;
      }
      const pending = [...ids];
      let recheck = false;
      while (pending.length) {
        try {
          await request.waitForCooldown();
          if (recheck) {
            context = await openScope(request, scope, botId);
            if (!await mayDeleteIn(request, scope, channelId, context)) throw new Error('SCOPE_CHANGED');
            recheck = false;
          }
        } catch (error) {
          result.gaps.add(error?.status === 429 ? 'limite de requisições'
            : error?.message === 'WORK_LIMIT' ? 'limite de trabalho' : 'escopo ou permissões mudaram');
          return result;
        }
        // Recompute after rate-limit waits so old messages never enter a bulk request.
        const threshold = this.now() - 14 * DAY + 60_000;
        const recent = scope.guildId ? pending.filter(id => createdAt(id) > threshold).slice(0, 100) : [];
        const bulk = recent.length >= 2;
        const batch = bulk ? recent : pending.slice(0, 1);
        try {
          await this.remove(request, applicationId, channelId, batch, bulk);
          result.accepted += batch.length;
        } catch (error) {
          if (['RECEIPT_UNAVAILABLE', 'RECEIPT_ALREADY_RECORDED'].includes(error?.message)) {
            result.gaps.add(error.message === 'RECEIPT_ALREADY_RECORDED'
              ? 'seleção já registrada; não foi repetida' : 'registro durável indisponível');
            return result;
          }
          if (error?.status === 429) {
            recheck = true;
            continue;
          }
          if (['WORK_LIMIT', 'RECEIPT_CAPACITY'].includes(error?.message)) {
            result.gaps.add('limite de trabalho');
            return result;
          }
          if (error?.code === 'RECEIPT_OUTCOME_UNCERTAIN') {
            result.uncertain += batch.length;
            result.unattempted -= batch.length;
            result.gaps.add('resultado enviado sem confirmação do registro');
            return result;
          }
          if (!bulk && error?.status === 404 && error.discordCode === 10008) result.absent++;
          else if (error?.status === 403) {
            result.denied += batch.length;
            result.unattempted -= batch.length;
            result.gaps.add('permissão removida durante a execução');
            break;
          } else if (error?.code === 'NETWORK_ERROR' || error?.code === 'TIMEOUT' || error?.status >= 500) {
            result.uncertain += batch.length;
          } else result.failed += batch.length;
        }
        result.unattempted -= batch.length;
        const used = new Set(batch);
        for (let i = pending.length - 1; i >= 0; i--) if (used.has(pending[i])) pending.splice(i, 1);
      }
    }
    return result;
  }
}
