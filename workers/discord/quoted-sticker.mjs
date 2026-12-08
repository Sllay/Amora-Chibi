import { createHash } from 'node:crypto';
import { renderTemporalStoryboard } from './animation-storyboard.mjs';
import { fetchDiscordStickerMedia } from './sticker-media.mjs';

const SNOWFLAKE = /^[0-9]{17,20}$/;
const SUBJECT = /\b(?:figurinha|sticker|adesivo)s?\b/iu;
// A JavaScript word boundary does not treat the ê in "vê" as a letter.
const VISUAL = /\b(?:express[aã]o|carinha|cara|rosto|descrev[ea]|descrever|o que (?:voc[eê]|tu) v[êe])(?![\p{L}\p{N}_])/iu;

// Keep this explicit wording aligned with the Core matcher.
const DIRECT_VISUAL = /^(?:(?:<@!?\d{17,20}>|@?amora)[ ,:]+)*(?:veja|vê|ve|ver|olha|olhe|o que aparece) +(?:essa|esta|nessa|nesta|a) +(?:figurinha|sticker|adesivo)[ ?!.]*$/iu;
const visualRequest = (content = '') => SUBJECT.test(content) && (VISUAL.test(content) || DIRECT_VISUAL.test(content.trim()));
const DM_VISUAL = /^(?:amora[ ,:]+)?(?:o que (?:voc[eê]|tu) v[êe]|o que aparece|o que tem|(?:consegue|tu consegue|você consegue) ver)(?: +(?:aqui|isso|nessa figurinha|nesta figurinha|essa figurinha))?[ ?!.]*$/iu;
const dmVisual = content => visualRequest(content) || DM_VISUAL.test(content.trim());
const sameGuild = (value, guild) => value == null || value === guild;

// Literal address is not a ping: require it at the start, and do not
// countermand an actual mention of another account.
const LEADING_VOCATIVE = /^\s*@?amora(?:[ \t]*[,!?:;–—-][ \t]*|[ \t]+)\S/iu;
const nativeMention = (message, botUserId) =>
  Array.isArray(message.mentions) && message.mentions.some(actor => actor?.id === botUserId);
const literalAddress = message => (message.mentions?.length ?? 0) === 0
  && LEADING_VOCATIVE.test(message.content ?? '');

const MAX_BYTES = 1024 * 1024;
let mediaInFlight = false;

export function inspectNativeCurrentSticker(message, botUserId, runtime) {
  const stickers = message?.sticker_items;
  const dm = !message?.guild_id;
  const content = message?.content ?? '';
  if (!botUserId || !Array.isArray(stickers) || !stickers.length
      || !(dm ? !content.trim() || dmVisual(content) : visualRequest(content))) {
    return { reason: 'NOT_REQUEST' };
  }
  const validId = value => typeof value === 'string' && SNOWFLAKE.test(value);
  const mention = nativeMention(message, botUserId);
  const literal = literalAddress(message);
  const ref = message.message_reference;
  let repliedToBot = false;
  if (ref != null) {
    const entry = runtime?.state?.(message.channel_id, ref.message_id);
    const target = message.referenced_message ?? entry?.message;
    repliedToBot = Boolean((ref.type == null || ref.type === 0)
      && validId(ref.message_id) && message.id !== ref.message_id
      && (ref.channel_id == null || ref.channel_id === message.channel_id)
      && sameGuild(ref.guild_id, message.guild_id)
      && !entry?.deleted && message.referenced_message !== null && target
      && target.id === ref.message_id && target.channel_id === message.channel_id
      && sameGuild(target.guild_id, message.guild_id)
      && target.author?.id === botUserId && target.author.bot === true && !target.webhook_id);
  }
  if (!dm && !mention && !repliedToBot && !literal) return { reason: 'NOT_REQUEST' };
  // If a non-bot reference and a current sticker coexist there are two possible
  // readings. Do not substitute the current image for the cited content.
  if (ref != null && !repliedToBot) return { reason: 'AMBIGUOUS_CURRENT_AND_CITED' };
  if (stickers.length !== 1 || (message.attachments?.length ?? 0) !== 0
      || ![message.id, message.author?.id, message.channel_id, stickers[0]?.id].every(validId)
      || (!dm && !validId(message.guild_id))
      || ![1, 2, 3, 4].includes(stickers[0].format_type)
      || message.webhook_id || message.author.bot
      || (Number.isInteger(message.type) && message.type !== 0 && message.type !== 19)) {
    return { reason: 'CURRENT_NOT_SINGLE_NATIVE_STICKER' };
  }
  return {
    reason: dm ? 'CURRENT_BOUND_OWNER_DM' : repliedToBot ? 'CURRENT_BOUND_BOT_REPLY' : mention ? 'CURRENT_BOUND_MENTION' : 'CURRENT_BOUND_VOCATIVE',
    repliedToBot,
    reference: {
      source_message_id: message.id,
      source_actor_id: message.author.id,
      channel_id: message.channel_id,
      guild_id: message.guild_id ?? null,
      sticker_id: stickers[0].id,
      format_type: stickers[0].format_type,
    },
  };
}

export function inspectNativeQuotedSticker(message, botUserId, runtime) {
  const dm = !message?.guild_id;
  if (!message || !botUserId
      || (dm ? !message.message_reference || !dmVisual(message.content ?? '')
        || (message.attachments?.length ?? 0) > 0 || (message.sticker_items?.length ?? 0) > 0
        : (!nativeMention(message, botUserId) && !(message.message_reference && literalAddress(message)))
          || !visualRequest(message.content ?? ''))) {
    return { reason: 'NOT_REQUEST' };
  }
  const { message_reference: ref } = message;
  const validId = value => typeof value === 'string' && SNOWFLAKE.test(value);
  if (!ref || ![message.id, message.author?.id, message.channel_id,
    ref.message_id].every(validId) || (!dm && !validId(message.guild_id)) || (ref.type != null && ref.type !== 0)
      || message.id === ref.message_id
      || (ref.channel_id != null && ref.channel_id !== message.channel_id)
      || !sameGuild(ref.guild_id, message.guild_id)
      || message.webhook_id || message.author?.bot) return { reason: 'REFERENCE_NOT_NATIVE_SAME_CHANNEL' };
  const local = runtime?.state?.(message.channel_id, ref.message_id);
  if (local?.deleted || (local && local.revision !== 1) || message.referenced_message === null) {
    return { reason: 'SOURCE_DELETED_OR_CHANGED' };
  }
  // Omitted means Discord did not fetch it; explicit null means deleted.
  // Only the exact, unedited locally observed Gateway message fills omission.
  const target = message.referenced_message ?? local?.message;
  if (!target) return { reason: 'SOURCE_NOT_INCLUDED_OR_OBSERVED' };
  if (target.id !== ref.message_id || target.channel_id !== message.channel_id
      || !sameGuild(target.guild_id, message.guild_id)
      || (Number.isInteger(target.type) && target.type !== 0 && target.type !== 19)
      || target.author?.bot || target.webhook_id || target.edited_timestamp
      || target.author?.id !== message.author.id) return { reason: 'SOURCE_NOT_SAME_OWNER_MESSAGE' };
  const items = target.sticker_items;
  if (!Array.isArray(items) || items.length !== 1 || !validId(items[0]?.id)
      || ![1, 2, 3, 4].includes(items[0].format_type)) return { reason: 'SOURCE_HAS_NO_SINGLE_KNOWN_STICKER' };
  return {
    reason: message.referenced_message ? 'GATEWAY_BOUND' : 'LOCAL_GATEWAY_BOUND',
    reference: {
      source_message_id: target.id,
      source_actor_id: target.author.id,
      channel_id: target.channel_id,
      guild_id: message.guild_id ?? null,
      sticker_id: items[0].id,
      format_type: items[0].format_type,
    },
  };
}

export function nativeQuotedSticker(message, botUserId, runtime) {
  return inspectNativeQuotedSticker(message, botUserId, runtime).reference ?? null;
}

export async function nativeQuotedStickerImage(reference) {
  if (reference.format_type === 3) return { stage: 'LOTTIE_UNSUPPORTED' };
  if (mediaInFlight) return { stage: 'MEDIA_BUSY' };
  mediaInFlight = true;
  try {
    const deadline = AbortSignal.timeout(4_000);
    let media;
    try {
      media = await fetchDiscordStickerMedia(
        { nativeId: reference.sticker_id, formatType: reference.format_type },
        {
          timeoutMs: 4_000,
          maxBytes: MAX_BYTES,
          fetchImpl: (url, options) => fetch(url, {
            ...options, signal: AbortSignal.any([options.signal, deadline]),
          }),
        },
      );
    } catch (error) {
      const stage = error?.code === 'STICKER_TOO_LARGE' ? 'MEDIA_TOO_LARGE'
        : error?.code === 'STICKER_FETCH_TIMEOUT' || deadline.aborted ? 'MEDIA_TIMEOUT'
        : error?.code === 'STICKER_FETCH_HTTP_ERROR' ? 'MEDIA_HTTP_ERROR'
        : 'MEDIA_REJECTED';
      return { stage };
    }
    let bytes = media.bytes;
    let temporal = {};
    if (reference.format_type === 2 || reference.format_type === 4) {
      try {
        const storyboard = await renderTemporalStoryboard(media);
        bytes = storyboard.bytes;
        temporal = {
          native_content_sha256: createHash('sha256').update(media.bytes).digest('hex'),
          sampled_frames: storyboard.sampledFrames,
        };
      } catch (error) {
        return { stage: error?.code === 'TEMPORAL_RENDER_TIMEOUT'
          ? 'STORYBOARD_TIMEOUT' : 'STORYBOARD_UNAVAILABLE' };
      }
    }
    if (bytes.length > MAX_BYTES) return { stage: 'MEDIA_TOO_LARGE' };
    return {
      stage: temporal.sampled_frames ? 'STORYBOARD_READY' : 'PNG_READY',
      image: {
        attachment_id: reference.sticker_id, content_mime: 'image/png',
        content_base64: Buffer.from(bytes).toString('base64'),
      },
      ...temporal,
    };
  } finally {
    mediaInFlight = false;
  }
}
