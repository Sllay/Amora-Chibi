import { fetchDiscordStickerMedia } from './sticker-media.mjs';

const SNOWFLAKE = /^[0-9]{17,20}$/;
const SUBJECT = /\b(?:figurinha|sticker|adesivo)s?\b/iu;
const VISUAL = /\b(?:express[aã]o|carinha|cara|rosto|descrev[ea]|descrever|o que (?:voc[eê]|tu) v[êe])\b/iu;

export function nativeQuotedSticker(message, botUserId) {
  const { message_reference: ref, referenced_message: target } = message ?? {};
  const validId = value => typeof value === 'string' && SNOWFLAKE.test(value);
  if (![message?.id, message?.author?.id, message?.channel_id, message?.guild_id,
    target?.id, target?.author?.id].every(validId)
      || !ref || (ref.type != null && ref.type !== 0)
      || message.id === target.id || ref.message_id !== target.id
      || (ref.channel_id != null && ref.channel_id !== message.channel_id)
      || target.channel_id !== message.channel_id
      || (ref.guild_id != null && ref.guild_id !== message.guild_id)
      || (target.guild_id != null && target.guild_id !== message.guild_id)
      || (Number.isInteger(target.type) && target.type !== 0 && target.type !== 19)
      || message.webhook_id || target.author.bot || target.webhook_id || target.edited_timestamp
      || target.author.id !== message.author.id
      || !botUserId || !Array.isArray(message.mentions)
      || !message.mentions.some(actor => actor?.id === botUserId)
      || !SUBJECT.test(message.content ?? '') || !VISUAL.test(message.content ?? '')) return null;
  const items = target.sticker_items;
  if (!Array.isArray(items) || items.length !== 1 || !validId(items[0]?.id)
      || ![1, 2, 3, 4].includes(items[0].format_type)) return null;
  return {
    source_message_id: target.id,
    source_actor_id: target.author.id,
    channel_id: target.channel_id,
    guild_id: message.guild_id,
    sticker_id: items[0].id,
    format_type: items[0].format_type,
  };
}

export async function nativeQuotedStickerImage(reference) {
  // Only static PNG for the synchronous path. Other formats need the
  // dedicated animated sticker renderer. Never take a URL from the payload.
  if (reference.format_type !== 1) return null;
  const deadline = AbortSignal.timeout(4_000);
  const media = await fetchDiscordStickerMedia(
    { nativeId: reference.sticker_id, formatType: 1 },
    {
      timeoutMs: 4_000,
      maxBytes: 320 * 1024,
      fetchImpl: (url, options) => fetch(url, {
        ...options, signal: AbortSignal.any([options.signal, deadline]),
      }),
    },
  );
  return {
    attachment_id: reference.sticker_id,
    content_mime: media.mime,
    content_base64: Buffer.from(media.bytes).toString('base64'),
  };
}
