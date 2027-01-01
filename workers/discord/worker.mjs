import { installCleanupDrain } from './cleanup-drain-export.mjs';
import { createHash } from 'node:crypto';
import { coreJsonBytes, MessagingCoreClient, workerConfig } from '../common/core-client.mjs';
import {
  discordAmoraCommandDefinition,
  discordDeferredInteractionResponse,
  discordInteractionEdit,
  parseDiscordAmoraInteraction,
  parseOwnerCallText,
} from './commands.mjs';
import { cleanupCommands, DiscordCleanup } from './cleanup.mjs';
import { CleanupReceipts } from './cleanup-receipts.mjs';
import { configuredCoreReceipts } from './cleanup-core-receipts.mjs';
import { DiscordRestClient } from './http.mjs';
import { DiscordImageGeneration } from './image-generation.mjs';
import { pollinationsConfig } from './pollinations.mjs';
import {
  DISCORD_INTENTS,
  discordEditMessageId,
  discordReplyPayload,
  normalizeDiscordMessage,
  normalizeDiscordReaction,
  splitDiscordText,
} from './normalize.mjs';
import { DiscordSocialRuntime } from './social-runtime.mjs';
import { inspectNativeCurrentSticker, inspectNativeQuotedSticker, nativeQuotedStickerImage } from './quoted-sticker.mjs';
import { collectDiscordIncomingImage, collectDiscordIncomingImages, discordImageCandidates, IncomingImageError } from './incoming-image.mjs';
import { collectDiscordVoiceNote } from './incoming-voice.mjs';
import { transcodeOversizedImage } from './incoming-image-transform.mjs';
import {
  fitVisualBody, hasVisualPixels, VISUAL_413_BODY_BYTES, visualBodyBudget, withoutVisualPixels,
} from './inbound-visual-body.mjs';
import { WebScreenshotService, screenshotMultipart } from './web-screenshot.mjs';
import { messagingTurnId, startTypingProgress } from './typing-progress.mjs';
import { DiscordVoicePilot, discordVoicePilotConfig } from './voice-call.mjs';
import { isPrivateLiveChannel } from './live-call-roster.mjs';
import { RealtimeWorkerTransport } from './realtime-worker.mjs';

const TRUE = new Set(['1', 'true', 'yes', 'on']);
const TERMINAL_GATEWAY_CLOSE_CODES = new Set([4004, 4010, 4011, 4013, 4014]);
const NON_RESUMABLE_GATEWAY_CLOSE_CODES = new Set([4007, 4009]);
const RETRYABLE_CORE_STATUS = new Set([502, 503, 504]);
const READY_POLL_MS = 2_000;
const IDLE_POLL_MS = 2_500;
const LOOP_BACKOFF_MAX_MS = 15_000;
const INBOUND_RETRY_WINDOW_MS = 30_000;
const IMAGE_PIPELINE_VERSION = 'ch2.5';
const OUTBOUND_CLAIM_LEASE_SECONDS = 120;
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const enabled = (name, fallback = false) => {
  const value = process.env[name];
  return value === undefined ? fallback : TRUE.has(value.trim().toLowerCase());
};

function safeLog(code, detail = '') {
  const suffix = detail ? ` ${String(detail).slice(0, 220)}` : '';
  process.stderr.write(`[amora-discord] ${code}${suffix}\n`);
}

function traceUuid(value) {
  const id = String(value || '');
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id) ? id : '-';
}

function traceDelivery(stage, item, metrics) {
  const values = Object.entries(metrics).map(([key, value]) => `${key}=${Math.round(Math.max(0, value))}`).join(' ');
  safeLog('PERFORMANCE_TRACE', `stage=${stage} outbound_id=${traceUuid(item?.id)} ${values}`);
}

function screenshotTrace(item, stage, extra = {}) {
  const meta = item?.metadata || {};
  if (!meta.web_capture_requested && !meta.web_capture_source &&
      stage !== 'metadata_missing') return;
  const target = typeof meta.web_capture_source === 'string' ? meta.web_capture_source : '';
  const sha = [process.env.AMORA_BUILD_SHA, process.env.NORTHFLANK_GIT_SHA, process.env.GIT_SHA]
    .find(value => /^[a-f0-9]{7,64}$/i.test(value || '')) || 'unknown';
  const captureId = createHash('sha256').update(String(item?.id || '')).digest('hex').slice(0,24);
  const record = { stage, capture_id: captureId, outbound_id: traceUuid(item?.id),
    turn_id: traceUuid(meta.web_capture_turn_id || meta.cognitive_turn_id), sha,
    target_hash: target ? createHash('sha256').update(target).digest('hex').slice(0,24) : '-',
    ...extra };
  process.stderr.write('[amora-discord] WEB_CAPTURE_TRACE ' + JSON.stringify(record) + '\n');
}

function errorLabel(error) {
  if (error?.code) return String(error.code);
  if (error?.status) return `HTTP_${error.status}`;
  return String(error?.name || 'Error');
}

function isRetryableCoreError(error) {
  if (error?.code === 'CORE_NETWORK_ERROR') return true;
  return RETRYABLE_CORE_STATUS.has(Number(error?.status || 0));
}

function isExplicitRecall(item) {
  const metadata = item.metadata ?? {};
  return Object.hasOwn(metadata, 'project_recall_sources')
    || Object.hasOwn(metadata, 'explicit_recall_evidence') || Object.hasOwn(metadata, 'memory_disclosure')
    || Boolean(metadata.memory_recall_ids?.length)
    || (metadata.generation_stage === 'temporal_recall' && Boolean(metadata.memory_recall_count))
    || (Array.isArray(metadata.cognitive_reason_codes)
      && metadata.cognitive_reason_codes.some(reason => [
        'MEMORY_RECALL_PROJECT_NAMES_FOUND', 'MEMORY_RECALL_PERSISTENT_FOUND',
        'MEMORY_RECALL_PUBLIC_FOUND', 'MEMORY_RECALL_EPISODIC_FOUND', 'TEMPORAL_RECALL_FOUND',
        'MEMORY_DISCLOSURE_AUTHORIZED',
      ].includes(reason)));
}

function isDefinitiveDiscordSendFailure(error) {
  return error?.retryable === false;
}

function boundedRetryDelay(attempt) {
  const base = Math.min(5_000, 350 * (2 ** Math.min(5, Math.max(0, attempt - 1))));
  return base + Math.floor(Math.random() * 250);
}

function discordNonce(outboundId, chunkIndex) {
  const stable = String(outboundId || '').replace(/-/g, '').slice(0, 22).padEnd(22, '0');
  return `${stable}${Math.max(0, Number(chunkIndex) || 0).toString(36).padStart(2, '0')}`.slice(0, 25);
}

export class DiscordWorker {
  constructor({
    token,
    core,
    accountScope = 'primary',
    remoteProcessingAllowed = false,
    applicationId = null,
    testGuildId = null,
    rest = null,
    runtime = null,
    imageGenerationConfig = pollinationsConfig(),
    imageOwnerId = process.env.AMORA_DISCORD_POLLINATIONS_OWNER_ID,
    imageFetcher = fetch,
    imageTimeoutMs,
    cleanupOwnerId = process.env.AMORA_DISCORD_CLEANUP_OWNER_ID,
    cleanupReceiptsPath = process.env.AMORA_DISCORD_CLEANUP_RECEIPTS_PATH,
    coreVisualBodyBytes = visualBodyBudget(process.env.AMORA_DISCORD_CORE_VISUAL_BODY_BYTES),
  }) {
    if (!token) throw new Error('DISCORD_BOT_TOKEN is required');
    this.token = token;
    this.core = core;
    this.coreVisualBodyBytes = coreVisualBodyBytes;
    this.accountScope = accountScope;
    this.remoteProcessingAllowed = remoteProcessingAllowed;
    this.applicationId = applicationId ? String(applicationId) : null;
    this.testGuildId = testGuildId ? String(testGuildId) : null;
    this.registeredCommandGuild = null;
    this.voicePilot = new DiscordVoicePilot({
      config: discordVoicePilotConfig(process.env, this.testGuildId),
      follow: this.accountScope === 'primary' && process.env.AMORA_DISCORD_VOICE_PILOT_FOLLOW_OWNER === '1',
      live: this.accountScope === 'primary' && this.remoteProcessingAllowed && process.env.AMORA_DISCORD_VOICE_PILOT_LIVE_ENABLED === '1',
      requestTurn: async (payload) => this.core.discordCallTurn(payload),
      playback: process.env.AMORA_DISCORD_VOICE_PILOT_PLAYBACK_ENABLED === '1',
      renderProbe: async (payload) => this.core.discordCallProbe(payload),
      authorize: async (actorId) => {
        const result = await this.core.presenceControl({
          action: 'status',
          verifyDiscordOwner: true,
          senderIdentifiers: [{ identifier_type: 'discord_user_id', external_actor_id: actorId, confidence: 1 }],
          timeoutMs: 5000,
        });
        return result?.verified_discord_owner === true;
      },
      checkChannel: async ({ guildId, channelId, ownerId }, { live, botId } = {}) => {
        const channel = await this.rest.request(`/channels/${encodeURIComponent(channelId)}`,
          { maxAttempts: 1, timeoutMs: 2500 });
        if (channel?.id !== channelId || channel?.guild_id !== guildId || channel?.type !== 2) return false;
        if (!live) return true;
        const scope = { guildId, channelId, ownerId, botId };
        if (isPrivateLiveChannel(channel, scope)) return true;
        // Fetch actual guild role metadata, not the role name or membership lists.
        const guildRoles = await this.rest.request(`/guilds/${encodeURIComponent(guildId)}/roles`,
          { maxAttempts: 1, timeoutMs: 2500 });
        return isPrivateLiveChannel(channel, scope, guildRoles);
      },
      report: safeLog,
    });
    this.rest = rest || new DiscordRestClient({ token });
    this.imageGeneration = new DiscordImageGeneration({
      rest: this.rest, config: imageGenerationConfig, ownerId: imageOwnerId, fetchImpl: imageFetcher,
      timeoutMs: imageTimeoutMs, report: safeLog,
    });
    this.cleanup = new DiscordCleanup({
      rest: this.rest, ownerId: cleanupOwnerId, report: safeLog,
      journal: configuredCoreReceipts(process.env, this.accountScope)
        ?? (cleanupReceiptsPath ? new CleanupReceipts(cleanupReceiptsPath, this.accountScope) : null),
      live: (applicationId, botId) => this.ready && !this.stopped
        && this.applicationId === applicationId && this.botUserId === botId,
    });
    this.cleanupRegisteredApplication = null;
    this.runtime = runtime || new DiscordSocialRuntime();
    this.webScreenshots = new WebScreenshotService({
      enabled: enabled('AMORA_WEB_SCREENSHOTS_ENABLED', true),
      apiKey: process.env.AMORA_WEB_SCREENSHOT_MICROLINK_API_KEY || '',
      dailyLimit: Number(process.env.AMORA_WEB_SCREENSHOT_DAILY_LIMIT || 4),
      backend: process.env.AMORA_WEB_SCREENSHOT_BACKEND || 'microlink',
      browserUrl: process.env.AMORA_WEB_SCREENSHOT_BROWSER_URL || '',
      browserToken: process.env.AMORA_WEB_SCREENSHOT_BROWSER_TOKEN || '',
      privateHttp: enabled('AMORA_WEB_SCREENSHOT_BROWSER_PRIVATE_HTTP', false),
    });
    safeLog('WEB_SCREENSHOT_PIPELINE_READY', 'version=20261127-r4 backend=' + this.webScreenshots.backend
      + ' enabled=' + this.webScreenshots.enabled
      + ' provider=' + (this.webScreenshots.apiKey ? 'keyed' : 'keyless'));
    this.typingProgress = new Map();
    this.realtimeTransport = null;
    // Per-DM admission order for the synchronous Core path. No persistent
    // queue activation, no shared global lock, and no coalescing of turns.
    this.dmInboundTails = new Map();
    this.socket = null;
    this.ready = false;
    this.stopped = false;
    this.sequence = null;
    this.sessionId = null;
    this.resumeGatewayUrl = null;
    this.botUserId = null;
    this.heartbeatTimer = null;
    this.heartbeatStartTimer = null;
    this.heartbeatAcked = true;
    this.connectionGeneration = 0;
    this.reconnectRequested = false;
    this.processingOutbound = false;
    this.terminalGatewayError = null;
    this.recompressIncomingImage = transcodeOversizedImage;
  }

  async run() {
    safeLog('START', `remote_processing=${this.remoteProcessingAllowed} vision_pipeline=${IMAGE_PIPELINE_VERSION}`);
    let consecutiveFailures = 0;
    while (!this.stopped) {
      let delay = this.ready ? READY_POLL_MS : IDLE_POLL_MS;
      try {
        const presence = await this.core.getPresence();
        consecutiveFailures = 0;
        await this.syncPresence(presence);
      } catch (error) {
        consecutiveFailures += 1;
        safeLog('LOOP_ERROR', errorLabel(error));
        const exponential = 1_000 * (2 ** Math.min(4, consecutiveFailures - 1));
        delay = Math.min(LOOP_BACKOFF_MAX_MS, exponential) + Math.floor(Math.random() * 300);
      }
      await sleep(delay);
    }
    await this.disconnect('WORKER_STOP');
  }

  async syncPresence(presence) {
    this.connectionGeneration = presence.generation;
    const shouldConnect = presence.desired_connected || presence.check_requested;
    if (shouldConnect && !this.socket && !this.terminalGatewayError) {
      await this.connect(presence);
    }
    if (!shouldConnect && this.socket) {
      if (this.ready) await this.flushOutbound();
      await this.disconnect('CORE_DESIRED_DISCONNECTED');
      return;
    }

    if (this.ready && this.socket) {
      let current = presence;
      if (current.desired_connected && !['connected', 'checking'].includes(current.state)) {
        current = await this.reconcileReadyPresence(current);
      }
      if (current.check_requested) {
        await this.completeRequestedCheck(current);
      }
      if (this.ready) await this.flushOutbound();
    }
  }

  stop() {
    this.imageGeneration.stop();
    this.voicePilot.resetGateway();
    this.stopped = true;
  }

  async connect(presence) {
    if (this.socket || this.terminalGatewayError) return;
    if (this.cleanup.journal) {
      try { await this.cleanup.journal.open(); }
      catch { this.cleanup.report('CLEANUP_RECEIPT_STARTUP_FAILED'); }
    }
    await this.core.reportPresence('connecting', { generation: presence.generation }).catch(() => {});
    let gatewayUrl = this.resumeGatewayUrl;
    if (!gatewayUrl) {
      const gateway = await this.rest.request('/gateway/bot');
      gatewayUrl = gateway?.url;
    }
    if (!gatewayUrl) throw new Error('Discord gateway URL unavailable');
    const url = new URL(gatewayUrl);
    url.searchParams.set('v', '10');
    url.searchParams.set('encoding', 'json');

    this.reconnectRequested = false;
    const socket = new WebSocket(url);
    this.socket = socket;
    socket.addEventListener('message', (event) => {
      if (this.socket !== socket) return;
      this.handleGatewayData(event.data, socket).catch((error) => safeLog('GATEWAY_EVENT_ERROR', errorLabel(error)));
    });
    socket.addEventListener('close', (event) => {
      this.handleGatewayClose(socket, event).catch(() => {});
    });
    socket.addEventListener('error', () => safeLog('GATEWAY_SOCKET_ERROR'));
  }

  async handleGatewayClose(socket, event) {
    if (this.socket !== socket) return;
    this.voicePilot.resetGateway();
    this.clearHeartbeat();
    this.socket = null;
    this.ready = false;
    const code = Number(event?.code || 0);

    if (this.voicePilot.live || this.voicePilot.follow || NON_RESUMABLE_GATEWAY_CLOSE_CODES.has(code)) this.clearResumeState();
    if (TERMINAL_GATEWAY_CLOSE_CODES.has(code)) {
      this.clearResumeState();
      this.terminalGatewayError = `GATEWAY_CLOSE_${code}`;
      safeLog('GATEWAY_TERMINAL', code);
      await this.core.reportPresence('error', {
        generation: this.connectionGeneration,
        errorCode: this.terminalGatewayError,
      }).catch(() => {});
      return;
    }

    await this.core.reportPresence('disconnected', { generation: this.connectionGeneration }).catch(() => {});
  }

  clearResumeState() {
    this.sessionId = null;
    this.resumeGatewayUrl = null;
    this.sequence = null;
  }

  async disconnect(reason) {
    this.voicePilot.resetGateway();
    if (!this.socket) return;
    safeLog('DISCONNECT', reason);
    if (this.voicePilot.live || this.voicePilot.follow) this.clearResumeState();
    const socket = this.socket;
    this.ready = false;
    this.clearHeartbeat();
    try { socket.close(1000, 'amora presence'); } catch {}
    if (this.socket === socket) this.socket = null;
    const snapshot = await this.core.reportPresence('disconnected', {
      generation: this.connectionGeneration,
    }).catch(() => null);
    if (snapshot?.generation !== undefined) this.connectionGeneration = snapshot.generation;
  }

  async handleGatewayData(raw, sourceSocket = this.socket) {
    let text = raw;
    if (raw instanceof ArrayBuffer) text = new TextDecoder().decode(raw);
    if (typeof Blob !== 'undefined' && raw instanceof Blob) text = await raw.text();
    if (typeof text !== 'string' || this.socket !== sourceSocket) return;
    const payload = JSON.parse(text);
    if (payload.s !== null && payload.s !== undefined) this.sequence = payload.s;

    if (payload.op === 10) {
      this.startHeartbeat(Number(payload.d?.heartbeat_interval || 45_000));
      this.identifyOrResume();
      return;
    }
    if (payload.op === 11) {
      this.heartbeatAcked = true;
      return;
    }
    if (payload.op === 1) {
      this.sendHeartbeat();
      return;
    }
    if (payload.op === 7) {
      await this.forceReconnect('GATEWAY_RECONNECT');
      return;
    }
    if (payload.op === 9) {
      this.voicePilot.resetGateway();
      if (!payload.d) this.clearResumeState();
      await sleep(1000 + Math.floor(Math.random() * 1500));
      await this.forceReconnect('INVALID_SESSION');
      return;
    }
    if (payload.op !== 0) return;

    if (payload.t === 'READY') {
      this.sessionId = payload.d?.session_id || null;
      this.resumeGatewayUrl = payload.d?.resume_gateway_url || this.resumeGatewayUrl;
      this.botUserId = payload.d?.user?.id ? String(payload.d.user.id) : this.botUserId;
      this.applicationId = this.applicationId || (payload.d?.application?.id ? String(payload.d.application.id) : null);
      this.ready = true;
      this.voicePilot.reconcileGateway((body) => this.sendVoiceGateway(body));
      this.terminalGatewayError = null;
      await this.imageGeneration.register(this.applicationId).catch(() => safeLog('POLLINATIONS_REGISTER_FAILED'));
      await this.ensureCleanupCommands().catch((error) => safeLog('CLEANUP_REGISTER_FAILED', errorLabel(error)));
      await this.ensureStagingCommand().catch((error) => safeLog('COMMAND_REGISTER_ERROR', errorLabel(error)));
      await this.reconcileReadyPresence()
        .then((presence) => presence?.check_requested ? this.completeRequestedCheck(presence) : null)
        .catch((error) => safeLog('PRESENCE_RECONCILE_FAILED', errorLabel(error)));
      safeLog('READY');
      return;
    }
    if (payload.t === 'RESUMED') {
      this.ready = true;
      this.voicePilot.reconcileGateway((body) => this.sendVoiceGateway(body));
      this.terminalGatewayError = null;
      await this.reconcileReadyPresence()
        .then((presence) => presence?.check_requested ? this.completeRequestedCheck(presence) : null)
        .catch((error) => safeLog('PRESENCE_RECONCILE_FAILED', errorLabel(error)));
      safeLog('RESUMED');
      return;
    }
    if (!this.ready) return;

    switch (payload.t) {
      case 'GUILD_CREATE':
      case 'GUILD_DELETE':
      case 'CHANNEL_UPDATE':
      case 'CHANNEL_DELETE':
      case 'VOICE_STATE_UPDATE':
      case 'VOICE_SERVER_UPDATE':
        this.voicePilot.receiveDispatch(payload.t, payload.d);
        break;
      case 'MESSAGE_CREATE':
        await this.handleMessageCreate(payload.d);
        break;
      case 'MESSAGE_UPDATE':
        await this.handleMessageUpdate(payload.d);
        break;
      case 'MESSAGE_DELETE':
        await this.handleMessageDelete(payload.d);
        break;
      case 'MESSAGE_DELETE_BULK':
        await this.handleMessageBulkDelete(payload.d);
        break;
      case 'MESSAGE_REACTION_ADD':
        this.handleReaction(payload.d, true);
        break;
      case 'MESSAGE_REACTION_REMOVE':
        this.handleReaction(payload.d, false);
        break;
      case 'INTERACTION_CREATE':
        await this.handleInteraction(payload.d);
        break;
      default:
        break;
    }
  }

  sendVoiceGateway(payload) {
    if (!this.socket || !this.ready || this.socket.readyState !== WebSocket.OPEN) return false;
    try { this.socket.send(JSON.stringify(payload)); return true; } catch { return false; }
  }

  identifyOrResume() {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;
    if (this.sessionId && this.sequence !== null) {
      this.socket.send(JSON.stringify({
        op: 6,
        d: { token: this.token, session_id: this.sessionId, seq: this.sequence },
      }));
      return;
    }
    this.socket.send(JSON.stringify({
      op: 2,
      d: {
        token: this.token,
        intents: DISCORD_INTENTS | this.voicePilot.intent,
        properties: {
          os: process.platform,
          browser: 'amora-discord-worker',
          device: 'amora-discord-worker',
        },
      },
    }));
  }

  startHeartbeat(intervalMs) {
    this.clearHeartbeat();
    this.heartbeatAcked = true;
    const first = Math.floor(Math.random() * Math.max(1, intervalMs));
    this.heartbeatStartTimer = setTimeout(() => {
      this.heartbeatStartTimer = null;
      if (!this.socket) return;
      this.sendHeartbeat();
      this.heartbeatTimer = setInterval(() => this.sendHeartbeat(), intervalMs);
    }, first);
  }

  clearHeartbeat() {
    if (this.heartbeatStartTimer) clearTimeout(this.heartbeatStartTimer);
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    this.heartbeatStartTimer = null;
    this.heartbeatTimer = null;
  }

  sendHeartbeat() {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN) return;
    if (!this.heartbeatAcked) {
      this.forceReconnect('HEARTBEAT_ACK_MISSED').catch(() => {});
      return;
    }
    this.heartbeatAcked = false;
    this.socket.send(JSON.stringify({ op: 1, d: this.sequence }));
  }

  async forceReconnect(reason) {
    if (this.reconnectRequested) return;
    this.reconnectRequested = true;
    safeLog('RECONNECT', reason);
    if (this.voicePilot.live || this.voicePilot.follow) this.clearResumeState();
    this.voicePilot.resetGateway();
    const socket = this.socket;
    this.socket = null;
    this.ready = false;
    this.clearHeartbeat();
    try { socket?.close(4000, 'reconnect'); } catch {}
    await this.core.reportPresence('disconnected', { generation: this.connectionGeneration }).catch(() => {});
  }

  async reconcileReadyPresence(presence = null, { refreshOnConflict = true } = {}) {
    if (!this.ready || !this.socket) return presence;
    let current = presence || await this.core.getPresence();
    this.connectionGeneration = current.generation;
    try {
      if (current.state === 'disconnecting' && current.desired_connected) {
        current = await this.core.reportPresence('disconnected', { generation: current.generation });
      }
      if (['disconnected', 'error'].includes(current.state) && (current.desired_connected || current.check_requested)) {
        current = await this.core.reportPresence('connecting', { generation: current.generation });
      }
      if (current.state === 'connecting') {
        current = await this.core.reportPresence('connected', { generation: current.generation });
      }
      if (current.state === 'checking' && !current.check_requested) {
        current = await this.core.reportPresence('connected', { generation: current.generation });
      }
      this.connectionGeneration = current.generation;
      return current;
    } catch (error) {
      if (refreshOnConflict && error?.code === 'CORE_HTTP_409') {
        safeLog('PRESENCE_GENERATION_REFRESH');
        const fresh = await this.core.getPresence();
        return this.reconcileReadyPresence(fresh, { refreshOnConflict: false });
      }
      throw error;
    }
  }

  async completeRequestedCheck(presence) {
    if (!presence?.check_requested || !this.ready || !this.socket) return presence;
    let current = presence;
    if (!['connected', 'checking'].includes(current.state)) {
      current = await this.reconcileReadyPresence(current);
    }
    if (current.state !== 'checking') {
      current = await this.core.reportPresence('checking', { generation: current.generation });
    }
    this.connectionGeneration = current.generation;
    await sleep(500);
    if (current.desired_connected) {
      current = await this.core.reportPresence('connected', {
        generation: current.generation,
        checkComplete: true,
      });
      this.connectionGeneration = current.generation;
      return current;
    }
    current = await this.core.reportPresence('disconnecting', {
      generation: current.generation,
      checkComplete: true,
    });
    this.connectionGeneration = current.generation;
    await this.disconnect('BOUNDED_CHECK_COMPLETE');
    return current;
  }

  async ensureStagingCommand() {
    if (!this.applicationId || !this.testGuildId || this.registeredCommandGuild === this.testGuildId) return;
    await this.rest.request(
      `/applications/${encodeURIComponent(this.applicationId)}/guilds/${encodeURIComponent(this.testGuildId)}/commands`,
      {
        method: 'POST',
        body: discordAmoraCommandDefinition({ voicePilot: Boolean(this.voicePilot.config), playback: this.voicePilot.playback, live: this.voicePilot.live }),
      },
    );
    this.registeredCommandGuild = this.testGuildId;
    safeLog('STAGING_COMMAND_READY');
  }

  async ensureCleanupCommands() {
    if (!this.applicationId || this.cleanupRegisteredApplication === this.applicationId) return;
    for (const definition of cleanupCommands()) {
      await this.rest.request(`/applications/${encodeURIComponent(this.applicationId)}/commands`,
        { method: 'POST', body: definition, maxAttempts: 1, timeoutMs: 2500 });
    }
    this.cleanupRegisteredApplication = this.applicationId;
  }

  async handleInteraction(interaction) {
    const live = () => this.ready && !this.stopped;
    if (await this.imageGeneration.handle(interaction, this.applicationId, live)) return;
    if (await this.cleanup.handle(interaction, this.applicationId, this.botUserId)) return;
    const command = parseDiscordAmoraInteraction(interaction, { voicePilot: Boolean(this.voicePilot.config), playback: this.voicePilot.playback, live: this.voicePilot.live });
    const socket = this.socket;
    const botId = this.botUserId;
    if (!command) return;

    try {
      await this.rest.request(
        `/interactions/${encodeURIComponent(command.interactionId)}/${encodeURIComponent(command.interactionToken)}/callback`,
        {
          method: 'POST',
          auth: false,
          maxAttempts: 1,
          timeoutMs: 1500,
          body: discordDeferredInteractionResponse({ ephemeral: true }),
        },
      );
    } catch (error) {
      safeLog('INTERACTION_DEFER_FAILED', errorLabel(error));
      return;
    }

    let responseText = 'Controle temporariamente indisponível.';
    try {
      if (['call_join', 'call_leave', 'call_join_playback', 'call_play_sample', 'call_live'].includes(command.action)) {
        const isCurrent = () => !!socket && this.socket === socket && this.ready && !this.stopped
          && this.botUserId === botId && socket.readyState === WebSocket.OPEN;
        const outcome = await this.voicePilot.command(command, {
          botId, isCurrent,
          send: (payload) => isCurrent() && this.sendVoiceGateway(payload),
        });
        responseText = {
          joined: 'Entrei na chamada piloto, sem microfone nem escuta. Saio automaticamente em até 5 minutos.',
          joined_playback: 'Entrei para o teste de voz, ainda sem escuta. Só toco a amostra fixa se você der o comando.',
          joined_live: 'Call ao vivo ativa por até 5 minutos, só com você. Sua voz vai à Groq para transcrição. Se alguém entrar, eu saio.',
          played: 'A amostra fixa terminou de tocar.',
          left: 'Piloto de chamada encerrado.',
          denied: 'Este controle é exclusivo do dono verificado.',
          busy: 'O piloto já está em uso.',
          unavailable: 'Não foi possível conectar à chamada piloto.',
        }[outcome] || responseText;
      } else {
        const result = await this.core.presenceControl({
          action: command.action,
          senderIdentifiers: [
            {
              identifier_type: 'discord_user_id',
              external_actor_id: command.actorId,
              confidence: 1.0,
            },
          ],
          timeoutMs: 5000,
        });
        responseText = result?.response_text || responseText;
      }
    } catch (error) {
      safeLog('INTERACTION_CORE_FAILED', errorLabel(error));
    }

    try {
      await this.rest.request(
        `/webhooks/${encodeURIComponent(command.applicationId)}/${encodeURIComponent(command.interactionToken)}/messages/@original`,
        {
          method: 'PATCH',
          auth: false,
          maxAttempts: 2,
          timeoutMs: 2500,
          body: discordInteractionEdit(responseText),
        },
      );
    } catch (error) {
      safeLog('INTERACTION_EDIT_FAILED', errorLabel(error));
    }
  }

  async referencedAuthorId(message) {
    let referencedAuthorId = message?.referenced_message?.author?.id || null;
    const referenceId = message?.message_reference?.message_id;
    if (!referencedAuthorId && referenceId && message?.channel_id) {
      try {
        const referenced = await this.rest.request(
          `/channels/${encodeURIComponent(message.channel_id)}/messages/${encodeURIComponent(referenceId)}`,
          { timeoutMs: 5000 },
        );
        referencedAuthorId = referenced?.author?.id || null;
      } catch {}
    }
    return referencedAuthorId;
  }

  beginTypingProgress(normalized) {
    if (normalized.channel_type !== 'dm') return () => {};
    const turnId = messagingTurnId(normalized);
    const log = (event, detail = '') => safeLog('TYPING_PROGRESS',
      `turn_id=${traceUuid(turnId)} event=${event}${detail ? ' ' + detail : ''}`);
    if (!this.ready || this.stopped || typeof this.core.progress !== 'function'
        || !enabled('AMORA_DISCORD_TYPING_PROGRESS', true)) {
      log('skipped', 'reason=not_ready_or_disabled');
      return () => {};
    }
    const channel = normalized.conversation_id;
    this.typingProgress.get(channel)?.('superseded');
    if (this.typingProgress.size >= 8) { log('skipped', 'reason=capacity'); return () => {}; }
    const isCurrent = () => {
      const validation = this.runtime.validateOutbound({
        conversation_id: channel, source_message_id: normalized.native_message_id,
        metadata: { transport_revision: normalized.transport_revision },
      });
      return this.ready && !this.stopped && validation.ok && validation.reason === 'SOURCE_CURRENT';
    };
    if (!isCurrent()) { log('skipped', 'reason=source_not_current'); return () => {}; }
    const stop = startTypingProgress({
      isCurrent,
      poll: async () => {
        const result = await this.core.progress(turnId);
        if (typeof result?.active !== 'boolean') {
          throw new Error('INVALID_PROGRESS_RESPONSE');
        }
        return result.active;
      },
      send: () => this.rest.request(`/channels/${encodeURIComponent(channel)}/typing`, {
        method: 'POST', timeoutMs: 2000, maxAttempts: 1,
      }),
      onEvent: (event, fields) => {
        const detail = Object.entries(fields).map(([key, value]) => `${key}=${value}`).join(' ');
        log(event, detail);
      },
      onStop: (reason) => {
        if (this.typingProgress.get(channel) === stop) this.typingProgress.delete(channel);
        log('stopped', `reason=${reason}`);
      },
    });
    this.typingProgress.set(channel, stop);
    log('started');
    return stop;
  }

  async deliverNormalized(message, { revision = 1, syntheticMessageId = null } = {}) {
    const normalizedStarted = performance.now();
    const current = inspectNativeCurrentSticker(message, this.botUserId, this.runtime);
    const isCurrent = current.reason !== 'NOT_REQUEST';
    const inspection = isCurrent ? current : inspectNativeQuotedSticker(message, this.botUserId, this.runtime);
    const normalized = normalizeDiscordMessage(message, {
      botUserId: this.botUserId,
      accountScope: this.accountScope,
      referencedAuthorId: (isCurrent
        ? (current.repliedToBot ? this.botUserId : null)
        : inspection.reference?.source_actor_id)
        ?? (inspection.reason === 'NOT_REQUEST' ? await this.referencedAuthorId(message) : null),
      remoteProcessingAllowed: this.remoteProcessingAllowed,
      transportRevision: revision,
      syntheticMessageId,
    });
    if (!normalized) return null;
    if (revision === 1 && normalized.channel_type === 'dm' && this.remoteProcessingAllowed
        && enabled('AMORA_DISCORD_DM_AUDIO') && (Number(message.flags) & (1 << 13)) !== 0) {
      const voice = await collectDiscordVoiceNote(message, { ownerId: process.env.AMORA_DISCORD_DM_AUDIO_OWNER_ID });
      if (!voice) return null;
      const state = this.runtime.state?.(normalized.conversation_id, normalized.native_message_id);
      if (state && (state.deleted || state.revision !== revision)) return null;
      normalized.attachments[0].media_type = String(normalized.attachments[0].media_type).split(';', 1)[0].trim().toLowerCase();
      normalized.incoming_voice_note = voice;
    }
    if (inspection.reason !== 'NOT_REQUEST') {
      const reference = inspection.reference;
      const dmSticker = normalized.channel_type === 'dm';
      const active = dmSticker
        ? this.accountScope === 'primary' && this.remoteProcessingAllowed
          && enabled('AMORA_DISCORD_IMAGE_VISION', true) && enabled('AMORA_DISCORD_DM_STICKER_VISION', true)
        : enabled('AMORA_DISCORD_QUOTED_STICKER_VISION', false)
          && (!isCurrent || enabled('AMORA_DISCORD_CURRENT_STICKER_VISION', false));
      const logType = isCurrent ? 'CURRENT_STICKER' : 'QUOTED_STICKER';
      safeLog(logType, `stage=binding reason=${active ? inspection.reason : 'FLAG_OFF'}`);
      let ownerAllowed = !dmSticker;
      if (dmSticker && reference && active) {
        try {
          const verified = await this.core.presenceControl({
            action: 'status', verifyDiscordOwner: true, senderIdentifiers: normalized.sender_identifiers, timeoutMs: 3000,
          });
          ownerAllowed = verified?.verified_discord_owner === true;
        } catch { /* Fail closed without downloading the sticker. */ }
      }
      if (reference && active && ownerAllowed) {
        const evidence = this.remoteProcessingAllowed ? await nativeQuotedStickerImage(reference)
          : { stage: 'REMOTE_DISABLED' };
        safeLog(logType, `stage=media reason=${evidence.stage} format=${reference.format_type}`);
        const { stage: _stage, ...payload } = evidence;
        // Native messages may change while CDN/media decoding is in flight.
        const liveState = this.runtime.state?.(normalized.conversation_id, normalized.native_message_id);
        const citeState = isCurrent ? null : this.runtime.state?.(normalized.conversation_id, reference.source_message_id);
        if (liveState && (liveState.deleted || liveState.revision !== revision)) return null;
        if (citeState && (citeState.deleted || citeState.revision !== 1)) return null;
        normalized[isCurrent ? 'current_sticker' : 'quoted_sticker'] = { ...reference, ...payload };
      }
    }
    // Only DMs that allow remote processing carry ephemeral image bytes.
    // Core still checks the verified owner and response permission before Groq.
    if (this.remoteProcessingAllowed && normalized.channel_type === 'dm'
        && enabled('AMORA_DISCORD_IMAGE_VISION', true)) {
      const nativeAttachments = Array.isArray(message.attachments) ? message.attachments.slice(0, 16) : [];
      const likelyImage = nativeAttachments.find((item) => {
        const mime = String(item?.content_type || '').toLowerCase().split(';')[0];
        return mime.startsWith('image/') ||
          (/\.(?:png|jpe?g|webp|heic|heif|avif)$/i).test(String(item?.filename || ''));
      });
      if (likelyImage) {
        const announced = Number(likelyImage.size);
        const mib = Number.isFinite(announced) && announced >= 0
          ? Math.ceil(announced / (1024 * 1024)) : -1;
        safeLog('IMAGE_INGEST_BEGIN', `pipeline=${IMAGE_PIPELINE_VERSION} native_mib_ceil=${mib}`);
      }
      if (discordImageCandidates(message).length > 1) {
        const batch = await collectDiscordIncomingImages(message, {
          onStage: (stage) => safeLog('IMAGE_INGEST_STAGE', stage),
        });
        for (const candidate of discordImageCandidates(message)) {
          const item = batch.find(a => a.attachment_id === String(candidate.id));
          const nativeRef = normalized.attachments?.find(a => a.attachment_id === String(candidate.id));
          if (nativeRef && (!nativeRef.media_type || nativeRef.media_type === 'application/octet-stream')) {
            nativeRef.media_type = item?.image?.content_mime || 'image/unknown';
          }
        }
        normalized.incoming_images = batch;
      } else try {
        normalized.incoming_image = await collectDiscordIncomingImage(message, {
          onStage: (stage) => safeLog('IMAGE_INGEST_STAGE', stage),
        });
        if (normalized.incoming_image) {
          // Discord may omit content_type. Once magic bytes are verified,
          // fill in the safe media label on the same immutable attachment ID.
          const nativeRef = normalized.attachments?.find(
            (item) => item.attachment_id === normalized.incoming_image.attachment_id,
          );
          if (nativeRef && (!nativeRef.media_type
              || nativeRef.media_type === 'application/octet-stream')) {
            nativeRef.media_type = normalized.incoming_image.content_mime;
          }
          const mime = normalized.incoming_image.content_mime;
          const wireBytes = Math.floor(normalized.incoming_image.content_base64.length * 3 / 4);
          safeLog('IMAGE_INGEST_READY', `mime=${mime} wire_kib_ceil=${Math.ceil(wireBytes / 1024)}`);
        } else if (likelyImage) {
          normalized.incoming_image_status = 'IMAGE_UNSUPPORTED_FORMAT';
          safeLog('IMAGE_INGEST_SKIPPED', normalized.incoming_image_status);
        }
      } catch (error) {
        normalized.incoming_image_status = error instanceof IncomingImageError
          ? error.code : 'IMAGE_FETCH_FAILED';
        safeLog('IMAGE_INGEST_SKIPPED', normalized.incoming_image_status);
      }
    }
    if (normalized.incoming_image || normalized.incoming_images?.length) {
      const short = value => createHash('sha256').update(String(value),'utf8').digest('hex').slice(0,20);
      const images=normalized.incoming_images || [];
      const supplied=normalized.incoming_image ? [{attachment_id:normalized.incoming_image.attachment_id,image:normalized.incoming_image}] : images;
      const ordered=(normalized.attachments||[]).filter(a=>supplied.some(x=>x.attachment_id===a.attachment_id) ||
        String(a.media_type||'').toLowerCase().startsWith('image/'));
      ordered.forEach((a,index)=>{
        const image=supplied.find(x=>x.attachment_id===a.attachment_id)?.image;
        const bytes=image ? Buffer.from(image.content_base64,'base64') : null;
        const digest=bytes ? createHash('sha256').update(bytes).digest('hex').slice(0,20) : '-';
        const mime=image && ['image/png','image/jpeg','image/webp'].includes(image.content_mime) ? image.content_mime : '-';
        safeLog('VISUAL_TRACE', `stage=worker_preview msg_hash=${short(normalized.native_message_id||normalized.message_id)} revision=${normalized.transport_revision} number=${index+1} attachment_hash=${short(a.attachment_id)} preview_hash=${digest} bytes=${bytes?.length||0} mime=${mime}`);
      });
    }
    const normalizationMs = performance.now() - normalizedStarted;
    const inboundStarted = performance.now();

    const stopTyping = this.beginTypingProgress(normalized);
    try {
      const started = Date.now();
      let attempt = 0;
      const visual = hasVisualPixels(normalized);
      const transcode = (...args) => this.recompressIncomingImage(...args);
      let inbound = normalized;
      let bodyBytes = visual ? coreJsonBytes(inbound) : null;
      if (visual && bodyBytes > this.coreVisualBodyBytes) {
        inbound = await fitVisualBody(inbound, this.coreVisualBodyBytes, transcode);
        if (!inbound) throw Object.assign(new Error('Visual metadata exceeds Core body budget'),
          { code: 'CORE_VISUAL_BODY_LIMIT' });
        const preparedBytes = coreJsonBytes(inbound);
        safeLog('VISUAL_BODY_PREPARED', `before_bytes=${bodyBytes} body_bytes=${preparedBytes}`);
        bodyBytes = preparedBytes;
      }
      let compacted = false;
      let result;
      while (true) {
        attempt += 1;
        try {
          if (visual && inbound !== normalized) {
            const state = this.runtime.state?.(normalized.conversation_id, normalized.native_message_id);
            const cite = inbound.quoted_sticker;
            const citedState = cite && this.runtime.state?.(normalized.conversation_id, cite.source_message_id);
            if ((state && (state.deleted || state.revision !== revision))
                || (citedState && (citedState.deleted || citedState.revision !== 1))) return null;
          }
          result = await this.core.inbound(inbound);
          break;
        } catch (error) {
          if (Number(error?.status) === 413 && visual) {
            const cap = Math.min(this.coreVisualBodyBytes, VISUAL_413_BODY_BYTES, bodyBytes - 1);
            let next = null;
            if (hasVisualPixels(inbound)) {
              if (!compacted) {
                next = await fitVisualBody(inbound, Math.min(cap, Math.floor(bodyBytes * 0.75)), transcode);
              }
              next ??= withoutVisualPixels(inbound);
            }
            const nextBytes = next ? coreJsonBytes(next) : Infinity;
            const retry = nextBytes <= cap;
            safeLog('VISUAL_CORE_INBOUND_413',
              `attempt=${attempt} body_bytes=${bodyBytes} action=${!retry ? 'stop' :
                hasVisualPixels(next) ? 'smaller_visual' : 'metadata_only'}`);
            if (retry) {
              inbound = next;
              bodyBytes = nextBytes;
              compacted = true;
              continue;
            }
          }
          const label = errorLabel(error);
          if (!isRetryableCoreError(error)) {
            safeLog('CORE_INBOUND_FAILED', label);
            throw error;
          }
          const delay = boundedRetryDelay(attempt);
          if ((Date.now() - started) + delay >= INBOUND_RETRY_WINDOW_MS) {
            safeLog('CORE_INBOUND_FAILED', `${label} retry_window_exhausted`);
            throw error;
          }
          safeLog('CORE_INBOUND_RETRY', `${label} attempt=${attempt + 1}`);
          await sleep(delay);
        }
      }
      stopTyping('inbound_complete');
      const action = result?.decision?.action || 'unknown';
      const outboundCount = Array.isArray(result?.outbound) ? result.outbound.length : 0;
      const reasons = Array.isArray(result?.decision?.reason_codes)
        ? result.decision.reason_codes.slice(0, 6).join(',')
        : 'none';
      safeLog('CORE_INBOUND_OK', `action=${action} outbound=${outboundCount} duplicate=${Boolean(result?.duplicate)} reasons=${reasons}`);
      traceDelivery('inbound', result?.outbound?.[0], { normalization_ms: normalizationMs, core_ms: performance.now() - inboundStarted, attempts: attempt });
      if (outboundCount > 0 && this.ready) await this.flushOutbound();
      return result;
    } finally {
      stopTyping();
    }
  }

  isBotAuthored(message, previous = null) {
    const author = message?.author || previous?.message?.author || null;
    if (!author) return false;
    return Boolean(author.bot) || Boolean(this.botUserId && String(author.id) === String(this.botUserId));
  }

  async admitDiscordEntry(entry, options = {}, before = Promise.resolve()) {
    const message = entry.message;
    const channel = String(message?.channel_id || '');
    if (!channel || message?.guild_id) {
      await before;
      return this.deliverNormalized(message, options);
    }
    const previous = this.dmInboundTails.get(channel) || Promise.resolve();
    // Register synchronously before awaiting so later gateway events cannot
    // overtake this revision. Rejection of one turn must not poison the tail.
    const task = previous.catch(() => {}).then(async () => {
      await before;
      const state = this.runtime.state?.(channel, message.id);
      if (state && (state.deleted || state.revision !== entry.revision)) {
        safeLog('DM_INBOUND_REVISION_SUPERSEDED');
        return null;
      }
      return this.deliverNormalized(message, options);
    });
    this.dmInboundTails.set(channel, task);
    try {
      return await task;
    } finally {
      if (this.dmInboundTails.get(channel) === task) this.dmInboundTails.delete(channel);
    }
  }

  async handleMessageCreate(message) {
    if (this.isBotAuthored(message)) {
      if (String(message?.author?.id)===this.botUserId && /^r1[0-9a-f]{22}$/.test(String(message?.nonce||''))) {
        const realtime=this.getRealtimeTransport();
        if (realtime) {
          try { await realtime.observeCreate(message); }
          catch(error) { safeLog('REALTIME_GATEWAY_RECEIPT_FAILED',errorLabel(error)); }
        }
      }
      return;
    }
    const entry = this.runtime.recordCreate(message);
    if (!entry || entry.duplicate) return;
    if (await this.runOwnerCallText(entry)) return;
    await this.admitDiscordEntry(entry, { revision: entry.revision });
  }

  async runOwnerCallText(entry) {
    const { message } = entry;
    const pilot = this.voicePilot;
    if (!pilot.follow || message.author?.id !== pilot.config.ownerId || message.webhook_id
        || (message.guild_id && message.guild_id !== pilot.config.guildId)
        || (message.type !== undefined && message.type !== 0)
        || message.message_reference || message.attachments?.length || message.sticker_items?.length) return false;
    const action = parseOwnerCallText(message.content, { requireName: !!message.guild_id });
    if (!action) return false;
    const socket = this.socket;
    const botId = this.botUserId;
    const isCurrent = () => !!socket && this.socket === socket && this.ready && !this.stopped
      && this.botUserId === botId && socket.readyState === WebSocket.OPEN;
    const sourceCurrent = () => {
      const state = this.runtime.state?.(message.channel_id, message.id);
      return !!state && !state.deleted && state.revision === entry.revision;
    };
    const outcome = await pilot.command({ action, guildId: pilot.config.guildId,
      channelId: message.channel_id, actorId: message.author.id, sourceCurrent }, {
      botId, isCurrent, send: (payload) => this.sendVoiceGateway(payload),
    });
    safeLog('DISCORD_OWNER_CALL_COMMAND', `action=${action} outcome=${outcome}`);
    return true;
  }

  async handleMessageUpdate(partial) {
    const previous = this.runtime.state(partial?.channel_id, partial?.id);
    if (this.isBotAuthored(partial, previous)) {
      this.runtime.recordUpdate(partial);
      return;
    }
    const entry = this.runtime.recordUpdate(partial);
    if (!entry || entry.duplicate || !entry.semanticChanged) return;
    // Invalidation begins immediately, even if another turn is generating.
    // Reserve the edited turn's admission position before waiting for the ACK.
    const invalidation = this.core.invalidateSource({
      conversationId: partial.channel_id,
      nativeMessageId: partial.id,
      reason: 'DISCORD_MESSAGE_UPDATED',
      transportRevision: entry.revision,
    }).catch(() => {});
    await this.admitDiscordEntry(entry, {
      revision: entry.revision,
      syntheticMessageId: discordEditMessageId(partial.id, entry.revision),
    }, invalidation);
  }

  async handleMessageDelete(event) {
    const previous = this.runtime.state(event?.channel_id, event?.id);
    const botAuthored = this.isBotAuthored(null, previous);
    const entry = this.runtime.recordDelete(event);
    if (!entry || entry.duplicate || botAuthored
        || await this.cleanup.isCleanupDelete(this.applicationId, event.channel_id, event.id)) return;
    await this.core.invalidateSource({
      conversationId: event.channel_id,
      nativeMessageId: event.id,
      reason: 'DISCORD_MESSAGE_DELETED',
      transportRevision: entry.revision,
    }).catch(() => {});
  }

  async handleMessageBulkDelete(event) {
    const botIds = new Set(
      (event?.ids || []).filter((id) => this.isBotAuthored(null, this.runtime.state(event.channel_id, id))).map(String),
    );
    const entries = this.runtime.recordBulkDelete(event);
    // Re-delivery must also retry an unacknowledged invalidation. Core owns
    // persisted per-message revision fences; local Gateway dedupe is not an ACK.
    const relevant = [...new Map(entries.filter(entry => !botIds.has(String(entry.id)))
      .map(entry => [entry.id, entry])).values()];
    const cleanup = await this.cleanup.cleanupDeletes(this.applicationId, event.channel_id, relevant.map(entry => entry.id));
    const ordinary = relevant.filter(entry => !cleanup.has(entry.id));
    for (let offset = 0; offset < ordinary.length; offset += 100) {
      // Do not swallow HTTP errors (including 429), and do not retry in a loop.
      // A later Gateway re-delivery rechecks receipts before safely replaying.
      await this.core.invalidateSources({
        conversationId: event.channel_id,
        reason: 'DISCORD_MESSAGE_BULK_DELETED',
        items: ordinary.slice(offset, offset + 100).map(entry => ({
          nativeMessageId: entry.id, transportRevision: entry.revision,
        })),
      });
    }
  }

  handleReaction(event, added) {
    const normalized = normalizeDiscordReaction(event, { added });
    if (!normalized || normalized.actor_id === this.botUserId) return;
    this.runtime.recordReaction(event, added);
  }

  validateCausalGroup(item) {
    const members=item?.metadata?.causal_group_members;
    const sources=item?.metadata?.causal_group_sources;
    if (members===undefined && sources===undefined) return true;
    if (!Array.isArray(members) || members.length<1 || members.length>3
        || !Array.isArray(sources) || sources.length!==members.length
        || new Set(members).size!==members.length) return false;
    const seen=new Set();
    for (const source of sources) {
      if (!source || !members.includes(source.turn_id) || seen.has(source.turn_id)
          || typeof source.source_message_id!=='string' || !source.source_message_id
          || !Number.isInteger(source.transport_revision) || source.transport_revision<1) return false;
      seen.add(source.turn_id);
      if (!this.runtime.validateOutbound({conversation_id:item.conversation_id,
          source_message_id:source.source_message_id,
          metadata:{transport_revision:source.transport_revision}}).ok) return false;
    }
    return true;
  }

  getRealtimeTransport() {
    if (!enabled('AMORA_DISCORD_REALTIME',false) || !this.botUserId
        || typeof this.core.realtimeNext!=='function' || typeof this.core.realtimeOperation!=='function')
      return null;
    if (!this.realtimeTransport || this.realtimeTransport.botUserId!==this.botUserId) {
      this.realtimeTransport=new RealtimeWorkerTransport({core:this.core,rest:this.rest,
        botUserId:this.botUserId,sourceCurrent:e=>this.ready && !this.stopped &&
          this.runtime.validateOutbound({conversation_id:e.channelId,source_message_id:e.sourceId,
            metadata:{transport_revision:e.revision}}).ok &&
          (!Array.isArray(e.groupSources) || e.groupSources.every(s=>
            this.runtime.validateOutbound({conversation_id:e.channelId,source_message_id:s.source_message_id,
              metadata:{transport_revision:s.transport_revision}}).ok))});
    }
    return this.realtimeTransport;
  }

  async flushOutbound() {
    if (this.processingOutbound) return;
    this.processingOutbound = true;
    try {
      const realtime=this.getRealtimeTransport();
      if (realtime) {
        try { await realtime.poll(); } catch(error) { safeLog('REALTIME_POLL_FAILED',errorLabel(error)); }
      }
      for (let drained = 0; drained < 8; drained += 1) {
        const claimStarted = performance.now();
        const claimed = await this.core.claimOutbound(1, OUTBOUND_CLAIM_LEASE_SECONDS, true,
          ...(realtime?[true]:[]));
        const messages = claimed?.messages || [];
        if (!messages.length) break;
        safeLog('OUTBOUND_CLAIMED', messages.length);
        const item = messages[0];
        traceDelivery('claim', item, { claim_ms: performance.now() - claimStarted });
        const validation = this.runtime.validateOutbound(item);
        const quotedSource = item?.metadata?.quoted_sticker_source_id;
        const citedValid = !quotedSource || (/^[0-9]{17,20}$/.test(quotedSource)
          && this.runtime.validateOutbound({
            conversation_id: item.conversation_id, source_message_id: quotedSource,
            metadata: { transport_revision: 1 },
          }).ok);
        if (!validation.ok || !citedValid || !this.validateCausalGroup(item)) {
          await this.core.cancelOutbound(item.id, validation.ok ? 'DISCORD_GROUP_SOURCE_STALE' : `DISCORD_${validation.reason}`).catch(() => {});
          continue;
        }

        if (item?.metadata?.realtime_v1) {
          if (!realtime) break;
          try {
            const outcome=await realtime.final(item);
            safeLog('REALTIME_FINAL',outcome);
            if (outcome!=='confirmed') break;
          } catch(error) {
            safeLog('REALTIME_FINAL_PENDING',errorLabel(error));
            break;
          }
          continue;
        }

        if (item?.metadata?.discord_delivery_claim) {
          try {
            await this.sendCheckpointedOutbound(item);
          } catch (error) {
            safeLog('OUTBOUND_SEGMENT_PENDING', errorLabel(error));
            break;
          }
          continue;
        }
        if (!await this.selectedMemorySendAllowed(item)) continue;
        let externalMessageId = null;
        const sendStarted = performance.now();
        try {
          externalMessageId = item?.metadata?.discord_owner_voice_v1 === true
            ? await this.sendVoiceOutbound(item) : await this.sendOutbound(item);
          traceDelivery('send', item, { send_ms: performance.now() - sendStarted });
        } catch (error) {
          const label = errorLabel(error);
          safeLog('OUTBOUND_SEND_FAILED', label);
          if (isDefinitiveDiscordSendFailure(error)) {
            await this.core.ackOutbound(item.id, {
              sent: false,
              errorCode: `DISCORD_${label}`.slice(0, 120),
            }).catch(() => {});
            continue;
          }
          // 429/5xx/network/timeout can have unknown final delivery outcome. Keep
          // the row claimed; after lease expiry the same deterministic Discord
          // nonce is retried and Discord can return the already-created message.
          safeLog('OUTBOUND_SEND_OUTCOME_UNKNOWN', label);
          break;
        }

        try {
          const ackStarted = performance.now();
          await this.core.ackOutbound(item.id, { sent: true, externalMessageId });
          traceDelivery('ack', item, { ack_ms: performance.now() - ackStarted });
          screenshotTrace(item, 'outbound_ack');
          safeLog('OUTBOUND_SENT');
        } catch (error) {
          // Discord already accepted the message. Never convert an ACK transport
          // failure into sent=false. Leave it claimed and recover by nonce after
          // lease expiry if necessary.
          screenshotTrace(item, 'ack_uncertain');
          safeLog('OUTBOUND_ACK_FAILED', errorLabel(error));
          break;
        }
      }
    } finally {
      this.processingOutbound = false;
    }
  }

  async selectedMemorySendAllowed(item) {
    if (!isExplicitRecall(item) && !item.metadata?.selected_memory_ids?.length) return true;
    return (await this.core.authorizeOutboundSend(item.id))?.allowed === true;
  }

  async sendCheckpointedOutbound(item) {
    const claim = item.metadata.discord_delivery_claim;
    const {lease, chunks, receipts} = claim;
    if (item.platform !== 'discord' || typeof lease !== 'string'
        || !Array.isArray(chunks) || chunks.length < 2 || chunks.length > 32
        || chunks.some(chunk => typeof chunk !== 'string' || !chunk.trim() || chunk.length > 2000)
        || !Array.isArray(receipts) || receipts.length >= chunks.length
        || receipts.some(id => !/^[0-9]{17,20}$/.test(id))) {
      throw new Error('DISCORD_DELIVERY_CHECKPOINT_INVALID');
    }
    const path = `/channels/${encodeURIComponent(item.conversation_id)}/messages`;
    let previousMessageId = receipts.at(-1) ?? null;
    for (let index = receipts.length; index < chunks.length; index++) {
      if (!this.validateCausalGroup(item)) {
        await this.core.cancelOutbound(item.id,'DISCORD_GROUP_SOURCE_STALE');
        return;
      }
      const segment = {lease, index, phase:'prepare'};
      await this.core.ackOutbound(item.id,{sent:false,segment});
      if (!await this.selectedMemorySendAllowed(item)) return;
      let created;
      try {
        const previousExists = previousMessageId
          && this.runtime.state(item.conversation_id, previousMessageId)?.deleted !== true;
        created = await this.rest.request(path,{method:'POST',
          ...(isExplicitRecall(item) ? {maxAttempts: 1} : {}),
          body:discordReplyPayload(chunks[index],{
          replyToMessageId: index > 0 && previousExists ? previousMessageId : item.reply_to_message_id,
          nonce: discordNonce(item.id, index),
        })});
      } catch (error) {
        if (!isDefinitiveDiscordSendFailure(error)) throw error;
        await this.core.ackOutbound(item.id,{sent:false,
          errorCode:`DISCORD_${errorLabel(error)}`.slice(0,120),segment:{...segment,phase:'confirm'}});
        return;
      }
      if (!/^[0-9]{17,20}$/.test(String(created?.id || ''))
          || String(created?.channel_id) !== String(item.conversation_id)) {
        throw new Error('DISCORD_SEGMENT_RECEIPT_INVALID');
      }
      this.runtime.rememberBotMessage(created);
      await this.core.ackOutbound(item.id,{sent:true,externalMessageId:String(created.id),
        segment:{...segment,phase:'confirm'}});
      // Only chain to messages whose external receipt the Core accepted.
      previousMessageId = String(created.id);
    }
    safeLog('OUTBOUND_SEGMENTS_SENT');
  }

  async sendVoiceOutbound(item) {
    const lease = item.metadata?.discord_voice_lease;
    const current = () => this.runtime.validateOutbound(item).reason === 'SOURCE_CURRENT';
    const stop = (code) => {
      const error = new Error(code);
      error.code = code;
      error.retryable = false;
      throw error;
    };
    const fallback = () => this.sendOutbound({
      ...item, text: `Não consegui enviar o áudio. Vai em texto:\n\n${item.text}`,
    });
    const permitted = (item.metadata?.discord_voice_ingest_v1 === 'transcribed'
      || item.metadata?.discord_owner_voice_tag_v1 === true)
      ? enabled('AMORA_DISCORD_DM_AUDIO') : enabled('AMORA_DISCORD_OWNER_VOICE');
    if (!current()) return stop('DISCORD_VOICE_SOURCE_STALE');
    if (!permitted || item.platform !== 'discord' ||
        item.target_entity_id !== 'PERSON_BK' || typeof lease !== 'string' ||
        typeof this.core.discordVoiceAttachment !== 'function') return fallback();
    let bytes;
    try {
      bytes = await this.core.discordVoiceAttachment(item.id, lease);
    } catch (error) {
      if (error?.status === 410 || error?.status === 409 || !current())
        return stop('DISCORD_VOICE_SOURCE_STALE');
      // Core synthesis never sends to Discord, so a transport failure here has
      // no ambiguous Discord side effect; original answer can go out as text.
      return fallback();
    }
    if (!current()) return stop('DISCORD_VOICE_SOURCE_STALE');
    const filename = 'amora-voz.wav';
    const payload = discordReplyPayload('', {
      replyToMessageId: item.reply_to_message_id, nonce: discordNonce(item.id, 0),
    });
    const form = new FormData();
    form.append('payload_json', JSON.stringify({
      ...payload, attachments: [{ id: 0, filename, description: 'Áudio gerado na voz da Amora' }],
    }));
    form.append('files[0]', new Blob([bytes], { type: 'audio/wav' }), filename);
    let created;
    try {
      created = await this.rest.request(`/channels/${encodeURIComponent(item.conversation_id)}/messages`, {
        method: 'POST', multipart: form, maxAttempts: 1,
      });
    } catch (error) {
      if (isDefinitiveDiscordSendFailure(error) && [400, 413, 415, 422].includes(Number(error.status))
          && current()) return fallback();
      throw error;
    }
    if (!created?.id || String(created.channel_id) !== String(item.conversation_id) ||
        !created.attachments?.some((asset) => asset?.id && asset.filename === filename && asset.size === bytes.byteLength))
      return stop('DISCORD_VOICE_ATTACHMENT_UNCONFIRMED');
    this.runtime.rememberBotMessage(created);
    return created.id;
  }

  async sendOutbound(item) {
    const chunks = splitDiscordText(item.text, 2000);
    if (!chunks.length) throw new Error('EMPTY_OUTBOUND');
    if (item.metadata?.web_capture_reclaim) {
      // A previous lease may have sent the image. Never replay an expired
      // capture from an unknown state. The user may issue a fresh retry.
      screenshotTrace(item, 'receipt_uncertain');
      const error = new Error('WEB_SCREENSHOT_RECEIPT_UNCERTAIN');
      error.code = 'WEB_SCREENSHOT_RECEIPT_UNCERTAIN';
      error.retryable = false;
      throw error;
    }
    // The Core minted this flag after verified owner DM consent. A user/LLM
    // cannot smuggle screenshot destinations into the worker's text path.
    // Backward-compatible with a previous Core during independent deploys:
    // its verified screenshot source already implies an explicit owner request.
    const verifiedSource = item?.metadata?.web_capture_owner_verified === true
      && typeof item?.metadata?.web_capture_source === 'string';
    const screenshotRequested = item?.platform === 'discord'
      && (item?.metadata?.web_capture_requested === true || verifiedSource);
    const authorizedScreenshot = screenshotRequested && verifiedSource;
    const captureReplyHint = /^(?:solicitei a captura|vou solicitar o envio do print)/i
      .test(String(item?.text || '').trim());
    if (captureReplyHint && !screenshotRequested) {
      // A Core capture-status message with no transport metadata must not
      // silently masquerade as a screenshot attempt. Never infer a URL from text.
      safeLog('WEB_SCREENSHOT_METADATA_MISSING');
      screenshotTrace(item, 'metadata_missing');
      const note = '\n\n(O pedido de print chegou sem autorização de anexo. Nada foi enviado.)';
      if (chunks[0].length + note.length <= 2000) chunks[0] += note;
      else chunks.push(note.trim());
    }
    safeLog('WEB_SCREENSHOT_DISPATCH', 'requested=' + screenshotRequested
      + ' authorized=' + authorizedScreenshot);
    const trace = (stage, extra) => screenshotTrace(item, stage, extra);
    trace(authorizedScreenshot ? 'authorized' : 'denied_or_no_target');
    const screenshot = authorizedScreenshot
      ? await this.webScreenshots.capture(item.metadata.web_capture_source, {
          captureId: createHash('sha256').update(String(item.id)).digest('hex').slice(0,24), trace })
      : null;
    if (screenshotRequested && !screenshot) {
      const knownFailures = new Set([
        'disabled', 'invalid_public_url', 'daily_limit',
        'provider_rate_limited', 'provider_auth_required',
        'provider_http_error', 'provider_response_invalid', 'provider_refused',
        'provider_image_url_invalid', 'image_cdn_http_error',
        'image_mime_invalid', 'image_bytes_invalid', 'provider_timeout',
        'provider_network_error', 'provider_unknown', 'backend_unavailable', 'navigation_failed',
      ]);
      const rawCode = authorizedScreenshot ? this.webScreenshots.lastFailureCode : null;
      const reason = authorizedScreenshot
        ? (knownFailures.has(rawCode) ? rawCode : 'provider_unknown')
        : 'no_authorized_public_page';
      safeLog('WEB_SCREENSHOT_UNAVAILABLE', 'reason=' + reason);
      const state = !authorizedScreenshot ? 'no_target' : reason === 'navigation_failed' ? 'nav_failed'
        : ['image_mime_invalid', 'image_bytes_invalid'].includes(reason) ? 'invalid_raster'
        : ['image_cdn_http_error', 'provider_network_error'].includes(reason) ? 'transfer_failed' : 'capture_failed';
      trace(state, { reason });
      const note = authorizedScreenshot
        ? '\n\n(Não consegui capturar o print. Código: ' + reason
          + '. Nenhum anexo foi enviado.)'
        : '\n\n(Não existe uma página pública autorizada para este print. Nenhum anexo foi enviado.)';
      if (chunks[0].length + note.length <= 2000) chunks[0] += note;
      else chunks.push(note.trim());
    }
    let firstMessageId = null;
    let previousMessageId = null;
    for (let index = 0; index < chunks.length; index += 1) {
      if (!this.validateCausalGroup(item)) throw new Error('DISCORD_GROUP_SOURCE_STALE');
      const previousExists = previousMessageId
        && this.runtime.state(item.conversation_id, previousMessageId)?.deleted !== true;
      const payload = discordReplyPayload(chunks[index], {
        replyToMessageId: index > 0 && previousExists ? previousMessageId : item.reply_to_message_id,
        nonce: discordNonce(item.id, index),
      });
      const messagePath = `/channels/${encodeURIComponent(item.conversation_id)}/messages`;
      let created;
      let imageUploadRejected = false;
      try {
        if (index === 0 && screenshot) trace('multipart_request', {
          bytes: screenshot.bytes.length, mime: screenshot.mime, filename: screenshot.filename });
        created = await this.rest.request(messagePath, {
          method: 'POST',
          ...(index === 0 && screenshot
            ? { multipart: screenshotMultipart(payload, screenshot), maxAttempts: 1 }
            : { body: payload, ...(isExplicitRecall(item) ? {maxAttempts: 1} : {}) }),
        });
      } catch (error) {
        // A definitive 4xx means the screenshot upload was rejected and no
        // message was accepted. Deliver links as JSON instead of silencing
        // the reply. For uncertain network/5xx outcomes, do NOT duplicate
        // the message: let the existing nonce/ack recovery own retry.
        if (!(index === 0 && screenshot && error?.retryable === false
            && [400, 413, 415, 422].includes(Number(error?.status)))) {
          if (index === 0 && screenshot) trace(error?.status === 429 ? 'rate_limited' : 'receipt_uncertain', {
            status: Number(error?.status) || null });
          throw error;
        }
        imageUploadRejected = true;
        safeLog('WEB_SCREENSHOT_UPLOAD_REJECTED', 'status=' + error.status);
        trace('upload_rejected', { status: Number(error.status) });
        // The raster was fetched successfully, but Discord rejected the
        // multipart. Surface a *verified* Microlink CDN URL when present so
        // the owner can still open the actual screenshot. A link is not an
        // attachment; do not claim otherwise.
        const trustedFallback = typeof screenshot.imageUrl === 'string'
          && /^https:\/\/(?:(?:cdn|[a-z]{3}|[a-z]{3}\d)\.microlink\.io|microlink-cdn\.s3\.amazonaws\.com)\//.test(screenshot.imageUrl)
          ? screenshot.imageUrl : '';
        const note = '\n\n(O Discord recusou o anexo do print. '
          + (trustedFallback ? 'Captura disponível pelo link verificado: ' + trustedFallback
            : 'A captura não foi entregue.') + ')';
        const fallbackPayload = {
          ...payload,
          content: (payload.content + note).slice(0, 2000),
        };
        created = await this.rest.request(messagePath, {
          method: 'POST', body: fallbackPayload,
        });
      }
      if (item.metadata?.durable_detail_section_v1 && (
          !/^[0-9]{17,20}$/.test(String(created?.id || ''))
          || String(created?.channel_id) !== String(item.conversation_id)
          || !this.botUserId || String(created?.author?.id) !== this.botUserId)) {
        throw new Error('DISCORD_DETAIL_RECEIPT_INVALID');
      }
      if (created?.id && created?.channel_id) this.runtime.rememberBotMessage(created);
      if (!firstMessageId) firstMessageId = created?.id || null;
      previousMessageId = /^[0-9]{17,20}$/.test(String(created?.id || ''))
        && String(created?.channel_id) === String(item.conversation_id) ? String(created.id) : null;
      const attachmentConfirmed = created?.id && String(created?.channel_id) === String(item.conversation_id)
        && Array.isArray(created.attachments) && created.attachments.find(
          (entry) => entry?.id && entry?.filename === screenshot?.filename
            && entry.size === screenshot?.bytes?.byteLength
        );
      if (index === 0 && screenshot && !imageUploadRejected && !attachmentConfirmed) {
        // Accepted text is not proof of an attached image. Never retry the
        // uncertain image request: send a clearly labeled status instead.
        safeLog('WEB_SCREENSHOT_ATTACHMENT_NOT_CONFIRMED');
        trace('receipt_uncertain');
        const correction = discordReplyPayload(
          'Não consegui confirmar o anexo do print na resposta do Discord. ' +
          (typeof screenshot.imageUrl === 'string' &&
           /^https:\/\/(?:(?:cdn|[a-z]{3}|[a-z]{3}\d)\.microlink\.io|microlink-cdn\.s3\.amazonaws\.com)\//.test(screenshot.imageUrl)
            ? 'É possível abrir a captura neste link: ' + screenshot.imageUrl
            : 'Considere que a captura não foi entregue; os links continuam válidos.'),
          { nonce: discordNonce(item.id, chunks.length), firstChunk: true },
        );
        try {
          const notice = await this.rest.request(messagePath, {
            method: 'POST', body: correction,
          });
          if (notice?.id && notice?.channel_id) this.runtime.rememberBotMessage(notice);
        } catch (noticeError) {
          safeLog('WEB_SCREENSHOT_RECEIPT_NOTICE_FAILED', errorLabel(noticeError));
        }
      } else if (index === 0 && screenshot && !imageUploadRejected) {
        safeLog('WEB_SCREENSHOT_ATTACHMENT_CONFIRMED');
        trace('attachment_confirmed', { message_id: /^[0-9]{17,20}$/.test(String(created.id)) ? String(created.id) : '-',
          attachment_id: /^[0-9]{17,20}$/.test(String(attachmentConfirmed.id)) ? String(attachmentConfirmed.id) : '-',
          filename: screenshot.filename, size: attachmentConfirmed.size });
      }
    }
    return firstMessageId;
  }
}

async function main() {
  const config = workerConfig('discord');
  const token = process.env.DISCORD_BOT_TOKEN || '';
  const core = new MessagingCoreClient(config);
  const worker = new DiscordWorker({
    token,
    core,
    accountScope: config.accountScope,
    remoteProcessingAllowed: enabled('AMORA_PLATFORM_REMOTE_PROCESSING', false),
    applicationId: process.env.DISCORD_APPLICATION_ID || null,
    testGuildId: process.env.DISCORD_TEST_GUILD_ID || null,
  });
  process.on('SIGTERM', () => worker.stop());
  process.on('SIGINT', () => worker.stop());
  const stopDrain = installCleanupDrain(worker,
    process.env.AMORA_DISCORD_CLEANUP_CUTOVER === '1',
    safeLog, process.env.AMORA_DISCORD_CLEANUP_RECEIPTS_PATH);
  try { await worker.run(); } finally { stopDrain(); }
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((error) => {
    safeLog('FATAL', errorLabel(error));
    process.exitCode = 1;
  });
}
