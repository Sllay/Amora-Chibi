// Small, RAM-only Opus->Ogg muxer for one authenticated Discord voice turn.
import { randomBytes } from 'node:crypto';

export const MAX_CALL_PACKETS = 275; // ~5.5 seconds of ordinary 20 ms frames.
const MAX_SAMPLES = 6 * 48000;
const POLY = Uint32Array.from({ length: 256 }, (_, byte) => {
  let r = byte << 24;
  for (let i = 0; i < 8; i++) r = (r << 1) ^ (r < 0 ? 0x04c11db7 : 0);
  return r >>> 0;
});

function opusSamples(packet) {
  const toc = packet[0];
  const mode = toc >> 3;
  const frame = mode < 12 ? [480, 960, 1920, 2880][mode & 3]
    : mode < 16 ? (mode & 1 ? 960 : 480) : [120, 240, 480, 960][mode & 3];
  const count = (toc & 3) === 0 ? 1 : (toc & 3) === 3 ? (packet[1] || 0) & 63 : 2;
  if (!count || frame * count > 5760) throw new Error('CALL_OPUS_TIMING');
  return frame * count;
}

function page(packet, serial, index, samples, flags) {
  const segments = Math.floor(packet.length / 255) + 1;
  const out = Buffer.allocUnsafe(27 + segments + packet.length);
  out.fill(0, 0, 27);
  out.write('OggS');
  out[5] = flags;
  out.writeBigUInt64LE(BigInt(samples), 6);
  serial.copy(out, 14);
  out.writeUInt32LE(index, 18);
  out[26] = segments;
  out.fill(255, 27, 27 + segments - 1);
  out[26 + segments] = packet.length % 255;
  packet.copy(out, 27 + segments);
  let crc = 0;
  for (const byte of out) crc = ((crc << 8) ^ POLY[(crc >>> 24) ^ byte]) >>> 0;
  out.writeUInt32LE(crc, 22);
  return out;
}

export function muxDiscordCallTurn(packets) {
  if (!Array.isArray(packets) || !packets.length || packets.length > MAX_CALL_PACKETS) return null;
  const serial = randomBytes(4);
  const head = Buffer.alloc(19);
  head.write('OpusHead');
  head[8] = 1;
  head[9] = 2;
  head.writeUInt32LE(48000, 12);
  const tags = Buffer.alloc(16);
  tags.write('OpusTags');
  let samples = 0;
  let size = 0;
  const pages = [page(head, serial, 0, 0, 2), page(tags, serial, 1, 0, 0)];
  try {
    for (const [i, packet] of packets.entries()) {
      if (!Buffer.isBuffer(packet) || !packet.length || packet.length > 1275) return null;
      samples += opusSamples(packet); size += packet.length + 33;
      if (samples > MAX_SAMPLES || size > 112 * 1024) return null;
      pages.push(page(packet, serial, i + 2, samples, i === packets.length - 1 ? 4 : 0));
    }
    return samples >= 48000 * 0.30 ? Buffer.concat(pages) : null;
  } finally {
    for (const bytes of pages) bytes.fill(0);
  }
}
