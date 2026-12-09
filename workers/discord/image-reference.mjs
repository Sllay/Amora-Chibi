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

export function resolveImageReferences(options, resolved, channel) {
  if (options.length > MAX_REFS) return null;
  const ids = new Set();
  const references = [];
  for (const option of options) {
    if (option.type !== 11 || typeof option.value !== 'string' || ids.has(option.value)) return null;
    const item = Object.hasOwn(resolved ?? {}, option.value) ? resolved[option.value] : null;
    const mime = String(item?.content_type ?? '').split(';')[0].toLowerCase().trim();
    if (!item || item.id !== option.value || !MIME.has(mime)
        || !Number.isSafeInteger(item.size) || item.size < 1 || item.size > LIMIT) return null;
    let url;
    try { url = safeMediaUrl(item, { channel_id: channel }); } catch { return null; }
    ids.add(option.value);
    references.push({ url, mime });
  }
  return references;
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
