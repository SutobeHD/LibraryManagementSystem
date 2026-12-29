/**
 * DawEngine — Web Audio API Playback Engine
 *
 * Manages AudioContext lifecycle, audio loading, and region-based playback.
 * Designed for the DJ Edit DAW — schedules multiple AudioBufferSourceNodes
 * to play back non-contiguous regions seamlessly.
 */

import { convertFileSrc } from '@tauri-apps/api/core';
import { apiBaseUrl } from '../api/baseUrl';
import { log } from '../utils/log';

// ─── ENGINE STATE ──────────────────────────────────────────────────────────────

let audioContext = null;
let activeSourceNodes = [];
let playbackStartTime = 0; // audioContext.currentTime when playback started
let playbackOffset = 0; // timeline offset where playback started (seconds)
let _isPlaying = false;
let _onPlaybackEnd = null;
let animFrameId = null;
let playRun = 0; // one number per play or stop; a start that waited too long sees it is outdated
let endTimer = null; // the pending checkEnd timer of the running playback
let idleTimer = null; // pending idle suspend
let suspendPending = false; // suspend() called, audioContext.state not updated yet

// An open output stream keeps the audio device busy; close it after this long without playback.
export const IDLE_SUSPEND_MS = 8000;
const END_CHECK_MS = 50;

// Formats the webview cannot decode from the raw file; /api/audio/stream converts them.
const BACKEND_ONLY_AUDIO_RE = /\.aiff?$/i;

const backendStreamUrl = (filepath) =>
    `${apiBaseUrl()}/api/audio/stream?path=${encodeURIComponent(filepath)}`;

// ─── AUDIO CONTEXT LIFECYCLE ───────────────────────────────────────────────────

/**
 * Get or create the AudioContext. Created in suspended state per browser policy.
 * @returns {AudioContext}
 */
export function getAudioContext() {
    if (!audioContext) {
        audioContext = new (window.AudioContext || window.webkitAudioContext)();
        log.info('[DawEngine] AudioContext created, state:', audioContext.state);
        // After a click it starts out running, even if the track is only looked at.
        scheduleIdleSuspend();
    }
    return audioContext;
}

function cancelIdleSuspend() {
    clearTimeout(idleTimer);
    idleTimer = null;
}

// Let the audio output sleep once nothing has played for IDLE_SUSPEND_MS.
function scheduleIdleSuspend() {
    cancelIdleSuspend();
    idleTimer = setTimeout(suspendIdleContext, IDLE_SUSPEND_MS);
}

async function suspendIdleContext() {
    idleTimer = null;
    const ctx = audioContext;
    if (_isPlaying || !ctx || ctx.state !== 'running') return;
    suspendPending = true;
    try {
        await ctx.suspend();
        log.info('[DawEngine] AudioContext suspended (idle)');
    } catch (err) {
        console.warn('[DawEngine] Idle suspend failed:', err);
    } finally {
        suspendPending = false;
    }
}

/**
 * Start waking the AudioContext. Must be called from a user gesture handler.
 * Does not wait for it: playRegions() does, and only there a stop during the wake-up counts.
 * @returns {Promise<void>}
 */
export async function resumeContext() {
    ensureContext().catch((err) => console.warn('[DawEngine] Resume failed:', err));
    if (!_isPlaying) scheduleIdleSuspend();
}

/**
 * Ensure context is ready. Call this before any playback operation.
 */
async function ensureContext() {
    const ctx = getAudioContext();
    cancelIdleSuspend();
    // While a suspend() is under way the state still reads 'running'.
    if (ctx.state !== 'running' || suspendPending) {
        await ctx.resume();
        log.info('[DawEngine] AudioContext resumed');
    }
    return ctx;
}

/**
 * Dispose of the AudioContext and clear resources.
 * Important for preventing memory leaks in SPAs.
 */
export async function dispose() {
    stopPlayback();
    cancelIdleSuspend();
    clearCache();
    const ctx = audioContext;
    audioContext = null; // before the await: nobody may get the closing context
    if (ctx && ctx.state !== 'closed') {
        await ctx.close();
        log.info('[DawEngine] AudioContext closed and disposed');
    }
}

// ─── AUDIO LOADING ─────────────────────────────────────────────────────────────

/**
 * Audio buffer cache. Key = filepath, Value = AudioBuffer.
 * Holds one track: a decoded 6-minute track takes well over 100 MB, and the
 * editor stays mounted for the whole session.
 */
const bufferCache = new Map();
let latestLoad = 0;

// Keep only this track; a load that a newer one has overtaken is not kept.
function cacheBuffer(filepath, audioBuffer, load) {
    if (load !== latestLoad) return;
    bufferCache.clear();
    bufferCache.set(filepath, audioBuffer);
}

/**
 * Load and decode an audio file into an AudioBuffer.
 * Caches the latest track; going back to an earlier one decodes it again.
 *
 * @param {string} filepath - Path to audio file
 * @returns {Promise<AudioBuffer>}
 */
export async function loadAudio(filepath) {
    const load = ++latestLoad;

    // Check cache first
    if (bufferCache.has(filepath)) {
        return bufferCache.get(filepath);
    }

    const ctx = getAudioContext();

    // 1. Try Tauri asset URL first (if available). AIFF never decodes from the raw file
    //    (Chromium/WebView2 have no AIFF decoder) — the backend serves it as WAV.
    let url;
    let useBackend = BACKEND_ONLY_AUDIO_RE.test(filepath);

    if (!useBackend) {
        try {
            url = convertFileSrc(filepath);
        } catch (err) {
            console.warn('[DawEngine] convertFileSrc failed/not available, using backend.', err);
            useBackend = true;
        }
    }

    if (useBackend) {
        url = backendStreamUrl(filepath);
    }

    log.debug('[DawEngine] Loading audio:', filepath);
    log.debug('[DawEngine] constructed URL:', url);

    try {
        let response = await fetch(url);

        // If fetch fails (or 404/500), try backend fallback if not already used
        if (!response.ok && !useBackend) {
            console.warn(
                `[DawEngine] Asset URL fetch failed (${response.status}), retrying with backend...`
            );
            const backendUrl = backendStreamUrl(filepath);
            log.debug('[DawEngine] Retrying with:', backendUrl);
            response = await fetch(backendUrl);
        }

        if (!response.ok) {
            console.error(
                `[DawEngine] Final fetch failed: ${response.status} ${response.statusText}`
            );
            throw new Error(`Failed to fetch audio: ${response.status} ${response.statusText}`);
        }

        log.debug(
            '[DawEngine] Fetch success, content-length:',
            response.headers.get('content-length')
        );

        const arrayBuffer = await response.arrayBuffer();
        const audioBuffer = await ctx.decodeAudioData(arrayBuffer);

        cacheBuffer(filepath, audioBuffer, load);
        log.debug('[DawEngine] Decoded:', filepath, `${audioBuffer.duration.toFixed(1)}s`);

        return audioBuffer;
    } catch (err) {
        // If fetch threw network error (e.g. CSP blocked), retry with backend
        if (!useBackend) {
            console.warn('[DawEngine] Network error with asset URL, retrying with backend:', err);
            try {
                const backendUrl = backendStreamUrl(filepath);
                log.debug('[DawEngine] Retrying with:', backendUrl);
                const response = await fetch(backendUrl);
                if (!response.ok) throw new Error(`Backend fetch failed: ${response.status}`);

                const arrayBuffer = await response.arrayBuffer();
                const audioBuffer = await ctx.decodeAudioData(arrayBuffer);
                cacheBuffer(filepath, audioBuffer, load);

                log.debug('[DawEngine] Decoded (Retry):', filepath);
                return audioBuffer;
            } catch (retryErr) {
                console.error('[DawEngine] Backend fallback failed:', retryErr);
                throw new Error(`Load failed: ${err.message} -> Retry: ${retryErr.message}`);
            }
        }

        console.error('[DawEngine] Error loading audio:', err);
        throw err;
    }
}

/**
 * Clear the audio buffer cache. A load still running is not kept either.
 */
export function clearCache() {
    latestLoad++;
    bufferCache.clear();
}

// ─── PLAYBACK ──────────────────────────────────────────────────────────────────

/**
 * Play regions from a given timeline position.
 * Schedules one AudioBufferSourceNode per region that overlaps the playback range.
 *
 * @param {Array} regions - Array of region objects with timelineStart, duration, sourceStart, sourceEnd
 * @param {AudioBuffer} sourceBuffer - The decoded audio buffer for the source file
 * @param {number} fromTime - Timeline position to start playback (seconds)
 * @param {number} [toTime] - Optional end time (for loop playback)
 * @param {Function} [onEnd] - Called once when playback reaches the end, also when there is
 *   nothing to play from `fromTime` on or no audio output. Not called after stopPlayback() or a newer start.
 */
export async function playRegions(regions, sourceBuffer, fromTime, toTime = null, onEnd = null) {
    const run = ++playRun;
    clearTimeout(endTimer);
    cancelIdleSuspend();
    let ctx = null;
    try {
        ctx = await ensureContext();
    } catch (err) {
        console.error('[DawEngine] Audio output did not start:', err);
    }
    if (run !== playRun) return; // stopped or started anew while the output woke up

    // Stop any current playback
    stopPlayback();
    cancelIdleSuspend();

    _isPlaying = true;
    _onPlaybackEnd = onEnd;
    playbackStartTime = ctx ? ctx.currentTime : 0;
    playbackOffset = fromTime;

    if (!ctx || !regions || regions.length === 0 || !sourceBuffer) {
        finishPlayback();
        return;
    }

    // Sort regions by timeline position
    const sorted = [...regions].sort((a, b) => a.timelineStart - b.timelineStart);

    // Calculate the total timeline duration
    const timelineEnd = toTime || Math.max(...sorted.map((r) => r.timelineStart + r.duration));

    // Schedule each region that falls within the playback range
    let lastScheduledEnd = 0;

    for (const region of sorted) {
        const regionEnd = region.timelineStart + region.duration;

        // Skip regions entirely before the playback start
        if (regionEnd <= fromTime) continue;
        // Skip regions entirely after the playback end
        if (toTime && region.timelineStart >= toTime) continue;

        // Calculate when this region starts relative to playback start
        const scheduleStart = Math.max(0, region.timelineStart - fromTime);

        // Calculate the offset within the source buffer
        let bufferOffset = region.sourceStart;
        let playDuration = region.sourceDuration || region.sourceEnd - region.sourceStart;

        // If playback starts mid-region, adjust offset and duration
        if (fromTime > region.timelineStart) {
            const skipAmount = fromTime - region.timelineStart;
            bufferOffset += skipAmount;
            playDuration -= skipAmount;
        }

        // If playing to a specific end time, clip the duration
        if (toTime && regionEnd > toTime) {
            playDuration -= regionEnd - toTime;
        }

        if (playDuration <= 0) continue;

        // Create and schedule the source node
        const source = ctx.createBufferSource();
        source.buffer = sourceBuffer;
        source.connect(ctx.destination);
        source.start(ctx.currentTime + scheduleStart, bufferOffset, playDuration);

        activeSourceNodes.push(source);
        lastScheduledEnd = Math.max(lastScheduledEnd, scheduleStart + playDuration);
    }

    if (lastScheduledEnd <= 0) {
        finishPlayback();
        return;
    }

    // Set up end detection
    const checkEnd = () => {
        if (ctx.currentTime - playbackStartTime >= lastScheduledEnd) finishPlayback();
        else endTimer = setTimeout(checkEnd, END_CHECK_MS);
    };
    endTimer = setTimeout(checkEnd, END_CHECK_MS);
}

// The audio ran out by itself: same clean-up as a stop, then tell the caller.
function finishPlayback() {
    const onEnd = _onPlaybackEnd;
    stopPlayback();
    if (onEnd) onEnd();
}

/**
 * Stop all active playback.
 */
export function stopPlayback() {
    playRun++;
    clearTimeout(endTimer);
    endTimer = null;
    for (const node of activeSourceNodes) {
        try {
            node.stop();
        } catch {
            /* already stopped */
        }
        try {
            node.disconnect();
        } catch {
            /* already disconnected */
        }
    }
    activeSourceNodes = [];
    _isPlaying = false;
    _onPlaybackEnd = null;
    if (audioContext) scheduleIdleSuspend();
}

/**
 * Get the current playback position on the timeline (seconds).
 *
 * Returns the time the user is HEARING right now, not the time the
 * audio engine has scheduled. Web Audio's `audioContext.currentTime`
 * is the clock the scheduler uses; samples queued at that timestamp
 * still have to traverse `baseLatency + outputLatency` worth of audio
 * pipeline before reaching the speakers. Without subtracting that
 * delay, the visual playhead races ahead of the audible position by
 * 10-50 ms (whatever the OS audio stack reports). Visible as the
 * user-reported "visuelles geht voraus".
 *
 * Both latency fields are in seconds and may be undefined on older
 * browsers — fall back to 0 in that case (no compensation, matches
 * pre-fix behaviour).
 *
 * @returns {number}
 */
export function getCurrentTime() {
    if (!_isPlaying || !audioContext) return playbackOffset;
    const elapsed = audioContext.currentTime - playbackStartTime;
    const latency = (audioContext.baseLatency || 0) + (audioContext.outputLatency || 0);
    return Math.max(playbackOffset, playbackOffset + elapsed - latency);
}

/**
 * Check if currently playing.
 * @returns {boolean}
 */
export function isPlaying() {
    return _isPlaying;
}

// ─── OFFLINE RENDERING (EXPORT) ────────────────────────────────────────────────

/**
 * Render the timeline to an AudioBuffer using OfflineAudioContext.
 * Used for WAV/MP3 export.
 *
 * Critical fixes for Rekordbox-accurate export:
 * 1. **playbackRate**: When source duration ≠ timeline duration, the source is
 *    pitch-shifted/stretched so the audio fits exactly into the timeline slot.
 *    Rekordbox edit projects routinely have BPM-aligned cuts where source beats
 *    map to timeline beats with different tempos.
 * 2. **Volume envelopes**: If `volumeEnvelope` is provided (from .rbep <volume>),
 *    a per-region GainNode applies the volume value over its time range.
 * 3. **Tight scheduling**: Each region gets its own GainNode so volumes don't bleed.
 *
 * @param {Array} regions - Regions to render: { timelineStart, duration|timelineEnd, sourceStart, sourceEnd|sourceDuration, gain? }
 * @param {AudioBuffer} sourceBuffer - Source audio buffer
 * @param {number} sampleRate - Output sample rate (default: 44100)
 * @param {Function} [onProgress] - Progress callback (0-1)
 * @param {Array} [volumeEnvelope] - Optional volume sections: { startSec, endSec, vol }
 * @returns {Promise<AudioBuffer>}
 */
export async function renderTimeline(
    regions,
    sourceBuffer,
    sampleRate = 44100,
    onProgress = null,
    volumeEnvelope = null
) {
    if (!regions || regions.length === 0 || !sourceBuffer) {
        throw new Error('No regions or source buffer to render');
    }

    // Sort regions by timeline position
    const sorted = [...regions].sort((a, b) => a.timelineStart - b.timelineStart);

    // Calculate total duration from MAX of (timelineStart + timelineDuration)
    const totalDuration = Math.max(
        ...sorted.map((r) => {
            const dur = r.duration || (r.timelineEnd || 0) - r.timelineStart;
            return r.timelineStart + Math.max(0, dur);
        })
    );

    if (totalDuration <= 0) {
        throw new Error(`Invalid timeline duration: ${totalDuration}`);
    }

    const totalSamples = Math.ceil(totalDuration * sampleRate);
    const numChannels = sourceBuffer.numberOfChannels;

    const offlineCtx = new OfflineAudioContext(numChannels, totalSamples, sampleRate);

    // Master output gain (for volume envelopes spanning the whole timeline)
    const masterGain = offlineCtx.createGain();
    masterGain.gain.value = 1.0;
    masterGain.connect(offlineCtx.destination);

    // Apply volume envelope if provided
    if (volumeEnvelope && Array.isArray(volumeEnvelope) && volumeEnvelope.length > 0) {
        for (const env of volumeEnvelope) {
            const t = Math.max(0, env.startSec || 0);
            const v = Math.max(0, Math.min(2, env.vol ?? 1.0));
            try {
                masterGain.gain.setValueAtTime(v, t);
            } catch (e) {
                console.warn('[renderTimeline] Volume envelope point failed:', e);
            }
        }
    }

    // Schedule each region with proper rate-stretching and gain
    for (const region of sorted) {
        const timelineDur = region.duration || (region.timelineEnd || 0) - region.timelineStart;
        const sourceDur =
            region.sourceDuration || (region.sourceEnd || 0) - (region.sourceStart || 0);

        if (timelineDur <= 0 || sourceDur <= 0) {
            console.warn('[renderTimeline] Skipping invalid region:', region);
            continue;
        }

        const source = offlineCtx.createBufferSource();
        source.buffer = sourceBuffer;

        // Per-region gain (so each region can have its own volume)
        const regionGain = offlineCtx.createGain();
        regionGain.gain.value = region.gain ?? 1.0;

        // CRITICAL: rate-stretch the source so its audio fills the timeline slot exactly.
        // This matches Rekordbox behavior — when an edit cut has different source/timeline
        // BPMs, the source is pitch-shifted to align beats. Without this, exports have
        // gaps or overlaps and fail to match what Rekordbox plays back.
        const playbackRate = sourceDur / timelineDur;
        if (Number.isFinite(playbackRate) && playbackRate > 0) {
            source.playbackRate.value = playbackRate;
        }

        source.connect(regionGain);
        regionGain.connect(masterGain);

        // start(when, offset, duration) — duration is in SOURCE time, not timeline time
        try {
            source.start(region.timelineStart, region.sourceStart, sourceDur);
        } catch (e) {
            console.error('[renderTimeline] start() failed for region:', region, e);
        }
    }

    if (onProgress) onProgress(0.1);

    const renderedBuffer = await offlineCtx.startRendering();

    if (onProgress) onProgress(1.0);

    return renderedBuffer;
}

/**
 * Convert an AudioBuffer to a 16-bit PCM WAV ArrayBuffer.
 *
 * @param {AudioBuffer} buffer
 * @param {boolean} [normalize=false] — peak-normalize to ~ -0.17 dBFS before quantization
 * @returns {ArrayBuffer} Raw WAV bytes (wrap in Blob for download or Uint8Array for fs write)
 */
export function audioBufferToWav(buffer, normalize = false) {
    const numChannels = buffer.numberOfChannels;
    const sampleRate = buffer.sampleRate;
    const format = 1; // PCM
    const bitDepth = 16;

    const bytesPerSample = bitDepth / 8;
    const blockAlign = numChannels * bytesPerSample;
    const dataLength = buffer.length * blockAlign;
    const headerLength = 44;
    const totalLength = headerLength + dataLength;

    const arrayBuffer = new ArrayBuffer(totalLength);
    const view = new DataView(arrayBuffer);

    let offset = 0;

    // Helper functions
    const writeString = (str) => {
        for (let i = 0; i < str.length; i++) {
            view.setUint8(offset++, str.charCodeAt(i));
        }
    };
    const writeUint32 = (val) => {
        view.setUint32(offset, val, true);
        offset += 4;
    };
    const writeUint16 = (val) => {
        view.setUint16(offset, val, true);
        offset += 2;
    };

    // RIFF header
    writeString('RIFF');
    writeUint32(totalLength - 8);
    writeString('WAVE');

    // fmt chunk
    writeString('fmt ');
    writeUint32(16); // chunk size
    writeUint16(format); // PCM
    writeUint16(numChannels);
    writeUint32(sampleRate);
    writeUint32(sampleRate * blockAlign); // byte rate
    writeUint16(blockAlign);
    writeUint16(bitDepth);

    // data chunk
    writeString('data');
    writeUint32(dataLength);

    // Extract channel data
    const channels = [];
    for (let ch = 0; ch < numChannels; ch++) {
        channels.push(buffer.getChannelData(ch));
    }

    // Optional normalization: scale all samples so the peak hits ~ -0.17 dBFS (0.98).
    let scale = 1.0;
    if (normalize) {
        let peak = 0;
        for (const ch of channels) {
            for (let i = 0; i < ch.length; i++) {
                const a = Math.abs(ch[i]);
                if (a > peak) peak = a;
            }
        }
        if (peak > 0) scale = 0.98 / peak;
    }

    // Write interleaved samples
    for (let i = 0; i < buffer.length; i++) {
        for (let ch = 0; ch < numChannels; ch++) {
            let sample = channels[ch][i] * scale;
            sample = Math.max(-1, Math.min(1, sample));
            sample = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
            view.setInt16(offset, sample, true);
            offset += 2;
        }
    }

    return arrayBuffer;
}

export default {
    getAudioContext,
    resumeContext,
    loadAudio,
    clearCache,
    playRegions,
    stopPlayback,
    getCurrentTime,
    isPlaying,
    renderTimeline,
    audioBufferToWav,
    dispose,
};
