import { spawn } from 'node:child_process';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { MessagingCoreError } from '../common/core-client.mjs';
import { hasCallSignal, muxDiscordCallTurn, MAX_CALL_PACKETS } from './live-call-audio.mjs';

const END_SILENCE_MS = 500;
const MAX_TURN_MS = 5900;
const HOLD_OFF_MS = 500;
const OUTPUT_TAIL_MS = 500;
const FAILED_TURN_HOLD_MS = 2_000;
// 20 ms per frame. Discord's default five frames ends a live response after
// a 100 ms provider gap even if more valid audio is still on the way.
const OUTPUT_GAP_FRAMES = 75;

export function attachLiveCall({ session, actorId, valid, requestTurn, report, stop, detectSignal = hasCallSignal }) {
  const { driver, connection } = session;
  const receiver = connection.receiver;
  if (typeof receiver?.subscribe !== 'function' || !receiver.speaking) throw new Error('VOICE_RECEIVE_UNAVAILABLE');
  const player = driver.createAudioPlayer({ behaviors: { noSubscriber: driver.NoSubscriberBehavior.Stop, maxMissedFrames: OUTPUT_GAP_FRAMES } });
  const subscription = connection.subscribe(player);
  if (!subscription) { player.stop(true); throw new Error('VOICE_PLAYER_UNAVAILABLE'); }
  let current = null, source = null, disposed = false, nextAt = 0;
  let ignoredOwnSpeaking = false;
  let activeResource = null;
  const allowed = () => !disposed && valid();
  function reportFailure(stage, cause) {
    if (!allowed()) return;
    const status = cause instanceof MessagingCoreError && cause.code === 'DISCORD_CALL_CORE_STATUS'
      ? cause.status : null;
    const denied = status === 401 || status === 403;
    const transport = cause instanceof MessagingCoreError && (
      cause.code === 'DISCORD_CALL_CORE_NETWORK' || cause.code === 'DISCORD_CALL_CORE_TIMEOUT'
    ) ? ` reason=${cause.code}` : '';
    const detail = `stage=${stage}` + (Number.isInteger(status) && status >= 400 && status <= 599
      ? ` http_status=${status}` : transport);
    report('DISCORD_CALL_LIVE_TURN_FAILED', detail);
    // Auth/scope denial invalidates the call. Ordinary turn or player failures
    // drop that turn only, with cooldown; no resend, reply or change to the ACL.
    if (denied) { stop(); return; }
    nextAt = Math.max(nextAt, performance.now() + FAILED_TURN_HOLD_MS);
    current?.abort();
    if (stage !== 'input_subscribe' && stage !== 'input_container' && stage !== 'input_stream') player.stop(true);
  }
  const onPlayerError = error => {
    if (!current || current.signal.aborted || !activeResource || error?.resource !== activeResource) return;
    reportFailure('player');
  };
  player.on('error', onPlayerError);

  function stopPlayback() {
    current?.abort();
    current = null;
    activeResource = null;
    player.stop(true);
  }

  async function play(audio) {
    if (!allowed()) return;
    const turn = new AbortController();
    const started = performance.now();
    current = turn;
    ignoredOwnSpeaking = false;
    let pcm, proc, iterator, onPlaying;
    let stage = 'input_decode';
    let traceId, firstPcmMs, firstPlaybackMs;
    // Both durations share the worker's turn-start baseline, before signal detection.
    const elapsedMs = () => Math.round(performance.now() - started);
    try {
      if (!await detectSignal(audio, turn.signal)) {
        if (allowed() && !turn.signal.aborted) report('DISCORD_CALL_NO_CLEAR_SIGNAL');
        return;
      }
      if (!allowed() || turn.signal.aborted) return;
      stage = 'core_first_pcm';
      pcm = await requestTurn(audio, turn.signal, id => { traceId = id; });
      if (!pcm || !allowed() || turn.signal.aborted) return;
      iterator = pcm[Symbol.asyncIterator]();
      const first = await iterator.next();
      if (first.done || !allowed() || turn.signal.aborted) return;
      if (first.value.byteLength) firstPcmMs = elapsedMs();
      const feed = async function* () {
        yield first.value;
        while (allowed() && !turn.signal.aborted) {
          const item = await iterator.next();
          if (item.done) return;
          if (firstPcmMs === undefined && item.value.byteLength) firstPcmMs = elapsedMs();
          yield item.value;
        }
      };
      stage = 'playback';
      proc = spawn('ffmpeg', ['-nostdin','-hide_banner','-loglevel','error','-probesize','32','-analyzeduration','0','-f','s16le','-ar','44100','-ac','1',
        '-i','pipe:0','-ar','48000','-ac','2','-c:a','libopus','-application','voip',
        '-f','ogg','-page_duration','20000','-flush_packets','1','pipe:1'],
      { stdio: ['pipe','pipe','ignore'], signal: turn.signal });
      let procOK;
      const exited = new Promise(resolve => {
        proc.once('error', () => resolve(false));
        proc.once('close', code => resolve(code === 0));
      });
      const resource = driver.createAudioResource(proc.stdout, { inputType: driver.StreamType.OggOpus, silencePaddingFrames: 0 });
      const waitIdle = new Promise((resolve) => {
        const done = () => {
          player.removeListener(driver.AudioPlayerStatus.Idle, done);
          turn.signal.removeEventListener('abort', done);
          resolve();
        };
        player.once(driver.AudioPlayerStatus.Idle, done);
        turn.signal.addEventListener('abort', done, { once: true });
      });
      onPlaying = () => {
        if (allowed() && !turn.signal.aborted) {
          firstPlaybackMs = elapsedMs();
          report('DISCORD_CALL_FIRST_PLAYBACK', String(firstPlaybackMs));
        }
      };
      player.once(driver.AudioPlayerStatus.Playing, onPlaying);
      activeResource = resource;
      player.play(resource);
      await pipeline(Readable.from(feed()), proc.stdin, { signal: turn.signal });
      procOK = await exited;
      if (!procOK && !turn.signal.aborted) throw new Error('CALL_PCM_CONVERSION');
      if (allowed() && !turn.signal.aborted && player.state.status !== driver.AudioPlayerStatus.Idle) await waitIdle;
    } catch (error) { if (!turn.signal.aborted) reportFailure(stage, error); }
    finally {
      turn.abort();
      if (onPlaying) player.removeListener(driver.AudioPlayerStatus.Playing, onPlaying);
      try { await iterator?.return?.(); } catch {}
      if (current === turn) {
        activeResource = null;
        // The speaking event can trail the last packet because of speaker echo.
        if (onPlaying) nextAt = Math.max(nextAt, performance.now() + OUTPUT_TAIL_MS);
        current = null;
      }
      if (traceId) {
        const fields = [`call_trace_id=${traceId}`];
        if (firstPcmMs !== undefined) fields.push(`worker_first_pcm_ms=${firstPcmMs}`);
        if (firstPlaybackMs !== undefined) fields.push(`worker_first_playback_ms=${firstPlaybackMs}`);
        report('DISCORD_CALL_TURN_TIMING', fields.join(' '));
      }
    }
  }

  function speaking(user) {
    if (!allowed()) return;
    if (user !== actorId) { stop(); return; }
    // Discord's speaking event is not a speech detector: noise and local
    // speaker echo can trigger it at the first outgoing syllable. Use a turn
    // lock until playback drains; authorized exits and roster changes still
    // stop immediately (the third-party check above intentionally runs first).
    if (current) {
      if (!ignoredOwnSpeaking) {
        ignoredOwnSpeaking = true;
        report('DISCORD_CALL_MIC_EVENT_IGNORED');
      }
      return;
    }
    if (source || performance.now() < nextAt) return;
    const packets = [];
    let capturedBytes = 0, done = false;
    let stream;
    try { stream = receiver.subscribe(actorId, { end: { behavior: driver.EndBehaviorType.AfterSilence, duration: END_SILENCE_MS } }); }
    catch { reportFailure('input_subscribe'); return; }
    source = stream;
    function finish(use) {
      if (done) return;
      done = true;
      clearTimeout(timer);
      if (source === stream) source = null;
      stream.destroy();
      let audio = null;
      try { if (use && allowed()) audio = muxDiscordCallTurn(packets); }
      catch { reportFailure('input_container'); }
      finally { for (const packet of packets) packet.fill(0); }
      if (audio) {
        nextAt = performance.now() + HOLD_OFF_MS;
        void play(audio).finally(() => audio.fill(0));
      }
    }
    // Hard maximum drops the incomplete turn instead of sending clipped speech.
    const timer = setTimeout(() => finish(false), MAX_TURN_MS);
    timer.unref?.();
    stream.on('data', packet => {
      if (!allowed() || !Buffer.isBuffer(packet) || packet.length > 1275 || !packet.length
        || packets.length >= MAX_CALL_PACKETS || capturedBytes + packet.length > 96 * 1024) { finish(false); return; }
      packets.push(Buffer.from(packet)); capturedBytes += packet.length;
    });
    stream.on('end', () => finish(true));
    stream.on('close', () => finish(false));
    stream.on('error', () => { finish(false); if (allowed()) reportFailure('input_stream'); });
  }

  receiver.speaking.on('start', speaking);
  return () => {
    disposed = true;
    receiver.speaking.removeListener('start', speaking);
    source?.destroy();
    stopPlayback();
    subscription.unsubscribe();
  };
}
