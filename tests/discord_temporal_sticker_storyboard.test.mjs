import assert from 'node:assert/strict';
import test from 'node:test';
import { createHash } from 'node:crypto';
import { nativeQuotedStickerImage } from '../workers/discord/quoted-sticker.mjs';
import { access, writeFile } from 'node:fs/promises';
import { execFileSync } from 'node:child_process';
import { deflateSync } from 'node:zlib';

import {
  animationFrameCount, temporalFrameIndices, renderTemporalStoryboard,
  TemporalStoryboardError,
} from '../workers/discord/animation-storyboard.mjs';

// Compact, original four-frame artwork fixtures created without network I/O.
const GIF = Buffer.from('R0lGODlhQABAAIEAAP////8AAAAAAAAAACH/C05FVFNDQVBFMi4wAwEAAAAh+QQICQAAACwAAAAAQABAAAAIlwABCBxIsKDBgwgTKlzIsKHDhxAjSpxIsaLFixgzatzIsaPHjyBDihxJsqTJkyhTqlzJsqXLlzBjypxJU2WAmzdrEsTJMyfNnkB9wgxKNCbRoEOPInWpdCnLpkWfQgXacipVqVZxVs2qdWvWl1wDJJ1q1KpMsj+j6gTQc63bt3Djyp1Lt67du3jz6t3Lt6/fv4ADCx4MICAAIfkECAwAAAAsAAAAAEAAQACB/////wAAAAAAAAAACJYAAQgcSLCgwYMIEypcyLChw4cQI0qcSLGixYsYM2rcyLGjx48gQ4ocSbKkyZMoU6pcybKly5cwY8qcSZNmgJs3axLEyTOnzZ5AA8gMSjQm0aAwjxZ1qRRpy6ZLV0J1KnVqz6dWeWLN6pMlV6FMuSa1apRs2aY1j+oceHWt27dw48qdS7eu3bt48+rdy7ev37+AAwvOGxAAIfkECA4AAAAsAAAAAEAAQACB/////wAAAAAAAAAACJYAAQgcSLCgwYMIEypcyLChw4cQI0qcSLGixYsYM2rcyLGjx48gQ4ocSbKkyZMoU6pcybKly5cwY8qcSbNmwgA4cdocmLOnTpo+g/6EKbRozKJCiSJN6nIpU5ZOjUKNGrQl1apTr+a0qnUrV60vuwZQSvXoVZllgUrd6XOn27dw48qdS7eu3bt48+rdy7ev37+AAwuGGxAAIfkECBEAAAAsAAAAAEAAQACB/////wAAAAAAAAAACJYAAQgcSLCgwYMIEypcyLChw4cQI0qcSLGixYsYM2rcyLGjx48gQ4ocSbKkyZMoU6pcybKly5cwY8qcSbPmxAA4cdocmLOnTpo+g/6EKbRozKJCiSJN6nIpU5ZOjUKNGrQl1apTr+a0qnUrV60vuwZQSvXoVZllgUrd6XOn27dw48qdS7eu3bt48+rdy7ev37+AAwuGGRAAOw==', 'base64');
// Build a valid APNG with four actual, independently encoded frames. Node
// tests do not need a platform-specific image generation dependency.
function pngChunk(kind, payload) {
  const tag = Buffer.from(kind, 'ascii');
  const size = Buffer.alloc(4);
  size.writeUInt32BE(payload.length);
  const crcInput = Buffer.concat([tag, payload]);
  let crc = 0xffffffff;
  for (const byte of crcInput) {
    crc ^= byte;
    for (let n = 0; n < 8; n++) {
      crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    }
  }
  const sum = Buffer.alloc(4);
  sum.writeUInt32BE((crc ^ 0xffffffff) >>> 0);
  return Buffer.concat([size, tag, payload, sum]);
}
function animatedPngFixture() {
  const signature = Buffer.from('89504e470d0a1a0a', 'hex');
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(2, 0);
  ihdr.writeUInt32BE(2, 4);
  ihdr[8] = 8;
  ihdr[9] = 6; // RGBA
  const actl = Buffer.alloc(8);
  actl.writeUInt32BE(4, 0);
  const chunks = [pngChunk('IHDR', ihdr), pngChunk('acTL', actl)];
  let sequence = 0;
  for (let frame = 0; frame < 4; frame++) {
    const fctl = Buffer.alloc(26);
    fctl.writeUInt32BE(sequence++, 0);
    fctl.writeUInt32BE(2, 4);
    fctl.writeUInt32BE(2, 8);
    fctl.writeUInt16BE(10, 20);
    fctl.writeUInt16BE(100, 22);
    chunks.push(pngChunk('fcTL', fctl));
    // A green marker enters on the left, crosses to the right, then leaves.
    const background = [255, 255, 255, 255];
    const marker = [0, 200, 0, 255];
    const scanline = Buffer.from([
      0, ...(frame === 1 ? marker : background), ...(frame === 2 ? marker : background),
    ]);
    const compressed = deflateSync(Buffer.concat([scanline, scanline]));
    if (frame === 0) {
      chunks.push(pngChunk('IDAT', compressed));
    } else {
      const fdatSequence = Buffer.alloc(4);
      fdatSequence.writeUInt32BE(sequence++);
      chunks.push(pngChunk('fdAT', Buffer.concat([fdatSequence, compressed])));
    }
  }
  chunks.push(pngChunk('IEND', Buffer.alloc(0)));
  return Buffer.concat([signature, ...chunks]);
}
const APNG = animatedPngFixture();
const sources = [
  { bytes: GIF, formatType: 4, mime: 'image/gif' },
  { bytes: APNG, formatType: 2, mime: 'image/png' },
];

test('Lottie is reported as unsupported without fetching or attaching image bytes', async () => {
  const originalFetch = globalThis.fetch;
  try {
    globalThis.fetch = () => assert.fail('Lottie must not be fetched for visual analysis');
    assert.deepEqual(await nativeQuotedStickerImage({
      sticker_id: '100000000000000006', format_type: 3,
    }), { stage: 'LOTTIE_UNSUPPORTED' });
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('strict GIF/APNG parser verifies complete four-frame native source', () => {
  for (const media of sources) assert.equal(animationFrameCount(media), 4);
  assert.deepEqual(temporalFrameIndices(4), [0, 1, 2, 3]);
  assert.deepEqual(temporalFrameIndices(2), [0, 1]);
});

test('animation inspection refuses wrong format and corrupted frame counts', () => {
  assert.throws(() => animationFrameCount({ ...sources[0], mime: 'image/png' }),
    TemporalStoryboardError);
  assert.throws(() => animationFrameCount({ ...sources[1], bytes: APNG.subarray(0, 45) }),
    TemporalStoryboardError);
  const altered = Buffer.from(APNG);
  const ac = altered.indexOf(Buffer.from('acTL'));
  assert(ac > 0);
  altered.writeUInt32BE(100, ac + 4);
  assert.throws(() => animationFrameCount({ ...sources[1], bytes: altered }),
    TemporalStoryboardError);
  assert.throws(() => animationFrameCount({ ...sources[0], bytes: Buffer.alloc(1024 * 1024 + 1) }),
    TemporalStoryboardError);
});

test('worker renderer uses fixed local ffmpeg arguments, sample order, and cleans files', async () => {
  for (const media of sources) {
    let invoked = false;
    const fakePng = Buffer.alloc(40);
    Buffer.from('89504e470d0a1a0a', 'hex').copy(fakePng, 0);
    fakePng.writeUInt32BE(480, 16);
    fakePng.writeUInt32BE(480, 20);
    const derived = await renderTemporalStoryboard(media, {
      run: async (args) => {
        invoked = true;
        assert(args.includes('-nostdin'));
        assert(args.includes('-max_alloc'));
        assert.match(args[args.indexOf('-vf') + 1], /eq\(n\\,0\).*eq\(n\\,3\)/);
        assert.equal(args[args.length - 1].endsWith('.png'), true);
        await writeFile(args[args.length - 1], fakePng);
      },
    });
    assert(invoked);
    assert.equal(derived.mime, 'image/png');
    assert.equal(derived.frameCount, 4);
    assert.equal(derived.sampledFrames, 4);
    assert.deepEqual(Buffer.from(derived.sourceBytes), Buffer.from(media.bytes));
    assert.deepEqual(derived.bytes, fakePng);
  }
});

let ffmpegAvailable = false;
try {
  execFileSync('ffmpeg', ['-version'], { timeout: 2000, stdio: 'ignore' });
  ffmpegAvailable = true;
} catch { /* CI may run on a host without the worker's Docker dependencies. */ }

test('real ffmpeg preserves movement across the middle tiles in GIF and APNG',
  { skip: !ffmpegAvailable }, async () => {
    for (const media of sources) {
      const result = await renderTemporalStoryboard(media);
      assert(result.bytes.length > 100);
      assert.equal(result.bytes.readUInt32BE(16), 480);
      assert.equal(result.bytes.readUInt32BE(20), 480);
      const pixels = execFileSync('ffmpeg', [
        '-hide_banner', '-loglevel', 'error', '-i', 'pipe:0', '-frames:v', '1',
        '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1',
      ], { input: result.bytes, timeout: 5000 });
      const pixel = (x, y) => [...pixels.subarray((y * 480 + x) * 3, (y * 480 + x) * 3 + 3)];
      if (media.formatType === 4) {
        // The red shape passes through the center only in the two middle frames.
        assert.deepEqual([pixel(120, 120), pixel(360, 120), pixel(120, 360), pixel(360, 360)],
          [[255, 255, 255], [255, 0, 0], [255, 0, 0], [255, 255, 255]]);
      } else {
        assert.deepEqual([pixel(10, 120), pixel(250, 120), pixel(10, 360), pixel(250, 360)],
          [[255, 255, 255], [0, 200, 0], [255, 255, 255], [255, 255, 255]]);
        assert.deepEqual([pixel(230, 120), pixel(470, 120), pixel(230, 360), pixel(470, 360)],
          [[255, 255, 255], [255, 255, 255], [0, 200, 0], [255, 255, 255]]);
      }
    }
  });

test('quoted sticker media converts fetch-verified APNG/GIF to one storyboard, preserving raw hash only',
  { skip: !ffmpegAvailable }, async () => {
    const originalFetch = globalThis.fetch;
    const stickerId = '100000000000000006';
    try {
      for (const media of sources) {
        globalThis.fetch = async (url, options) => {
          assert.equal(options.redirect, 'error');
          assert.equal(url, media.formatType === 4
            ? 'https://media.discordapp.net/stickers/' + stickerId + '.gif'
            : 'https://cdn.discordapp.com/stickers/' + stickerId + '.png');
          return new Response(media.bytes, { status: 200, headers: { 'content-type': media.mime } });
        };
        const result = await nativeQuotedStickerImage({ sticker_id: stickerId, format_type: media.formatType });
        assert.equal(result.stage, 'STORYBOARD_READY');
        assert.equal(result.sampled_frames, 4);
        assert.equal(result.native_content_sha256, createHash('sha256').update(media.bytes).digest('hex'));
        assert.equal(result.image.attachment_id, stickerId);
        assert.notEqual(result.image.content_base64, media.bytes.toString('base64'));
        const derived = Buffer.from(result.image.content_base64, 'base64');
        assert.equal(derived.readUInt32BE(16), 480);
        assert.equal(derived.readUInt32BE(20), 480);
        assert.equal(result.sourceBytes, undefined);
      }
    } finally {
      globalThis.fetch = originalFetch;
    }
  },
);
