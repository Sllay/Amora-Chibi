import assert from 'node:assert/strict';
import test from 'node:test';
import { collectDiscordIncomingImage, IncomingImageError, MAX_INBOUND_IMAGE_BYTES, MAX_NATIVE_IMAGE_BYTES } from '../workers/discord/incoming-image.mjs';
import { ImageTransformError, transcodeOversizedImage } from '../workers/discord/incoming-image-transform.mjs';
import { existsSync } from 'node:fs';
import { writeFile } from 'node:fs/promises';
import { dirname } from 'node:path';
import { DiscordWorker } from '../workers/discord/worker.mjs';

const CHANNEL = '123456789012345678';
const ATTACHMENT = '987654321098765432';
const AUTHOR = '222222222222222222';
const PNG = Buffer.from([0x89, 0x50, 0x4e, 0x47, 13, 10, 26, 10, 1, 2, 3, 4, 5, 6]);

const message = (url = `https://cdn.discordapp.com/attachments/${CHANNEL}/${ATTACHMENT}/foto.png?ex=abc&is=abc&hm=abc`) => ({
  id: '111111111111111111', channel_id: CHANNEL,
  author: { id: AUTHOR, bot: false, username: 'user' },
  content: 'o que tem aqui?', guild_id: null, mentions: [],
  timestamp: '2026-11-16T10:00:00Z',
  attachments: [{ id: ATTACHMENT, url, content_type: 'image/png', filename: 'foto.png', size: PNG.length }],
});
const response = (bytes = PNG) => new Response(bytes, {
  status: 200, headers: { 'content-type': 'image/png', 'content-length': String(bytes.length) },
});

test('extract native Discord image bytes with strict CDN host, path and MIME', async () => {
  const item = await collectDiscordIncomingImage(message(), {
    fetchImpl: async (url, options) => {
      assert.match(url, /^https:\/\/cdn\.discordapp\.com\/attachments\//);
      assert.equal(options.redirect, 'error');
      return response();
    },
  });
  assert.equal(item.attachment_id, ATTACHMENT);
  assert.equal(item.content_mime, 'image/png');
  assert.deepEqual(Buffer.from(item.content_base64, 'base64'), PNG);
});

test('reject external, redirect-like, mismatched attachment and non-https URLs before fetch', async () => {
  const bad = [
    `https://evil.test/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`,
    `http://cdn.discordapp.com/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`,
    `https://cdn.discordapp.com.evil.test/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`,
    `https://cdn.discordapp.com/attachments/${CHANNEL}/111111111111111111/foto.png`,
    `https://cdn.discordapp.com@evil.test/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`,
  ];
  for (const url of bad) {
    await assert.rejects(() => collectDiscordIncomingImage(message(url), {
      fetchImpl: () => { throw new Error('should never fetch'); },
    }), IncomingImageError);
  }
});

test('enforce streaming byte cap, reject content substitution, and never inspect group images', async () => {
  await assert.rejects(() => collectDiscordIncomingImage(message(), {
    fetchImpl: async () => response(Buffer.alloc(MAX_NATIVE_IMAGE_BYTES + 1, 0)),
  }), (error) => error.code === 'IMAGE_TOO_LARGE');
  await assert.rejects(() => collectDiscordIncomingImage(message(), {
    fetchImpl: async () => response(Buffer.from('not an image')),
  }), (error) => error.code === 'IMAGE_SIGNATURE_INVALID');
  const group = { ...message(), guild_id: '666666666666666666' };
  assert.equal(await collectDiscordIncomingImage(group, {
    fetchImpl: () => { throw new Error('group must not fetch'); },
  }), null);
});

test('Discord inbound sends ephemeral image only when remote consent is enabled for a DM', async () => {
  const oldFetch = globalThis.fetch;
  const received = [];
  globalThis.fetch = async () => response();
  try {
    const worker = new DiscordWorker({
      token: 'test-token', core: {
        inbound: async (payload) => {
          received.push(payload);
          return { decision: { action: 'context_only', reason_codes: [] }, outbound: [] };
        },
      }, remoteProcessingAllowed: true,
    });
    worker.botUserId = '555555555555555555';
    worker.referencedAuthorId = async () => null;
    worker.beginTypingProgress = () => () => {};
    await worker.deliverNormalized(message());
    assert.equal(received.length, 1);
    assert.equal(received[0].incoming_image.attachment_id, ATTACHMENT);
    assert.equal(received[0].incoming_image.content_mime, 'image/png');

    const noConsent = new DiscordWorker({
      token: 'test-token', core: { inbound: async (p) => {
        received.push(p);
        return { decision: { action: 'context_only', reason_codes: [] }, outbound: [] };
      } }, remoteProcessingAllowed: false,
    });
    noConsent.botUserId = worker.botUserId;
    noConsent.referencedAuthorId = async () => null;
    noConsent.beginTypingProgress = () => () => {};
    await noConsent.deliverNormalized(message());
    assert.equal(received.length, 2);
    assert.equal(received[1].incoming_image, undefined);
  } finally {
    globalThis.fetch = oldFetch;
  }
});

const WEBP = Buffer.from([82, 73, 70, 70, 4, 0, 0, 0, 87, 69, 66, 80, 86, 80, 56, 32]);
const oversizedPng = () => {
  const bytes = Buffer.alloc(MAX_INBOUND_IMAGE_BYTES + 100, 7);
  PNG.copy(bytes, 0);
  return bytes;
};

test('large native PNG gets bounded, aspect-preserving WebP for Core rather than rejected', async () => {
  const native = oversizedPng();
  const uploaded = message();
  uploaded.attachments[0].size = native.length;
  let conversions = 0;
  const image = await collectDiscordIncomingImage(uploaded, {
    fetchImpl: async () => response(native),
    convertImpl: async (bytes, mime) => {
      assert.equal(bytes.length, native.length);
      assert.equal(mime, 'image/png');
      conversions++;
      return { bytes: WEBP, mime: 'image/webp' };
    },
  });
  assert.equal(conversions, 1);
  assert.equal(image.content_mime, 'image/webp');
  assert.deepEqual(Buffer.from(image.content_base64, 'base64'), WEBP);
  assert.equal(image.attachment_id, ATTACHMENT);
});

test('native original takes priority over auto-converted Discord proxy', async () => {
  const uploaded = message();
  uploaded.attachments[0].proxy_url = uploaded.attachments[0].url.replace(
    'cdn.discordapp.com', 'media.discordapp.net'
  );
  const opened = [];
  const image = await collectDiscordIncomingImage(uploaded, {
    fetchImpl: async (url) => { opened.push(url); return response(PNG); },
  });
  assert.deepEqual(opened.length, 1);
  assert.match(opened[0], /^https:\/\/cdn\.discordapp\.com\//);
  assert.equal(image.content_mime, 'image/png');
});

test('safe Discord proxy fallback may transcode PNG attachment to WebP', async () => {
  const uploaded = message();
  uploaded.attachments[0].proxy_url = uploaded.attachments[0].url.replace(
    'cdn.discordapp.com', 'media.discordapp.net'
  );
  let fetches = 0;
  const image = await collectDiscordIncomingImage(uploaded, {
    fetchImpl: async () => (++fetches === 1
      ? new Response('not found', { status: 404 }) : response(WEBP)),
  });
  assert.equal(fetches, 2);
  assert.equal(image.content_mime, 'image/webp');
});

test('reject native CDN payload with substituted MIME despite valid signature', async () => {
  await assert.rejects(() => collectDiscordIncomingImage(message(), {
    fetchImpl: async () => response(WEBP),
  }), (error) => error.code === 'IMAGE_MIME_MISMATCH');
});

test('mismatched original is discarded and only a separately bound Discord media proxy may recover', async () => {
  const uploaded = message();
  const proxy = `https://media.discordapp.net/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`;
  uploaded.attachments[0].proxy_url = proxy;
  const opened = [];
  const stages = [];
  const image = await collectDiscordIncomingImage(uploaded, {
    onStage: (stage) => stages.push(stage),
    fetchImpl: async (url, options) => {
      opened.push(url);
      assert.equal(options.redirect, 'error');
      return response(url === proxy ? PNG : WEBP);
    },
  });
  assert.deepEqual(opened, [uploaded.attachments[0].url, proxy]);
  assert.ok(stages.includes('original_mime_mismatch'));
  assert.equal(image.content_mime, 'image/png');
  assert.deepEqual(Buffer.from(image.content_base64, 'base64'), PNG);
  assert.equal(image.source_url, undefined);

  for (const forbidden of [
    proxy.replace(ATTACHMENT, '123456789012345679'),
    proxy.replace(CHANNEL, '123456789012345679'),
    proxy.replace('media.discordapp.net', 'evil.example'),
    uploaded.attachments[0].url,
  ]) {
    uploaded.attachments[0].proxy_url = forbidden;
    const seen = [];
    await assert.rejects(() => collectDiscordIncomingImage(uploaded, {
      fetchImpl: async (url) => { seen.push(url); return response(WEBP); },
    }), (error) => error.code === 'IMAGE_MIME_MISMATCH');
    assert.deepEqual(seen, [uploaded.attachments[0].url]);
  }

  uploaded.attachments[0].proxy_url = proxy;
  await assert.rejects(() => collectDiscordIncomingImage(uploaded, {
    fetchImpl: async (url) => response(url === proxy ? Buffer.from('not a raster') : WEBP),
  }), (error) => error.code === 'IMAGE_SIGNATURE_INVALID');
});

test('large raster with a Core-ineligible original URL carries only its validated preview', async () => {
  const native = oversizedPng();
  const origin = `https://cdn.discordapp.com/attachments/${CHANNEL}/${ATTACHMENT}/foto.png`;
  for (const [query, eligible] of [
    ['ex=abc&is=def&hm=ghi', true],
    ['ex=abc&is=def&hm=ghi&format=webp', false],
    ['ex=abc&ex=def', false],
    ['ex=', false],
    ['ex=abc&&is=def', false],
  ]) {
    const href = origin + '?' + query;
    const uploaded = message(href);
    uploaded.attachments[0].size = native.length;
    const stages = [];
    const image = await collectDiscordIncomingImage(uploaded, {
      onStage: (stage) => stages.push(stage),
      fetchImpl: async (url) => { assert.equal(url, href); return response(native); },
      convertImpl: async () => ({ bytes: WEBP, mime: 'image/webp' }),
    });
    assert.equal(image.source_url, eligible ? href : undefined);
    assert.equal(stages.includes('original_url_preview_only'), !eligible);
    assert.equal(image.content_mime, 'image/webp');
    assert.deepEqual(Buffer.from(image.content_base64, 'base64'), WEBP);
  }
});

test('oversize image failure has safe reason and does not masquerade as image', async () => {
  await assert.rejects(() => collectDiscordIncomingImage(message(), {
    fetchImpl: async () => response(oversizedPng()),
    convertImpl: async () => { throw new ImageTransformError('IMAGE_TRANSFORM_FAILED'); },
  }), (error) => error.code === 'IMAGE_TRANSFORM_FAILED');
  const uploaded = message();
  uploaded.attachments[0].size = MAX_NATIVE_IMAGE_BYTES + 1;
  await assert.rejects(() => collectDiscordIncomingImage(uploaded, {
    fetchImpl: () => { throw new Error('native overlimit must not fetch'); },
  }), (error) => error.code === 'IMAGE_NATIVE_TOO_LARGE');
});

test('private transform artifacts are deleted even when a preset fails', async () => {
  const sources = [];
  const result = await transcodeOversizedImage(oversizedPng(), 'image/png', {
    run: async (args, ms) => {
      assert.ok(ms > 0 && ms <= 6000);
      sources.push(args[0]);
      assert.equal(args[3], '--path');
      const target = args[4].split('[')[0];
      await writeFile(target, WEBP);
    },
  });
  assert.equal(result.mime, 'image/webp');
  assert.deepEqual(result.bytes, WEBP);
  assert.equal(sources.length, 1);
  assert.equal(existsSync(dirname(sources[0])), false);
});

test('image-only overlimit still passes an explicit error code to authenticated Core', async () => {
  const oldFetch = globalThis.fetch;
  const received = [];
  globalThis.fetch = () => { throw new Error('must not fetch oversize'); };
  try {
    const uploaded = message();
    uploaded.content = '';
    uploaded.attachments[0].size = MAX_NATIVE_IMAGE_BYTES + 1;
    const worker = new DiscordWorker({
      token: 'test-token', remoteProcessingAllowed: true,
      core: { inbound: async (input) => {
        received.push(input);
        return { decision: { action: 'context_only' }, outbound: [] };
      } },
    });
    worker.botUserId = '555555555555555555';
    worker.referencedAuthorId = async () => null;
    worker.beginTypingProgress = () => () => {};
    await worker.deliverNormalized(uploaded);
    assert.equal(received.length, 1);
    assert.equal(received[0].incoming_image, undefined);
    assert.equal(received[0].incoming_image_status, 'IMAGE_NATIVE_TOO_LARGE');
  } finally {
    globalThis.fetch = oldFetch;
  }
});


test('multi-image worker preserves order, failures, total cap and single-image compatibility', async () => {
  const input = message();
  const ids = [ATTACHMENT, '987654321098765433', '987654321098765434', '987654321098765435'];
  input.attachments = ids.map(id => ({id, filename:'foto.png',content_type:'image/png',
    size:PNG.length,url:`https://cdn.discordapp.com/attachments/${CHANNEL}/${id}/foto.png`}));
  const oldFetch = globalThis.fetch;
  const requested = [];
  globalThis.fetch = async url => {
    requested.push(url);
    if (url.includes(ids[1])) return new Response('',{status:503});
    return response();
  };
  const received = [];
  try {
    const worker = new DiscordWorker({token:'test-token',remoteProcessingAllowed:true,
      core:{inbound:async p => {
        received.push(structuredClone(p));
        if (received.length === 1) throw Object.assign(new Error('too large'),{status:413});
        return {decision:{action:'context_only'},outbound:[]};
      }}});
    worker.botUserId = '555555555555555555';
    worker.referencedAuthorId = async () => null;
    worker.beginTypingProgress = () => () => {};
    await worker.deliverNormalized(input);
    assert.equal(requested.length,3);
    assert.equal(received.length,2);
    const first = received[0];
    assert.equal(first.incoming_image,undefined);
    assert.deepEqual(first.incoming_images.map(x=>x.attachment_id),ids.slice(0,3));
    assert.equal(first.incoming_images[1].ingest_status,'IMAGE_CDN_UNAVAILABLE');
    assert.ok(first.incoming_images[0].image && first.incoming_images[2].image);
    assert.equal(first.attachments.length,4);
    assert.ok(first.incoming_images.reduce((n,x)=>n+(x.image?.content_base64.length||0),0)<=3733336);
    assert.ok(received[1].incoming_images.every(x=>!x.image));
    assert.equal(received[1].incoming_images[0].ingest_status,'IMAGE_TRANSPORT_TOO_LARGE');
    assert.equal(received[1].incoming_images[1].ingest_status,'IMAGE_CDN_UNAVAILABLE');
    assert.equal(received[1].text,first.text);
  } finally { globalThis.fetch = oldFetch; }
});
