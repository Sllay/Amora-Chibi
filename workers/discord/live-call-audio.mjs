// Small, RAM-only Opus->Ogg muxer for one authenticated Discord voice turn.
import { randomBytes } from 'node:crypto';
import { spawn } from 'node:child_process';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';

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


const WINDOW_BYTES = 2 * 320; // 20 ms at 16 kHz.
const MAX_PCM_BYTES = 6 * 16000 * 2;

export function pcmHasCallSignal(pcm) {
  const rms = [];
  for (let start = 0; start + WINDOW_BYTES <= pcm.length; start += WINDOW_BYTES) {
    let sum = 0;
    for (let i = start; i < start + WINDOW_BYTES; i += 2) sum += pcm.readInt16LE(i) ** 2;
    rms.push(Math.sqrt(sum / 320));
  }
  const ordered = [...rms].sort((a, b) => a - b);
  // A quiet floor and a relative rise above steady noise. This is not speaker
  // recognition; Whisper still has to provide credible speech evidence.
  const threshold = Math.max(145, (ordered[Math.floor(ordered.length * 0.2)] ?? 0) * 2);
  let count = 0;
  for (let i = 0; i < rms.length; i++) {
    if (rms[i] >= threshold) count++;
    if (i >= 7 && rms[i - 7] >= threshold) count--;
    if (count >= 4) return true;
  }
  return false;
}

export async function hasCallSignal(ogg, sessionSignal) {
  const signal = AbortSignal.any([sessionSignal, AbortSignal.timeout(1500)]);
  const child = spawn('ffmpeg', ['-nostdin', '-hide_banner', '-loglevel', 'error',
    '-f', 'ogg', '-i', 'pipe:0', '-map', '0:a:0', '-t', '6',
    '-af', 'highpass=f=140,lowpass=f=4400', '-ac', '1', '-ar', '16000',
    '-f', 's16le', 'pipe:1'], { stdio: ['pipe', 'pipe', 'ignore'], signal });
  const exited = new Promise(resolve => {
    child.once('error', () => resolve(false));
    child.once('close', code => resolve(code === 0));
  });
  const chunks = [];
  const collect = async () => {
    let n = 0;
    for await (const chunk of child.stdout) {
      chunks.push(chunk);
      n += chunk.length;
      if (n > MAX_PCM_BYTES) throw new Error('CALL_INPUT_PCM_TOO_LONG');
    }
  };
  const read = collect();
  try {
    const [ok] = await Promise.all([exited, pipeline(Readable.from([ogg]), child.stdin, { signal }), read]);
    if (!ok || signal.aborted) throw new Error('CALL_INPUT_PCM_DECODE');
    const pcm = Buffer.concat(chunks);
    try { return pcmHasCallSignal(pcm); }
    finally { pcm.fill(0); }
  } finally {
    // Drain the reader before wiping every in-memory frame, including on abort.
    if (child.exitCode === null && child.signalCode === null) child.kill();
    await Promise.allSettled([exited, read]);
    for (const chunk of chunks) chunk.fill(0);
  }
}
