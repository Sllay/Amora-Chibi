// Fetch only the one native, same-channel Discord voice note. Never fetch call
// audio, quoted attachments, general uploaded files, or user-controlled URLs.
export const VOICE_NOTE_MAX_BYTES = 1024 * 1024;
const VOICE_FLAG = 1 << 13;
const id = /^[1-9][0-9]{16,19}$/;
const hosts = new Set(['cdn.discordapp.com', 'media.discordapp.net']);

export async function collectDiscordVoiceNote(message, { ownerId, fetchImpl = fetch } = {}) {
  if (!id.test(String(ownerId || '')) || String(message?.author?.id) !== String(ownerId)
      || message.author.bot || message.guild_id
      || !id.test(String(message.id || '')) || !id.test(String(message.channel_id || ''))
      || (Number(message.flags) & VOICE_FLAG) === 0 || message.content
      || message.sticker_items?.length || message.attachments?.length !== 1) return null;
  const a = message.attachments[0];
  const mime = String(a?.content_type || '').split(';', 1)[0].trim().toLowerCase();
  if (!id.test(String(a?.id || '')) || !['audio/ogg', 'audio/opus'].includes(mime)) return null;

  // A bound failure still reaches Core in order, without leaking the CDN URL.
  const failure = { attachment_id: String(a.id) };
  let url;
  try { url = new URL(a.url); } catch { return failure; }
  const path = new RegExp('^/attachments/' + message.channel_id + '/' + a.id + '/[^/]+$');
  if (url.protocol !== 'https:' || !hosts.has(url.hostname) || url.username || url.password
      || url.port || url.hash || !path.test(url.pathname)
      || !Number.isSafeInteger(a.size) || a.size < 64 || a.size > VOICE_NOTE_MAX_BYTES
      || typeof a.duration_secs !== 'number' || !(a.duration_secs > 0 && a.duration_secs <= 60)) {
    return failure;
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 5000);
  let reader;
  try {
    const res = await fetchImpl(url, { redirect: 'error', signal: controller.signal });
    if (!res.ok || !res.body) return failure;
    reader = res.body.getReader();
    let bytes = 0;
    const chunks = [];
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > a.size) return failure;
      chunks.push(Buffer.from(value));
    }
    if (bytes !== a.size) return failure;
    const audio = Buffer.concat(chunks, bytes);
    if (audio.subarray(0, 5).toString('hex') !== '4f67675300') return failure;
    return { ...failure, duration_seconds: a.duration_secs, content_base64: audio.toString('base64') };
  } catch {
    return failure;
  } finally {
    controller.abort();
    reader?.cancel().catch(() => {});
    clearTimeout(timeout);
  }
}
