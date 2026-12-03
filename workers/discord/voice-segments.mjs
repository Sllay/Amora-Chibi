// Offline boundary only. Do not wire Discord ingress or external STT here.
// A trusted adapter must attest the full roster and each authenticated grant.
// No identity guesses, diarization or shared PCM channel.
import { isDiscordSnowflake } from './voice-call.mjs';

export class VoiceSegmentGate {
  constructor({ now = Date.now, maxBytesPerSpeaker = 512 * 1024, maxSessionMs = 60_000,
    maxSpeakers = 8 } = {}) {
    this.now = now;
    this.maxBytesPerSpeaker = maxBytesPerSpeaker;
    this.maxSessionMs = maxSessionMs;
    this.maxSpeakers = maxSpeakers;
    this.stop();
  }

  open({ scope, authenticatedRoster, verifiedGrants }) {
    this.stop();
    if (typeof scope !== 'string' || !scope || !Array.isArray(authenticatedRoster)
        || !Array.isArray(verifiedGrants)
        || authenticatedRoster.length < 1 || authenticatedRoster.length > this.maxSpeakers) return false;
    const ids = new Set(authenticatedRoster);
    if (ids.size !== authenticatedRoster.length || [...ids].some((id) => !isDiscordSnowflake(id))) return false;
    const now = this.now();
    let expiry = now + this.maxSessionMs;
    for (const id of ids) {
      const matches = verifiedGrants.filter((grant) => grant?.userId === id);
      const [grant] = matches;
      if (matches.length !== 1 || grant.scope !== scope
          || grant.purpose !== 'discord-call-stt' || !Number.isFinite(grant.expiresAt)
          || grant.expiresAt <= now) return false;
      expiry = Math.min(expiry, grant.expiresAt);
    }
    this.scope = scope;
    this.expiry = expiry;
    this.segments = new Map([...ids].map((id) => [id, { bytes: 0, chunks: [] }]));
    return true;
  }

  push({ scope, userId, packet }) {
    if (!this.isOpen(scope)) return false;
    const speaker = this.segments.get(userId);
    if (!speaker) { this.stop(); return false; }
    if (!Buffer.isBuffer(packet) || packet.length === 0
        || speaker.bytes + packet.length > this.maxBytesPerSpeaker || speaker.chunks.length >= 3000) {
      this.stop();
      return false;
    }
    speaker.bytes += packet.length;
    speaker.chunks.push(Buffer.from(packet));
    return true;
  }

  take({ scope, userId }) {
    if (!this.isOpen(scope)) return null;
    const speaker = this.segments.get(userId);
    if (!speaker) { this.stop(); return null; }
    if (!speaker.chunks.length) return null;
    this.segments.set(userId, { bytes: 0, chunks: [] });
    return { userId, packets: speaker.chunks };
  }

  isOpen(scope) {
    if (this.scope === null || scope !== this.scope || this.now() >= this.expiry) {
      this.stop();
      return false;
    }
    return true;
  }

  // Roster changes, revocation, disconnect, and reconnect all call stop().
  stop() {
    for (const speaker of this.segments?.values?.() || []) {
      for (const packet of speaker.chunks) packet.fill(0);
    }
    this.scope = null;
    this.expiry = 0;
    this.segments = new Map();
  }
}
