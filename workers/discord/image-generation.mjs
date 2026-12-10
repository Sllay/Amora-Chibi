import { randomBytes } from 'node:crypto';
import { discordDeferredInteractionResponse, discordInteractionEdit } from './commands.mjs';
import { checkQuestImageKey, generateImage, imagePrompt, MAX_PROMPT } from './pollinations.mjs';
import { prepareImageReferences, resolveImageReferences } from './image-reference.mjs';

const NAME = 'imagem';
const PREFIX = 'amora-imagem:';
const WINDOW = 60_000;
const MAX_PENDING = 16;
const MAX_STARTS = 3;
const MAX_SEEN = 512;
const DISABLED = 'Geração de imagens indisponível neste worker.';
const CONSENT = 'Ao confirmar, só a descrição será enviada ao Pollinations, que pode consumir saldo. ';
const REFERENCE_CONSENT = 'Ao confirmar, a descrição e os anexos selecionados serão enviados ao Pollinations, que pode consumir saldo. '
  + 'Use apenas arte fictícia, sem pessoas reais nem informação privada. ';
const COMMON_CONSENT = 'A imagem pode ser armazenada e acessada por quem obtiver o link do provedor, mesmo fora da galeria. '
  + 'A resposta aqui é efêmera. Use apenas descrições fictícias, sem dados pessoais, links ou segredos. '
  + 'Esta confirmação expira em 60 segundos. Depois do envio, cancelar aqui pode não interromper a geração ou a cobrança.';
const REPLIES = {
  disabled: DISABLED,
  quest_only: 'O piloto exige uma chave configurada para gastar só créditos grátis (Quest Pollen). Nenhuma imagem foi solicitada.',
  reference: 'Não consegui baixar ou ler os anexos pelo Discord. Nenhuma imagem foi enviada ao provedor.',
  auth: 'A credencial de geração está indisponível ou sem permissão.',
  budget: 'O saldo ou orçamento de geração do provedor não é suficiente.',
  refused: 'O provedor recusou esta descrição por sua política de conteúdo.',
  rate: 'O provedor limitou as solicitações. Aguarde antes de iniciar um novo pedido.',
  invalid: 'O provedor não entregou uma imagem válida no formato esperado.',
  too_large: 'A imagem recebida excedeu o limite de tamanho.',
  provider: 'O provedor de imagem está indisponível. O pedido não será reenviado automaticamente.',
  timeout: 'O tempo de espera acabou. O provedor ainda pode concluir ou cobrar esta solicitação.',
  cancelled: 'Geração cancelada aqui. O provedor ainda pode concluir ou cobrar uma solicitação já enviada.',
};
const snowflake = id => typeof id === 'string' && /^[1-9][0-9]{16,19}$/.test(id);

export function imageCommand(references = false) {
  return {
    name: NAME, type: 1, description: 'Gerar uma imagem após confirmar o envio ao Pollinations',
    integration_types: [0], contexts: [1],
    options: [{
      name: 'prompt', type: 3, description: 'Descrição fictícia, sem dados pessoais, links ou segredos',
      required: true, max_length: MAX_PROMPT,
    }, ...(references ? [
      { name: 'referencia', type: 11, description: 'Imagem fictícia de referência (opcional)' },
      { name: 'referencia2', type: 11, description: 'Segunda imagem de referência (opcional)' },
    ] : [])],
  };
}

function identity(interaction, applicationId) {
  const actor = interaction.user;
  const channel = interaction.channel;
  if (interaction.application_id !== applicationId || interaction.context !== 1 || interaction.guild_id != null
      || interaction.authorizing_integration_owners?.['0'] !== '0' || channel?.type !== 1
      || !snowflake(channel.id) || (interaction.channel_id && interaction.channel_id !== channel.id)
      || !snowflake(actor?.id) || actor.bot === true) return null;
  return { actor: actor.id, channel: channel.id };
}

function formForImage(image) {
  const form = new FormData();
  form.append('payload_json', JSON.stringify({
    ...discordInteractionEdit('Imagem gerada.'), components: [],
    attachments: [{ id: 0, filename: image.filename, description: 'Imagem gerada a partir da descrição' }],
  }));
  form.append('files[0]', new Blob([image.bytes], { type: image.mime }), image.filename);
  return form;
}

export class DiscordImageGeneration {
  constructor({ rest, config, ownerId, fetchImpl = fetch, timeoutMs = 25_000, now = Date.now, report }) {
    this.rest = rest;
    this.config = config;
    this.ownerId = snowflake(ownerId) ? ownerId : null;
    this.fetchImpl = fetchImpl;
    this.timeoutMs = timeoutMs;
    this.now = now;
    this.report = report;
    this.pending = new Map();
    this.seen = new Map();
    this.recent = new Map();
    this.active = null;
    this.starts = [];
    this.providerReadyAt = 0;
    this.registered = null;
  }

  async register(applicationId) {
    if (!this.config || !this.ownerId || !snowflake(applicationId) || this.registered === applicationId) return;
    await this.rest.request(`/applications/${applicationId}/commands`, {
      method: 'POST', maxAttempts: 1, timeoutMs: 2500, body: imageCommand(this.config.references),
    });
    this.registered = applicationId;
  }

  drop(job) {
    this.pending.delete(job.nonce);
    job.prompt = null;
    job.references = null;
    clearTimeout(job.expiration);
  }

  stop() {
    for (const job of this.pending.values()) this.drop(job);
    this.active?.controller.abort();
  }

  sweep(now) {
    for (const [id, until] of this.seen) if (until <= now) this.seen.delete(id);
    for (const [actor, until] of this.recent) if (until <= now) this.recent.delete(actor);
    for (const job of this.pending.values()) if (job.expires <= now) this.drop(job);
    this.starts = this.starts.filter(time => time + WINDOW > now);
  }

  callback(interaction, body) {
    return this.rest.request(`/interactions/${interaction.id}/${encodeURIComponent(interaction.token)}/callback`,
      { method: 'POST', auth: false, maxAttempts: 1, timeoutMs: 1500, body });
  }

  edit(interaction, body, multipart) {
    return this.rest.request(`/webhooks/${interaction.application_id}/${encodeURIComponent(interaction.token)}/messages/@original`,
      { method: 'PATCH', auth: false, maxAttempts: 1, timeoutMs: 5000, body, multipart });
  }

  async handle(interaction, applicationId, live) {
    const command = interaction?.type === 2 && interaction.data?.name === NAME;
    const button = interaction?.type === 3 && typeof interaction.data?.custom_id === 'string'
      && interaction.data.custom_id.startsWith(PREFIX);
    if (!command && !button) return false;
    if (!snowflake(interaction.id) || !snowflake(interaction.application_id) || interaction.application_id !== applicationId
        || typeof interaction.token !== 'string' || !interaction.token) return true;
    const reply = message => this.callback(interaction, {
      type: 4, data: { ...discordInteractionEdit(message), flags: 64 },
    });
    try {
      if (!this.config || !this.ownerId || !live()) await reply(DISABLED);
      else {
        const who = identity(interaction, applicationId);
        if (!who) await reply('Use este comando na DM direta com a Amora.');
        else if (who.actor !== this.ownerId) await reply('Este comando é exclusivo do proprietário.');
        else {
          const now = this.now();
          this.sweep(now);
          if (this.seen.has(interaction.id)) return true;
          if (this.seen.size >= MAX_SEEN) await reply('Há muitas interações neste momento. Tente mais tarde.');
          else {
            this.seen.set(interaction.id, now + 15 * WINDOW);
            if (command) await this.offer(interaction, who, now, reply);
            else await this.button(interaction, who, now, live, reply);
          }
        }
      }
    } catch {
      this.report('POLLINATIONS_INTERACTION_FAILED');
    }
    return true;
  }

  async offer(interaction, who, now, reply) {
    const options = interaction.data.options;
    const [option, ...attachmentOptions] = Array.isArray(options) ? options : [];
    const names = attachmentOptions.map(item => item?.name);
    const prompt = interaction.data.type === 1 && option?.name === 'prompt'
      && option.type === 3 && imagePrompt(option.value);
    if (!prompt) {
      await reply('Envie uma descrição fictícia de até 400 caracteres, sem dados pessoais, links ou segredos.');
      return;
    }
    const selection = attachmentOptions.length === 0 ? { references: [] } :
      !this.config.references ? { code: 'REF_DISABLED' } :
      new Set(names).size !== names.length || !names.every(name => ['referencia', 'referencia2'].includes(name))
        ? { code: 'REF_OPTION' }
        : resolveImageReferences(attachmentOptions, interaction.data.resolved?.attachments, who.channel, interaction.application_id);
    const { references, code, urlReasons } = selection;
    if (code) {
      this.report('POLLINATIONS_REFERENCE_REJECTED', `code=${code}`);
      if (urlReasons) {
        this.report('POLLINATIONS_REFERENCE_URL_DETAIL', `primary=${urlReasons[0]} proxy=${urlReasons[1]}`);
      }
      await reply(`Não consegui validar os anexos recebidos do Discord (${code}). Nenhuma imagem foi enviada ao provedor.`);
      return;
    }
    if (this.pending.size >= MAX_PENDING || this.recent.has(who.actor) || this.active?.actor === who.actor
        || [...this.pending.values()].some(job => job.actor === who.actor)) {
      await reply('Já há um pedido seu recente ou o serviço está ocupado. Tente mais tarde.');
      return;
    }
    const nonce = randomBytes(18).toString('hex');
    const job = { ...who, nonce, prompt, references, expires: now + WINDOW };
    this.pending.set(nonce, job);
    job.expiration = setTimeout(() => this.drop(job), WINDOW);
    job.expiration.unref();
    try {
      await this.callback(interaction, discordDeferredInteractionResponse({ ephemeral: true }));
      const message = await this.edit(interaction, {
        ...discordInteractionEdit((references.length ? REFERENCE_CONSENT : CONSENT) + COMMON_CONSENT),
        components: [{ type: 1, components: [
          { type: 2, style: 1, label: 'Confirmar envio', custom_id: `${PREFIX}${nonce}:confirm` },
          { type: 2, style: 2, label: 'Cancelar', custom_id: `${PREFIX}${nonce}:cancel` },
        ] }],
      });
      if (!snowflake(message?.id)) this.drop(job);
      else job.messageId = message.id;
    } catch (error) {
      this.drop(job);
      throw error;
    }
  }

  async button(interaction, who, now, live, reply) {
    const [nonce, action] = interaction.data.custom_id.slice(PREFIX.length).split(':');
    const job = this.pending.get(nonce) || (this.active?.nonce === nonce ? this.active : null);
    if (!job || interaction.data.component_type !== 2 || !['confirm', 'cancel'].includes(action)
        || job.actor !== who.actor || job.channel !== who.channel || !job.messageId
        || interaction.message?.id !== job.messageId || job.delivering
        || (action === 'confirm' && !this.pending.has(nonce))) {
      await reply('Este pedido expirou ou já foi utilizado.');
      return;
    }
    if (action === 'cancel') {
      if (job === this.active) job.controller.abort();
      else this.drop(job);
      await this.callback(interaction, { type: 6 });
      if (job !== this.active && !job.controller) await this.edit(interaction, {
        ...discordInteractionEdit('Pedido cancelado antes do envio ao Pollinations.'), components: [],
      });
      return;
    }
    if (this.active || this.starts.length >= MAX_STARTS || this.recent.has(who.actor) || now < this.providerReadyAt) {
      await reply('O serviço está ocupado ou em intervalo de segurança. Nenhuma imagem foi solicitada.');
      return;
    }

    // Claim synchronously before the interaction ACK. A duplicate click
    // cannot create a second billable request while this ACK is pending.
    const { prompt, references } = job;
    this.drop(job);
    job.controller = new AbortController();
    this.active = job;
    try {
      await this.callback(interaction, { type: 6 });
      let image = { code: 'cancelled' };
      if (!job.controller.signal.aborted && live()) {
        const started = this.now();
        this.starts.push(started);
        this.recent.set(who.actor, started + WINDOW);
        const deadline = AbortSignal.timeout(this.timeoutMs);
        const signal = AbortSignal.any([job.controller.signal, deadline]);
        const keyState = this.config.references
          ? await checkQuestImageKey(this.config, references.length > 0, signal, this.fetchImpl) : 'ok';
        if (keyState !== 'ok') image = { code: keyState };
        else if (live() && !signal.aborted) {
          const prepared = references.length ? await prepareImageReferences(references, signal, this.fetchImpl) : [];
          // In particular, a failed reference may never become text-only.
          if (!live() || signal.aborted) image = { code: 'cancelled' };
          else if (!prepared) image = { code: 'reference' };
          else image = await generateImage(this.config, prompt, signal, this.fetchImpl, prepared);
        }
        if (deadline.aborted) image = { code: 'timeout' };
        if (image.code === 'rate') this.providerReadyAt = this.now() + (image.retryAfterMs ?? WINDOW);
      }
      if (job.controller.signal.aborted || !live()) image = { code: 'cancelled' };
      job.delivering = true;
      this.report('POLLINATIONS_RESULT', `code=${image.code}`);
      if (image.code === 'ok') await this.edit(interaction, undefined, formForImage(image));
      else await this.edit(interaction, { ...discordInteractionEdit(REPLIES[image.code]), components: [] });
    } finally {
      this.active = null;
    }
  }
}
