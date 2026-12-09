// Image generation and editing. This module never looks up a media URL.
import { verifyScreenshotRaster } from './web-screenshot.mjs';

const ENDPOINT = 'https://gen.pollinations.ai/v1/images/generations';
const EDIT_ENDPOINT = 'https://gen.pollinations.ai/v1/images/edits';
export const REFERENCE_MODEL = 'black-forest-labs/flux.2-klein-4b';
const DEFAULT_MODEL = 'black-forest-labs/flux.1-schnell';
const MODELS = new Set([DEFAULT_MODEL, REFERENCE_MODEL]);
const MAX_IMAGE_BYTES = 2_500_000; // Also the ceiling of the existing local raster verifier.
const MAX_BASE64 = 4 * Math.ceil(MAX_IMAGE_BYTES / 3);
const MAX_RESPONSE = MAX_BASE64 + 32_768;
const DIMENSION = 1024;
const FORMATS = new Map([['image/jpeg', 'jpg'], ['image/png', 'png'], ['image/webp', 'webp']]);
const SIZE = `${DIMENSION}x${DIMENSION}`;
export const MAX_PROMPT = 400;
export const MAX_PROMPT_BYTES = 1200;

export function pollinationsConfig(env = process.env) {
  const key = env.AMORA_DISCORD_POLLINATIONS_KEY;
  const model = env.AMORA_DISCORD_POLLINATIONS_MODEL || DEFAULT_MODEL;
  return env.AMORA_DISCORD_POLLINATIONS_ENABLED === '1'
    && typeof key === 'string' && /^sk_[A-Za-z0-9._-]{1,509}$/.test(key) && MODELS.has(model)
    ? { key, model, references: env.AMORA_DISCORD_POLLINATIONS_REFERENCES === '1' } : null;
}

export function imagePrompt(value) {
  if (typeof value !== 'string' || value.length > MAX_PROMPT || Buffer.byteLength(value, 'utf8') > MAX_PROMPT_BYTES) return null;
  // A small boundary for obvious links/credentials/identifiers. This does
  // not establish that free text is free of personal information.
  if (/\p{Cc}|\p{Cf}|@|\b(?:https?:|www\.|(?:sk|pk)_[\w.-]+|\d{7,}|(?:\+\d{1,3}[ .-]?)?(?:\(?\d{2,5}\)?[ .-]?)?\d{4,5}[ .-]\d{4})/iu.test(value)) return null;
  return value.trim() || null;
}

class ImageFailure extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

async function readJson(response, limit) {
  const reader = response.body?.getReader();
  if (!reader) throw new ImageFailure('invalid');
  const chunks = [];
  let size = 0;
  let complete = false;
  try {
    const length = response.headers.get('content-length');
    if (length !== null && (!/^\d+$/.test(length) || Number(length) > limit)) throw new ImageFailure('too_large');
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > limit) throw new ImageFailure('too_large');
      chunks.push(value);
    }
    complete = true;
    try {
      return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks, size)));
    } catch {
      throw new ImageFailure('invalid');
    }
  } finally {
    if (!complete) void reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function failure(response) {
  const status = response.status;
  if (status === 400 || status === 403 || status === 422) {
    const body = await readJson(response, 8192).catch(() => null);
    if (status === 422 || ['content_blocked', 'content_policy_violation'].includes(body?.error?.code)) return 'refused';
  } else {
    void response.body?.cancel().catch(() => {});
  }
  return ({ 401: 'auth', 402: 'budget', 403: 'auth', 429: 'rate' })[status] || 'provider';
}

// Fail closed unless the provider confirms that this key cannot spend
// purchased Pollen. A local estimated cap is not a substitute for that rule.
export async function checkQuestImageKey(config, needsReference, signal, fetchImpl = fetch) {
  if (signal.aborted) return 'cancelled';
  try {
    const response = await fetchImpl('https://gen.pollinations.ai/account/key', {
      method: 'GET', redirect: 'error', signal: AbortSignal.any([signal, AbortSignal.timeout(4500)]),
      headers: { 'Authorization': `Bearer ${config.key}`, 'Accept': 'application/json' },
    });
    if (response.status !== 200) return await failure(response);
    const key = await readJson(response, 8192);
    if (key?.valid !== true || key.type !== 'secret') return 'auth';
    if (key.questPollenOnly !== true) return 'quest_only';
    if (typeof key.pollenBudget === 'number' && key.pollenBudget <= 0) return 'budget';
    const models = key.permissions?.models;
    const selected = needsReference ? REFERENCE_MODEL : config.model;
    if (models !== null && (!Array.isArray(models) || !models.some(m => m === selected || m === 'image'))) return 'auth';
    return 'ok';
  } catch { return signal.aborted ? 'cancelled' : 'provider'; }
}

export async function generateImage(config, prompt, signal, fetchImpl = fetch, references = []) {
  // The command is closed by default, including when the key is absent.
  if (!config) return { code: 'disabled' };
  if (signal.aborted) return { code: 'cancelled' };
  const edit = references.length > 0;
  if (edit && (!config.references || references.length > 2 || references.some(item =>
    typeof item.image_url !== 'string' || !item.image_url.startsWith('data:image/jpeg;base64,')
    || item.image_url.length > MAX_BASE64 + 32))) return { code: 'reference' };
  try {
    const answer = await fetchImpl(edit ? EDIT_ENDPOINT : ENDPOINT, {
      method: 'POST', redirect: 'error', signal,
      headers: {
        'Authorization': `Bearer ${config.key}`, 'Content-Type': 'application/json', 'Accept': 'application/json',
      },
      body: JSON.stringify({
        model: edit ? REFERENCE_MODEL : config.model, prompt, ...(edit ? { image: references } : {}),
        size: SIZE, n: 1, response_format: 'b64_json',
        // The documented "true" alias only enables privacy and secrets.
        safe: 'privacy,secrets,sexual,violence,shield',
      }),
    });
    if (answer.status !== 200) {
      const code = await failure(answer);
      const retry = answer.headers.get('retry-after');
      if (code === 'rate' && retry && /^\d{1,9}(?:\.\d{1,3})?$/.test(retry)) {
        return { code, retryAfterMs: Math.max(60_000, Math.ceil(Number(retry) * 1000)) };
      }
      return { code };
    }
    if (answer.headers.get('content-type')?.split(';')[0].trim().toLowerCase() !== 'application/json') {
      void answer.body?.cancel().catch(() => {});
      return { code: 'invalid' };
    }
    const result = await readJson(answer, MAX_RESPONSE);
    const item = result?.data?.length === 1 && Array.isArray(result.data) ? result.data[0] : null;
    const mime = item?.media_type;
    const ext = FORMATS.get(mime);
    const encoded = item?.b64_json;
    if (!ext || typeof encoded !== 'string' || !encoded.length) return { code: 'invalid' };
    if (encoded.length > MAX_BASE64) return { code: 'too_large' };
    if (encoded.length % 4 || !/^[A-Za-z0-9+/]+={0,2}$/.test(encoded)) return { code: 'invalid' };
    const bytes = Buffer.from(encoded, 'base64');
    if (bytes.length > MAX_IMAGE_BYTES) return { code: 'too_large' };
    if (bytes.toString('base64') !== encoded) return { code: 'invalid' };
    const geometry = !signal.aborted && await verifyScreenshotRaster(bytes, mime);
    if (signal.aborted) return { code: 'cancelled' };
    if (!geometry || geometry.width > DIMENSION || geometry.height > DIMENSION) return { code: 'invalid' };
    return { code: 'ok', bytes, mime, filename: `amora-imagem.${ext}` };
  } catch (error) {
    if (signal.aborted) return { code: 'cancelled' };
    return { code: error instanceof ImageFailure ? error.code : 'provider' };
  }
}
