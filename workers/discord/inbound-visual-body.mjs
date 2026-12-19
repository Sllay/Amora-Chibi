import { coreJsonBytes } from '../common/core-client.mjs';
import { MAX_INBOUND_IMAGE_BYTES, mimeFromSignature } from './incoming-image.mjs';

const DEFAULT_BODY_BYTES = 4 * 1024 * 1024;
const CORE_ROUTE_BYTES = 5 * 1024 * 1024;
// A conservative recovery target when the peer's actual cap is unknown.
export const VISUAL_413_BODY_BYTES = 256 * 1024;
const PREPARATION_MS = 12_000;
const STICKERS = ['current_sticker', 'quoted_sticker'];

export function visualBodyBudget(value) {
  const bytes = value === undefined ? DEFAULT_BODY_BYTES : Number(value);
  if (!Number.isSafeInteger(bytes) || bytes < 16 * 1024 || bytes > CORE_ROUTE_BYTES) {
    throw new Error('AMORA_DISCORD_CORE_VISUAL_BODY_BYTES must be between 16384 and 5242880');
  }
  return bytes;
}

export function hasVisualPixels(message) {
  return Boolean(!message.incoming_voice_note && (message.incoming_image
    || message.incoming_images?.some(item => item.image)
    || STICKERS.some(key => message[key]?.image)));
}

export function withoutVisualPixels(message) {
  const reduced = { ...message };
  if (reduced.incoming_image) {
    delete reduced.incoming_image;
    reduced.incoming_image_status = 'IMAGE_TRANSPORT_TOO_LARGE';
  }
  if (reduced.incoming_images?.some(item => item.image)) {
    reduced.incoming_images = reduced.incoming_images.map(item => item.image ? {
      attachment_id: item.attachment_id, ingest_status: 'IMAGE_TRANSPORT_TOO_LARGE',
    } : item);
  }
  for (const key of STICKERS) {
    if (!message[key]?.image) continue;
    const { image, native_content_sha256, sampled_frames, ...reference } = message[key];
    reduced[key] = reference;
  }
  return reduced;
}

// Check container headers before giving the static thumbnailer the image.
// The PNG animation control must precede image data. Extended WebP signals
// animation in the VP8X feature byte.
function isAnimatedRaster(bytes, mime) {
  if (mime === 'image/webp') {
    return bytes.length >= 30 && bytes.toString('ascii', 12, 16) === 'VP8X'
      && Boolean(bytes[20] & 0b10);
  }
  if (mime === 'image/png') {
    for (let offset = 8; offset + 12 <= bytes.length;) {
      const type = bytes.toString('ascii', offset + 4, offset + 8);
      if (type === 'acTL') return true;
      if (type === 'IDAT' || type === 'IEND') break;
      offset += 12 + bytes.readUInt32BE(offset);
    }
  }
  return false;
}

export async function fitVisualBody(message, budget, transcode) {
  if (coreJsonBytes(message) <= budget) return message;
  const output = withoutVisualPixels(message);
  if (coreJsonBytes(output) > budget) return null;

  // A storyboard is evidence for specific frames. Preserve it byte for byte,
  // along with its attestation, or deliver just its bound source metadata.
  for (const key of STICKERS) {
    if (!message[key]?.image) continue;
    const withSticker = { ...output, [key]: message[key] };
    if (coreJsonBytes(withSticker) <= budget) output[key] = message[key];
  }

  const deadline = Date.now() + PREPARATION_MS;
  const photos = message.incoming_image
    ? [{ index: null, image: message.incoming_image }]
    : (message.incoming_images || []).flatMap((item, index) => item.image ? [{ index, image: item.image }] : []);
  for (const [position, { index, image }] of photos.entries()) {
    const previous = index === null ? output.incoming_image : output.incoming_images[index];
    const replace = (replacement) => {
      if (index !== null) {
        output.incoming_images[index] = replacement
          ? { attachment_id: image.attachment_id, image: replacement } : previous;
      } else if (replacement) {
        output.incoming_image = replacement;
        delete output.incoming_image_status;
      } else {
        delete output.incoming_image;
        output.incoming_image_status = 'IMAGE_TRANSPORT_TOO_LARGE';
      }
    };
    // Give each remaining photo a share of the available JSON bytes. A
    // small one may keep its original representation, including its MIME.
    const used = coreJsonBytes(output);
    const share = Math.floor((budget - used) / (photos.length - position));
    const target = used + share;
    replace(image);
    if (coreJsonBytes(output) <= target) continue;

    replace({ ...image, content_mime: 'image/webp', content_base64: '' });
    const maxBytes = Math.min(MAX_INBOUND_IMAGE_BYTES, Math.floor((target - coreJsonBytes(output)) / 4) * 3);
    replace(null);
    const budgetMs = deadline - Date.now();
    if (maxBytes < 12 || budgetMs < 200) continue;
    try {
      const bytes = Buffer.from(image.content_base64, 'base64');
      if (isAnimatedRaster(bytes, image.content_mime)) continue;
      const reduced = await transcode(bytes, image.content_mime, { maxBytes, budgetMs, compact: true });
      if (reduced?.mime !== 'image/webp' || !Buffer.isBuffer(reduced.bytes)
          || reduced.bytes.length < 12 || reduced.bytes.length > maxBytes
          || mimeFromSignature(reduced.bytes) !== reduced.mime) continue;
      replace({ ...image, content_mime: reduced.mime, content_base64: reduced.bytes.toString('base64') });
      if (coreJsonBytes(output) > target) replace(null);
    } catch {
      // Metadata remains deliverable if the original is invalid or reduction fails.
    }
  }
  return output;
}
