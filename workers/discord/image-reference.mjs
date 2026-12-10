// References travel only from the owner-selected Discord attachment to the
// edit request, after consent. Never forward CDN URLs, names or metadata.
import { execFile } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { boundedImageResponse, mimeFromSignature, safeMediaUrl } from './incoming-image.mjs';
import { verifyScreenshotRaster } from './web-screenshot.mjs';

const LIMIT = 2_500_000;
const MAX_REFS = 2;
const MIME = new Map([['image/png', 'png'], ['image/jpeg', 'jpg'], ['image/webp', 'webp']]);
const exec = promisify(execFile);
const MIME_BY_EXT = new Map([['png', 'image/png'], ['jpg', 'image/jpeg'],
  ['jpeg', 'image/jpeg'], ['webp', 'image/webp']]);

function referenceUrl(item, channel, application) {
  try { return safeMediaUrl(item, { channel_id: channel }); } catch {}
  // Interaction uploads can use an ephemeral CDN route instead of a
  // channel-message attachment. This branch is only for resolved command data.
  if (typeof item.url !== 'string' || item.url.length > 2048) return null;
  const url = new URL(item.url);
  const [, route, scope, id, filename, ...rest] = url.pathname.split('/');
  if (url.protocol !== 'https:' || !['cdn.discordapp.com', 'media.discordapp.net'].includes(url.hostname)
      || url.username || url.password || url.port || url.hash || route !== 'ephemeral-attachments'
      || !/^[1-9][0-9]{16,19}$/.test(scope ?? '') || (scope !== application && scope !== channel)
      || id !== item.id || !filename || rest.length) return null;
  return url.toString();
}

export function resolveImageReferences(options, resolved, channel, application) {
  // Codes are fixed, safe to show in the ephemeral response and write to logs.
  // Never propagate an exception message or any field from the interaction.
  const reject = code => ({ code, references: null });
  if (options.length > MAX_REFS) return reject('REF_COUNT');
  const ids = new Set();
  const references = [];
  for (const option of options) {
    if (option.type !== 11 || typeof option.value !== 'string'
        || !/^[1-9][0-9]{16,19}$/.test(option.value) || ids.has(option.value)) return reject('REF_OPTION');
    const item = Object.hasOwn(resolved ?? {}, option.value) ? resolved[option.value] : null;
    if (!item || typeof item !== 'object') return reject('REF_MISSING');
    if (item.id !== option.value) return reject('REF_ID');
    const declared = String(item?.content_type ?? '').split(';')[0].toLowerCase().trim();
    const ext = /\.([a-z]+)$/i.exec(String(item?.filename ?? ''))?.[1]?.toLowerCase();
    const mime = !declared || declared === 'application/octet-stream' ? MIME_BY_EXT.get(ext) : declared;
    if (!MIME.has(mime)) return reject('REF_TYPE');
    if (!Number.isSafeInteger(item.size) || item.size < 1 || item.size > LIMIT) return reject('REF_SIZE');
    let url;
    try { url = referenceUrl(item, channel, application); } catch { return reject('REF_URL'); }
    if (!url) return reject('REF_URL');
    ids.add(option.value);
    references.push({ url, mime });
  }
  return { references, code: null };
}

async function cleanRaster(bytes, mime, signal) {
  const geometry = !signal.aborted && await verifyScreenshotRaster(bytes, mime);
  if (!geometry || signal.aborted) return null;
  const dir = await mkdtemp(join(tmpdir(), 'amora-reference-'));
  try {
    const path = join(dir, 'reference.' + MIME.get(mime));
    await writeFile(path, bytes, { mode: 0o600, flag: 'wx' });
    const { stdout } = await exec('ffmpeg', ['-nostdin', '-v', 'error', '-xerror',
      '-max_alloc', '67108864', '-threads', '1', '-protocol_whitelist', 'file,pipe',
      '-f', 'image2', '-pattern_type', 'none', '-i', path, '-map', '0:v:0',
      '-map_metadata', '-1', '-map_chapters', '-1', '-frames:v', '1',
      '-filter_threads', '1', '-vf', "scale=w='min(1024,iw)':h='min(1024,ih)':force_original_aspect_ratio=decrease",
      '-c:v', 'mjpeg', '-threads', '1', '-q:v', '2', '-f', 'image2pipe', 'pipe:1'], {
      encoding: 'buffer', signal, timeout: 5000, maxBuffer: LIMIT, windowsHide: true,
      env: { PATH: process.env.PATH || '/usr/bin:/bin', HOME: tmpdir() },
    });
    if (stdout.length && stdout.length <= LIMIT && mimeFromSignature(stdout) === 'image/jpeg') {
      return 'data:image/jpeg;base64,' + stdout.toString('base64');
    }
    return null;
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}

export async function prepareImageReferences(references, signal, fetchImpl = fetch) {
  const images = [];
  for (const { url, mime } of references) {
    if (signal.aborted) return null;
    try {
      const response = await fetchImpl(url, { method: 'GET', redirect: 'error',
        signal: AbortSignal.any([signal, AbortSignal.timeout(6500)]) });
      if (!response.ok) {
        void response.body?.cancel().catch(() => {});
        return null;
      }
      const bytes = await boundedImageResponse(response, LIMIT);
      if (mimeFromSignature(bytes) !== mime) return null;
      const image_url = await cleanRaster(bytes, mime, signal);
      if (!image_url) return null;
      images.push({ image_url });
    } catch { return null; }
  }
  return images;
}
