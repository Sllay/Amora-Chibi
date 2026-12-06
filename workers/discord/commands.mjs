export const AMORA_COMMAND_NAME = 'amora';

const ACTION_CHOICES = [
  { name: 'Status', value: 'status' },
  { name: 'Conectar', value: 'connect' },
  { name: 'Desconectar', value: 'disconnect' },
  { name: 'Checar', value: 'check' },
];
const ACTION_VALUES = new Set(ACTION_CHOICES.map((item) => item.value));

const CALL_CHOICES = [
  { name: 'Piloto de chamada: entrar', value: 'call_join' },
  { name: 'Piloto de chamada: sair', value: 'call_leave' },
];

const PLAY_CHOICES = [
  { name: 'Piloto de chamada: entrar para teste de voz', value: 'call_join_playback' },
  { name: 'Piloto de chamada: tocar amostra fixa', value: 'call_play_sample' },
];

function voiceChoices(voicePilot, playback, live) {
  return voicePilot ? [...CALL_CHOICES, ...(playback ? PLAY_CHOICES : []),
    ...(live ? [{ name: 'Call ao vivo (envia sua voz à Groq)', value: 'call_live' }] : [])] : [];
}

export function discordAmoraCommandDefinition({ voicePilot = false, playback = false, live = false } = {}) {
  return {
    name: AMORA_COMMAND_NAME,
    type: 1,
    description: voicePilot ? 'Controle de presença e piloto de chamada da Amora' : 'Controle de presença textual da Amora no Discord',
    options: [
      {
        type: 3,
        name: 'acao',
        description: voicePilot ? 'Ação de presença ou chamada' : 'Ação de presença',
        required: true,
        choices: [...ACTION_CHOICES, ...voiceChoices(voicePilot, playback, live)].map((item) => ({ ...item })),
      },
    ],
  };
}

export function parseDiscordAmoraInteraction(interaction, { voicePilot = false, playback = false, live = false } = {}) {
  if (!interaction || interaction.type !== 2 || interaction.data?.name !== AMORA_COMMAND_NAME) return null;
  const actorId = interaction.member?.user?.id || interaction.user?.id || null;
  if (!actorId) return null;
  const option = Array.isArray(interaction.data?.options)
    ? interaction.data.options.find((item) => item?.name === 'acao')
    : null;
  const action = String(option?.value || '');
  if (!ACTION_VALUES.has(action) && !(voicePilot && interaction.member?.user?.id
      && voiceChoices(voicePilot, playback, live).some((choice) => choice.value === action))) return null;
  if (!interaction.id || !interaction.token || !interaction.application_id) return null;
  return {
    action,
    actorId: String(actorId),
    applicationId: String(interaction.application_id),
    interactionId: String(interaction.id),
    interactionToken: String(interaction.token),
    guildId: interaction.guild_id ? String(interaction.guild_id) : null,
    channelId: interaction.channel_id || interaction.channel?.id ? String(interaction.channel_id || interaction.channel.id) : null,
  };
}

// Match a small anchored grammar. No dialogue model or quoted text can execute a call action.
export function parseOwnerCallText(content, { requireName = false } = {}) {
  if (typeof content !== 'string' || content.length > 140) return null;
  const text = content.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().trim().replace(/[ \t]+/g, ' ');
  if (requireName && !/^amora[,:]? /.test(text)) return null;
  const head = /^(?:amora[,:]? )?(?:por favor[,:]? )?/;
  const command = text.replace(head, '').replace(/[.!?]+$/, '');
  if (/^(?:entra|entre|entrar|vem|venha|venha para a|pode entrar) (?:na |pra |para a )?(?:call|chamada)(?: (?:em )?que (?:eu )?(?:estou|to|tou)| (?:comigo|em que eu estiver))?$/.test(command)
      || /^(?:entra|entre|entrar|pode entrar) (?:na minha call|na minha chamada)$/.test(command)) return 'call_follow';
  if (/^(?:sai|saia|sair|pode sair) (?:da call|da chamada)$/.test(command)) return 'call_leave';
  return null;
}

export function discordDeferredInteractionResponse({ ephemeral = true } = {}) {
  return {
    type: 5,
    data: ephemeral ? { flags: 64 } : {},
  };
}

export function discordInteractionEdit(content) {
  return {
    content: String(content || '').slice(0, 2000),
    allowed_mentions: { parse: [] },
  };
}
