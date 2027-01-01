/**
 * Cues of a library track in the Studio: from GET /api/track/{id}/cues into DAW state, and
 * the markers Auto-Cue sets. Read only: nothing here goes back to Rekordbox.
 *
 * The route answers one of two shapes:
 *   Rekordbox   { Num, InMsec, OutMsec, Comment, ... }  Num -1 = memory cue, 0-7 = pads A-H, ms
 *   saved list  { HotCueNum, InPoint, Name, ... }       HotCueNum 1-8 = pads A-H, seconds
 *               (written by the waveform editor, useWaveformInteractions handleSaveCues)
 * `Kind` is Rekordbox's own numbering and is never read here. Rekordbox colours are raw,
 * uninterpreted values, so pads get their default colour.
 */
import { cuePointsToState, HOT_CUE_COLORS, timelineLength } from './dawState/helpers.js';
import { expandBeatGrid } from './beatGrid.js';

const PADS = HOT_CUE_COLORS.length;
const MEMORY_CUE_RGB = { red: 255, green: 0, blue: 0 };
const AUTO_CUE_BARS = 16;
// Two markers closer than this sit on the same spot; Rekordbox stores whole milliseconds.
const SAME_SPOT_SEC = 0.02;
const CUE_TIMEOUT_MS = 15000;

/** A memory cue as the DAW state and the .rbep file hold it. */
export const memoryCue = (time, name = 'Memory') => ({ name, time, ...MEMORY_CUE_RGB });

/** Whether a memory cue sits at `time` already. */
export const hasMemoryCueAt = (memoryCues, time) =>
    memoryCues.some((cue) => Math.abs(cue.time - time) < SAME_SPOT_SEC);

/** One cue of the route as a cue point of the .rbep shape; null without a usable position. */
function toCuePoint(raw) {
    const isSaved = raw?.HotCueNum !== undefined;
    const position = isSaved ? raw.InPoint : raw?.InMsec;
    if (!Number.isFinite(position) || position < 0) return null;
    const start = isSaved ? position : position / 1000;

    const pad = isSaved ? raw.HotCueNum - 1 : raw.Num;
    const isPad = Number.isInteger(pad) && pad >= 0 && pad < PADS;
    const name = (isSaved ? raw.Name : raw.Comment) || '';
    // A loop shows as a cue at its start: DAW loops have no pad, it would leave its pad empty.
    if (!isPad) return { type: 0, num: -1, start, ...memoryCue(start, name || undefined) };
    const { red, green, blue } = HOT_CUE_COLORS[pad];
    const letter = String.fromCharCode(65 + pad);
    return { type: 0, num: pad, start, name: name || letter, red, green, blue };
}

/** `{ hotCues, memoryCues, loops }` of the DAW state from the route's list. */
export function trackCuesToState(rawCues) {
    const points = rawCues.map(toCuePoint).filter(Boolean);
    return cuePointsToState(points.sort((a, b) => a.start - b.start));
}

/**
 * The cues of one track as DAW state. Never rejects: a track without readable cues still
 * opens, `failed` says that they are missing.
 *
 * @param {{get: Function}} http  the axios client
 * @param {string|number} trackId  '' for a file outside the library
 */
export async function loadTrackCues(http, trackId) {
    if (!trackId) return { cues: trackCuesToState([]), failed: false };
    try {
        const url = `/api/track/${encodeURIComponent(trackId)}/cues`;
        const { data } = await http.get(url, { timeout: CUE_TIMEOUT_MS });
        if (!Array.isArray(data)) throw new Error('unexpected answer');
        return { cues: trackCuesToState(data), failed: false };
    } catch (err) {
        console.warn('[DjEditDaw] Cues unavailable, opening the track without them:', err.message);
        return { cues: trackCuesToState([]), failed: true };
    }
}

/**
 * Auto-Cue: a memory cue on the first downbeat and on every 16th bar after it, to the end of
 * the edit. Counts the downbeats of the tempo map, so tempo changes are followed; without a
 * map, even bars at `bpm`. A map without bar numbers (.rbep) starts on its first beat, like
 * the grid on screen (gridAnchorSec).
 *
 * @param {Object} state  DAW state
 * @returns {{ total: number, missing: Array }} marker count, and those not set yet
 */
export function autoCueMarkers(state) {
    const { tempoMap, bpm, gridOffsetSec = 0, regions, totalDuration, memoryCues } = state;
    const map = tempoMap?.length ? tempoMap : [{ positionMs: 0, bpm }];
    // Counted from the first entry: expandBeatGrid drops times before 0.
    const origin = map[0].positionMs / 1000;
    const shift = origin + gridOffsetSec;
    const end = timelineLength(regions) || totalDuration;
    const grid = map.map((b) => ({
        time: b.positionMs / 1000 - origin,
        bpm: b.bpm,
        beat: b.beat,
    }));
    const markers = expandBeatGrid(grid, end - shift)
        .filter((b) => b.beat === 1 && b.time + shift >= 0)
        .filter((_, bar) => bar % AUTO_CUE_BARS === 0)
        .map((b, i) => memoryCue(b.time + shift, `Bar ${i * AUTO_CUE_BARS + 1}`));
    return {
        total: markers.length,
        missing: markers.filter((m) => !hasMemoryCueAt(memoryCues, m.time)),
    };
}
