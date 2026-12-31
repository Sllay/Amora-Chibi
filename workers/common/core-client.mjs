const DEFAULT_TIMEOUT_MS = 20_000;
// Ordinary text stays on the certified 120s window.
// Image turns include a separate 27s vision stage before up to 105s of
// cognition. The transport must not abandon these legitimate attempts.
const INBOUND_TIMEOUT_MS = 120_000;
const IMAGE_INBOUND_TIMEOUT_MS = 160_000;
const VISUAL_CONTENT_TIMEOUT_MS = 45_000;
const MIN_PRESENCE_CONTROL_TIMEOUT_MS = 5_000;
const DEFAULT_OUTBOUND_LEASE_SECONDS = 120;
const DEFAULT_VISUAL_LEASE_SECONDS = 120;

const coreJson = body => JSON.stringify(body);
export const coreJsonBytes = body => Buffer.byteLength(coreJson(body), 'utf8');

function cleanBaseUrl(value) {
  const url = new URL(value);
  if (url.protocol !== 'https:' && url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') {
    throw new Error('AMORA_CORE_URL must use https outside localhost');
  }
  url.pathname = url.pathname.replace(/\/$/, '');
  url.search = '';
  url.hash = '';
  return url.toString().replace(/\/$/, '');
}

export class MessagingCoreError extends Error {
  constructor(message, {
    code = 'CORE_REQUEST_FAILED',
    status = null,
    payload = null,
    method = null,
    path = null,
  } = {}) {
    super(message);
    this.name = 'MessagingCoreError';
    this.code = code;
    this.status = status;
    this.payload = payload;
    this.method = method;
    this.path = path;
  }
}

export class MessagingCoreClient {
  constructor({ baseUrl, token, platform, accountScope = 'primary', timeoutMs = DEFAULT_TIMEOUT_MS }) {
    if (!token || token.length < 32) throw new Error('AMORA_MESSAGING_SERVICE_TOKEN must be at least 32 chars');
    this.baseUrl = cleanBaseUrl(baseUrl);
    this.token = token;
    this.platform = platform;
    this.accountScope = accountScope;
    this.timeoutMs = timeoutMs;
  }

  async request(path, { method = 'GET', body, timeoutMs = this.timeoutMs } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const response = await fetch(`${this.baseUrl}${path}`, {
        method,
        redirect: 'error',
        headers: {
          Authorization: `Bearer ${this.token}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        body: body === undefined ? undefined : coreJson(body),
        signal: controller.signal,
      });
      const text = await response.text();
      let payload = null;
      if (text) {
        try { payload = JSON.parse(text); } catch { payload = null; }
      }
      if (!response.ok) {
        throw new MessagingCoreError(`Core HTTP ${response.status}`, {
          code: `CORE_HTTP_${response.status}`,
          status: response.status,
          payload,
          method,
          path,
        });
      }
      return payload;
    } catch (error) {
      if (error instanceof MessagingCoreError) throw error;
      throw new MessagingCoreError('Core transport failed', {
        code: error?.name === 'AbortError' ? 'CORE_TIMEOUT' : 'CORE_NETWORK_ERROR',
        method,
        path,
      });
    } finally {
      clearTimeout(timer);
    }
  }

  inbound(message) {
    // Core owns a 105s cognition cap. The 120s inbound timeout leaves margin
    // for routing, appraisal and persistence, while the Core HTTP guard is 130s.
    // This is a synchronous compatibility step, not durable background generation.
    return this.request('/v1/messaging/worker/inbound', {
      method: 'POST',
      body: message,
      timeoutMs: message?.incoming_voice_note || message?.incoming_image || message?.incoming_image_status || message?.incoming_images?.length
        ? IMAGE_INBOUND_TIMEOUT_MS : INBOUND_TIMEOUT_MS,
    });
  }

  progress(turnId) {
    return this.request(`/v1/messaging/worker/progress/${encodeURIComponent(turnId)}`, { timeoutMs: 6500 });
  }

  invalidateSources({ conversationId, items, reason }) {
    if (!Array.isArray(items) || items.length < 1 || items.length > 100) {
      throw new RangeError('invalidation batch must contain 1..100 messages');
    }
    return this.request('/v1/messaging/worker/invalidate-batch', {
      method: 'POST',
      body: {
        platform: this.platform,
        account_scope: this.accountScope,
        conversation_id: String(conversationId),
        reason: String(reason).slice(0, 120),
        items: items.map(item => ({
          native_message_id: String(item.nativeMessageId),
          transport_revision: item.transportRevision ?? null,
        })),
      },
    });
  }

  invalidateSource({ conversationId, nativeMessageId, reason, transportRevision = null }) {
    return this.request('/v1/messaging/worker/invalidate', {
      method: 'POST',
      body: {
        platform: this.platform,
        account_scope: this.accountScope,
        conversation_id: String(conversationId),
        native_message_id: String(nativeMessageId),
        reason: String(reason).slice(0, 120),
        transport_revision: transportRevision,
      },
    });
  }

  presenceControl({ action, senderIdentifiers, verifyDiscordOwner = false, timeoutMs = MIN_PRESENCE_CONTROL_TIMEOUT_MS }) {
    const effectiveTimeoutMs = Math.max(
      MIN_PRESENCE_CONTROL_TIMEOUT_MS,
      Number(timeoutMs) || MIN_PRESENCE_CONTROL_TIMEOUT_MS,
    );
    return this.request('/v1/messaging/worker/presence-control', {
      method: 'POST',
      timeoutMs: effectiveTimeoutMs,
      body: {
        platform: this.platform,
        account_scope: this.accountScope,
        action,
        sender_identifiers: senderIdentifiers,
        ...(verifyDiscordOwner ? { verify_discord_owner: true } : {}),
      },
    });
  }

  realtimeObserve(receipt) {
    return this.request('/v1/messaging/worker/realtime/observe',{
      method:'POST',body:{...receipt,account:this.accountScope},
    });
  }

  realtimeNext() {
    return this.request('/v1/messaging/worker/realtime/next?'+new URLSearchParams({account:this.accountScope}));
  }

  realtimeFinal(id) {
    return this.request('/v1/messaging/worker/realtime/final/'+encodeURIComponent(id)+'?'+
      new URLSearchParams({account:this.accountScope}));
  }

  realtimeOperation(operation) {
    return this.request('/v1/messaging/worker/realtime/operation',{
      method:'POST',body:{...operation,account:this.accountScope},
    });
  }

  discordVoiceAttachment(messageId, lease) {
    return this.fetchDiscordWav(`/v1/messaging/worker/outbound/${encodeURIComponent(messageId)}/discord-voice`,
      { account_scope: this.accountScope, lease }, 4 * 1024 * 1024);
  }

  discordCallProbe({ actorId, guildId, channelId }) {
    if (this.platform !== 'discord') throw new Error('DISCORD_CALL_PLATFORM_REQUIRED');
    return this.fetchDiscordWav('/v1/messaging/worker/discord-call-probe',
      { account_scope: this.accountScope, actor_id: actorId, guild_id: guildId, channel_id: channelId },
      768 * 1024);
  }

  discordCallTurn({ actorId, guildId, channelId, callSession, audio, signal, onTraceId }) {
    if (this.platform !== 'discord' || this.accountScope !== 'primary') throw new Error('DISCORD_CALL_PLATFORM_REQUIRED');
    const token = this.token;
    const url = `${this.baseUrl}/v1/messaging/worker/discord-call-turn`;
    const body = () => JSON.stringify({
      account_scope: 'primary', actor_id: actorId, guild_id: guildId, channel_id: channelId, session_id: callSession,
      opus_base64: audio.toString('base64'),
    });
    return (async function* () {
      const deadline = AbortSignal.any([signal, AbortSignal.timeout(30_000)]);
      let response;
      try {
        response = await fetch(url, {
          method: 'POST', redirect: 'error', signal: deadline,
          headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
          body: body(),
        });
      } catch {
        // Don't propagate fetch causes, endpoint URLs or provider payloads.
        throw new MessagingCoreError('Discord call transport failed', {
          code: deadline.aborted ? 'DISCORD_CALL_CORE_TIMEOUT' : 'DISCORD_CALL_CORE_NETWORK',
        });
      }
      if (response.status === 204 || response.status === 429) { await response.body?.cancel(); return; }
      // Optional metadata from Core, separate from the PCM stream and authorization.
      const traceId = response.headers.get('x-amora-call-trace-id');
      if (traceId?.length === 32 && /^[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}$/.test(traceId)) {
        onTraceId?.(traceId);
      }
      if (!response.ok) {
        // Preserve only the typed transport status; never read error body.
        try { await response.body?.cancel(); } catch {}
        throw new MessagingCoreError('Discord call turn rejected', {
          code: 'DISCORD_CALL_CORE_STATUS', status: response.status,
        });
      }
      if (response.headers.get('x-amora-pcm') !== 's16le/44100/1' || !response.body) {
        await response.body?.cancel();
        throw new Error('DISCORD_CALL_STREAM_INVALID');
      }
      let received = 0;
      for await (const chunk of response.body) {
        received += chunk.byteLength;
        if (received > 44_100 * 2 * 22) throw new Error('DISCORD_CALL_STREAM_TOO_LONG');
        yield chunk;
      }
      if (received % 2) throw new Error('DISCORD_CALL_STREAM_INVALID');
    })();
  }

  async fetchDiscordWav(path, data, limit) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 22_000);
    try {
      const response = await fetch(`${this.baseUrl}${path}`, {
        method: 'POST', redirect: 'error', signal: controller.signal,
        headers: { Authorization: `Bearer ${this.token}`, 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      if (!response.ok) {
        await response.body?.cancel();
        throw new MessagingCoreError('Discord voice unavailable', { status: response.status });
      }
      const size = Number(response.headers.get('content-length'));
      if (response.headers.get('content-type') !== 'audio/wav' ||
          !Number.isInteger(size) || size < 44 || size > limit || !response.body) {
        await response.body?.cancel();
        throw new Error('DISCORD_VOICE_BINARY_INVALID');
      }
      const output = new Uint8Array(size);
      let offset = 0;
      for await (const chunk of response.body) {
        if (offset + chunk.length > size) throw new Error('DISCORD_VOICE_BINARY_INVALID');
        output.set(chunk, offset);
        offset += chunk.length;
      }
      const buffer = Buffer.from(output.buffer);
      if (offset !== size || buffer.toString('ascii', 0, 4) !== 'RIFF' ||
          buffer.toString('ascii', 8, 12) !== 'WAVE')
        throw new Error('DISCORD_VOICE_BINARY_INVALID');
      return output;
    } finally {
      clearTimeout(timer);
    }
  }

  claimOutbound(limit = 1, leaseSeconds = DEFAULT_OUTBOUND_LEASE_SECONDS, segmentedDelivery = false, realtimeDelivery = false) {
    const query = new URLSearchParams({
      platform: this.platform,
      account_scope: this.accountScope,
      limit: String(limit),
      lease_seconds: String(leaseSeconds),
    });
    if (segmentedDelivery) query.set('segmented_delivery', 'true');
    if (realtimeDelivery) query.set('realtime_delivery','true');
    return this.request(`/v1/messaging/worker/outbound?${query}`);
  }

  ackOutbound(id, { sent, externalMessageId = null, errorCode = null, segment = null }) {
    return this.request(`/v1/messaging/worker/outbound/${encodeURIComponent(id)}/ack`, {
      method: 'POST',
      body: {
        sent,
        external_message_id: externalMessageId,
        error_code: errorCode,
        ...(segment ? { segment } : {}),
      },
    });
  }

  authorizeOutboundSend(id) {
    return this.request(`/v1/messaging/worker/outbound/${encodeURIComponent(id)}/authorize-send`, {
      method: 'POST',
    });
  }

  cancelOutbound(id, reason) {
    return this.request(`/v1/messaging/worker/outbound/${encodeURIComponent(id)}/cancel`, {
      method: 'POST',
      body: { reason: String(reason).slice(0, 120) },
    });
  }

  claimVisual(limit = 1, leaseSeconds = DEFAULT_VISUAL_LEASE_SECONDS) {
    const query = new URLSearchParams({
      platform: this.platform,
      account_scope: this.accountScope,
      limit: String(limit),
      lease_seconds: String(leaseSeconds),
    });
    return this.request(`/v1/messaging/worker/visual?${query}`);
  }

  submitVisualContent(work, { contentMime, contentBase64,
    temporalKind = null, temporalStoryboardBase64 = null }) {
    return this.request('/v1/messaging/worker/visual/content', {
      method: 'POST',
      timeoutMs: VISUAL_CONTENT_TIMEOUT_MS,
      body: {
        platform: work.platform ?? this.platform,
        account_scope: work.account_scope ?? this.accountScope,
        scope_id: work.scope_id,
        kind: work.kind,
        native_id: work.native_id,
        expected_fingerprint: work.expected_fingerprint,
        claim_token: work.claim_token,
        content_mime: contentMime,
        content_base64: contentBase64,
        ...(temporalKind && temporalStoryboardBase64 ? {
          temporal_kind: temporalKind,
          temporal_storyboard_base64: temporalStoryboardBase64,
        } : {}),
      },
    });
  }

  deferVisual(work, { errorCode, retryAfterSeconds = 60 }) {
    return this.request('/v1/messaging/worker/visual/defer', {
      method: 'POST',
      body: {
        platform: work.platform ?? this.platform,
        account_scope: work.account_scope ?? this.accountScope,
        scope_id: work.scope_id,
        kind: work.kind,
        native_id: work.native_id,
        expected_fingerprint: work.expected_fingerprint,
        claim_token: work.claim_token,
        error_code: String(errorCode || 'VISUAL_WORKER_FAILED').slice(0, 96),
        retry_after_seconds: Math.max(1, Math.min(86_400, Number(retryAfterSeconds) || 60)),
      },
    });
  }

  getPresence() {
    const query = new URLSearchParams({ account_scope: this.accountScope });
    return this.request(`/v1/messaging/worker/presence/${this.platform}?${query}`);
  }

  reportPresence(state, { generation = null, errorCode = null, checkComplete = false } = {}) {
    const query = new URLSearchParams({ account_scope: this.accountScope });
    return this.request(`/v1/messaging/worker/presence/${this.platform}/report?${query}`, {
      method: 'POST',
      body: {
        state,
        generation,
        error_code: errorCode,
        check_complete: checkComplete,
      },
    });
  }
}

export function workerConfig(platform) {
  const baseUrl = process.env.AMORA_CORE_URL || '';
  const token = process.env.AMORA_MESSAGING_SERVICE_TOKEN || '';
  const accountScope = process.env.AMORA_PLATFORM_ACCOUNT_SCOPE || 'primary';
  if (!baseUrl) throw new Error('AMORA_CORE_URL is required');
  return { baseUrl, token, platform, accountScope };
}