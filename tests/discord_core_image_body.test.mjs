import assert from 'node:assert/strict';
import { execFile, spawnSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { createServer } from 'node:http';
import test from 'node:test';
import { crc32, deflateSync } from 'node:zlib';
import { fitVisualBody } from '../workers/discord/inbound-visual-body.mjs';
import { transcodeOversizedImage } from '../workers/discord/incoming-image-transform.mjs';
import { coreJsonBytes, MessagingCoreClient } from '../workers/common/core-client.mjs';
import { DiscordWorker } from '../workers/discord/worker.mjs';

const CHANNEL = '123456789012345678';
const ATTACHMENT = '987654321098765432';
const LIMIT = 256 * 1024;

function chunk(type, data) {
  const name = Buffer.from(type);
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length);
  name.copy(out, 4);
  data.copy(out, 8);
  out.writeUInt32BE(crc32(Buffer.concat([name, data])), out.length - 4);
  return out;
}

function noisyPng(side = 768, animated = false, alphaShape = false) {
  const stride = 4 * side + 1;
  const rgba = Buffer.alloc(stride * side);
  let seed = 413;
  for (let offset = 0; offset < rgba.length; offset += stride) {
    for (let x = 1; x < stride; x++) {
      seed ^= seed << 13;
      seed ^= seed >>> 17;
      seed ^= seed << 5;
      rgba[offset + x] = alphaShape && x % 4 === 0
        ? (x > side * 2 ? 255 : 90) : seed & 255;
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(side, 0);
  header.writeUInt32BE(side, 4);
  header[8] = 8;
  header[9] = 6;
  const compressed = deflateSync(rgba);
  const prefix = [Buffer.from('89504e470d0a1a0a', 'hex'), chunk('IHDR', header)];
  const end = chunk('IEND', Buffer.alloc(0));
  if (!animated) return Buffer.concat([...prefix, chunk('IDAT', compressed), end]);
  const animation = Buffer.alloc(8);
  animation.writeUInt32BE(2);
  const frame = Buffer.alloc(26);
  frame.writeUInt32BE(side, 4);
  frame.writeUInt32BE(side, 8);
  frame.writeUInt16BE(1, 20);
  frame.writeUInt16BE(10, 22);
  const first = chunk('fcTL', frame);
  frame.writeUInt32BE(1);
  const sequence = Buffer.from([0, 0, 0, 2]);
  return Buffer.concat([
    ...prefix, chunk('acTL', animation), first, chunk('IDAT', compressed),
    chunk('fcTL', frame), chunk('fdAT', Buffer.concat([sequence, compressed])), end,
  ]);
}

async function withWorker(t, limit, fn, config = {}, png = noisyPng()) {
  const requests = [];
  const server = createServer(async (req, res) => {
    const chunks = [];
    for await (const part of req) chunks.push(part);
    const body = Buffer.concat(chunks);
    const status = body.length > limit ? 413 : 200;
    requests.push({
      bytes: body.length, length: Number(req.headers['content-length']), status, path: req.url,
      envelope: JSON.parse(body),
    });
    res.writeHead(status, { 'content-type': 'application/json' });
    res.end(JSON.stringify({ decision: { action: 'respond' }, outbound: [] }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => server.close(resolve)));
  const worker = new DiscordWorker({
    token: 'fixture', remoteProcessingAllowed: true,
    core: new MessagingCoreClient({
      token: 'w'.repeat(32), baseUrl: 'http://127.0.0.1:' + server.address().port, platform: 'discord',
    }),
    ...config,
  });
  worker.botUserId = '555555555555555555';
  worker.referencedAuthorId = async () => null;
  worker.beginTypingProgress = () => () => {};
  const photo = {
    id: '111111111111111111', channel_id: CHANNEL, guild_id: null,
    content: 'Você vê a imagem? 🟣', author: { id: '222222222222222222', bot: false },
    timestamp: '2026-11-16T10:00:00Z', mentions: [],
    attachments: [{
      id: ATTACHMENT, filename: 'synthetic.png', content_type: 'image/png', size: png.length,
      url: `https://cdn.discordapp.com/attachments/${CHANNEL}/${ATTACHMENT}/synthetic.png?ex=abc`,
    }],
  };
  const actualFetch = globalThis.fetch;
  t.mock.method(globalThis, 'fetch', (url, options) => {
    if (String(url).startsWith('https://cdn.discordapp.com/')) return Promise.resolve(new Response(png));
    assert.ok(String(url).startsWith('http://127.0.0.1:'), 'All HTTP must stay on loopback');
    return actualFetch(url, options);
  });
  await fn({ worker, photo, requests, png });
}

function stubWebp(size) {
  const bytes = Buffer.alloc(size);
  bytes.write('RIFF', 0);
  bytes.writeUInt32LE(size - 8, 4);
  bytes.write('WEBPVP8 ', 8);
  return bytes;
}

test('strict Core HTTP limit accepts the first measured retry with pixels', async t => {
  await withWorker(t, LIMIT, async ({ worker, photo, requests, png }) => {
    worker.recompressIncomingImage = async (input, mime, { maxBytes }) => {
      assert.deepEqual(input, png);
      assert.equal(mime, 'image/png');
      // A compressor fills its allowance. The transport must budget Base64 + envelope.
      return { bytes: stubWebp(Math.min(maxBytes, 500_000)), mime: 'image/webp' };
    };
    await worker.deliverNormalized(photo);
    console.log('worker-to-core HTTP (bytes/status):', requests.map(row => [row.bytes, row.status]));
    assert.deepEqual(requests.map(row => row.status), [413, 200]);
    assert.ok(requests[1].envelope.incoming_image);
    assert.equal(requests[1].envelope.incoming_image.content_mime, 'image/webp');
    for (const row of requests) {
      assert.equal(row.path, '/v1/messaging/worker/inbound');
      assert.equal(row.length, row.bytes);
      assert.equal(row.envelope.text, photo.content);
      assert.equal(row.envelope.message_id, requests[0].envelope.message_id);
      assert.equal(row.envelope.native_message_id, requests[0].envelope.native_message_id);
      assert.equal(row.envelope.transport_revision, requests[0].envelope.transport_revision);
      assert.deepEqual(row.envelope.attachments, requests[0].envelope.attachments);
    }
  });
});

test('configured Core budget avoids a known-too-large first request', async t => {
  await withWorker(t, LIMIT, async ({ worker, photo, requests }) => {
    worker.recompressIncomingImage = async (_, __, { maxBytes }) => (
      { bytes: stubWebp(maxBytes), mime: 'image/webp' }
    );
    await worker.deliverNormalized(photo, { revision: 2, syntheticMessageId: 'revision-fixture' });
    console.log('configured Core budget (bytes/status):', requests.map(row => [row.bytes, row.status]));
    assert.deepEqual(requests.map(row => row.status), [200]);
    assert.ok(requests[0].envelope.incoming_image);
    assert.equal(requests[0].envelope.transport_revision, 2);
    assert.equal(requests[0].envelope.message_id, 'revision-fixture');
  }, { coreVisualBodyBytes: LIMIT });
});

test('a peer below the recovery target gets one metadata fallback, then no identical retry', async t => {
  await withWorker(t, 512, async ({ worker, photo, requests }) => {
    worker.recompressIncomingImage = async (_, __, { maxBytes }) => (
      { bytes: stubWebp(maxBytes), mime: 'image/webp' }
    );
    await assert.rejects(worker.deliverNormalized(photo), { code: 'CORE_HTTP_413' });
    assert.deepEqual(requests.map(row => row.status), [413, 413, 413]);
    assert.ok(requests[1].envelope.incoming_image);
    assert.equal(requests[2].envelope.incoming_image, undefined);
    assert.equal(requests[2].envelope.incoming_image_status, 'IMAGE_TRANSPORT_TOO_LARGE');
    assert.ok(requests.every((row, index) => index === 0 || row.bytes < requests[index - 1].bytes));
  });
});

test('keeps batch order, preserves a small preview, and retains a bound sticker only intact', async () => {
  const pixels = noisyPng();
  const largeImage = { attachment_id: ATTACHMENT, content_mime: 'image/png', content_base64: pixels.toString('base64') };
  const small = { ...largeImage, attachment_id: '888888888888888888',
    content_base64: noisyPng(16).toString('base64') };
  const items = [{ attachment_id: largeImage.attachment_id, image: largeImage },
    { attachment_id: small.attachment_id, image: small }];
  const output = await fitVisualBody({ text: 'Olá 🟣', incoming_images: items }, LIMIT,
    async (_, __, { maxBytes }) => ({ mime: 'image/webp', bytes: stubWebp(maxBytes) }));
  assert.ok(coreJsonBytes(output) <= LIMIT);
  assert.deepEqual(output.incoming_images.map(x => x.attachment_id), items.map(x => x.attachment_id));
  assert.equal(output.incoming_images[0].image.content_mime, 'image/webp');
  assert.deepEqual(output.incoming_images[1], items[1]);
  assert.equal(items[0].image, largeImage);

  for (const key of ['current_sticker', 'quoted_sticker']) {
    const { attachment_id: sticker_id } = small;
    const reference = { sticker_id, source_message_id: '111111111111111111', format_type: 2 };
    const asset = { ...reference, sampled_frames: 4, native_content_sha256: 'a'.repeat(64), image: small };
    const envelope = { [key]: asset };
    const forbidden = () => assert.fail('a storyboard must never enter a photo transform');
    assert.equal(await fitVisualBody(envelope, LIMIT, forbidden), envelope);
    const metadata = await fitVisualBody(envelope, coreJsonBytes(envelope) - 1, forbidden);
    assert.deepEqual(metadata, { [key]: reference });
  }
});

test('an APNG photo stays intact if it fits and is never flattened to recover a 413', async () => {
  const bytes = noisyPng(530, true);
  const envelope = { incoming_image: {
    attachment_id: ATTACHMENT, content_mime: 'image/png', content_base64: bytes.toString('base64'),
  } };
  let calls = 0;
  const transform = async () => { calls++; };
  assert.equal(await fitVisualBody(envelope, coreJsonBytes(envelope), transform), envelope);
  assert.deepEqual(await fitVisualBody(envelope, LIMIT, transform),
    { incoming_image_status: 'IMAGE_TRANSPORT_TOO_LARGE' });
  assert.equal(calls, 0);
});

const haveMagick = spawnSync('magick', ['-version']).status === 0;
const haveVips = spawnSync('vipsthumbnail', ['--version']).status === 0;
const runProcess = promisify(execFile);

test('real raster recovery preserves WebP alpha and fits the loopback cap', {
  skip: !haveMagick,
}, async t => {
  await withWorker(t, LIMIT, async ({ worker, photo, requests }) => {
    worker.recompressIncomingImage = (bytes, mime, options) => transcodeOversizedImage(bytes, mime, {
      ...options,
      // Exercise the actual libvips CLI where installed. Else use the same
      // preparation/preset loop with a local real codec, via its test seam.
      ...(haveVips ? {} : { run: async (args, timeout) => {
        const [source, , geometry, , targetSpec] = args;
        const [target, params] = targetSpec.split('[');
        const quality = params.match(/Q=(\d+)/)[1];
        await runProcess('magick',
          [source, '-auto-orient', '-resize', geometry, '-strip', '-quality', quality, target],
          { timeout });
      } }),
    });
    await worker.deliverNormalized(photo);
    console.log('real codec', haveVips ? 'libvips' : 'ImageMagick',
      requests.map(row => [row.bytes, row.status]));
    assert.deepEqual(requests.map(row => row.status), [413, 200]);
    const image = requests[1].envelope.incoming_image;
    assert.equal(image.content_mime, 'image/webp');
    const directory = await mkdtemp(join(tmpdir(), 'amora-alpha-fixture-'));
    try {
      const path = join(directory, 'preview.webp');
      await writeFile(path, Buffer.from(image.content_base64, 'base64'));
      const { stdout } = await runProcess('magick', [path, '-format', '%w %h %[opaque]', 'info:']);
      const [width, height, opaque] = stdout.trim().split(/\s+/);
      assert.equal(width, height);
      assert.ok(Number(width) <= 768 && Number(width) >= 512);
      assert.equal(opaque.toLowerCase(), 'false');
    } finally {
      await rm(directory, { recursive: true });
    }
  }, {}, noisyPng(768, false, true));
});

test('a source superseded while preparing the derivative sends no recovery', async t => {
  await withWorker(t, LIMIT, async ({ worker, photo, requests }) => {
    worker.recompressIncomingImage = async (_, __, { maxBytes }) => {
      worker.runtime.state = () => ({ revision: 2 });
      return { bytes: stubWebp(maxBytes), mime: 'image/webp' };
    };
    assert.equal(await worker.deliverNormalized(photo), null);
    assert.deepEqual(requests.map(row => row.status), [413]);
  });
});

test('an outbound 413 after accepted ingress never resends inbound media', async t => {
  await withWorker(t, 4 * 1024 * 1024, async ({ worker, photo, requests }) => {
    const inbound = worker.core.inbound.bind(worker.core);
    worker.core.inbound = async message => ({ ...await inbound(message), outbound: [{}] });
    worker.ready = true;
    worker.flushOutbound = async () => { throw Object.assign(new Error('fixture'), { status: 413 }); };
    await assert.rejects(worker.deliverNormalized(photo), { status: 413 });
    assert.deepEqual(requests.map(row => row.status), [200]);
  });
});
