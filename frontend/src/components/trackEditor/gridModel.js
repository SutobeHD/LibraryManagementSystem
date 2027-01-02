// Beatgrid edits of the Track-Editor page, pure. Beats are those of `/api/track-edits`:
// `{ time_ms, bpm_x100, beat }`, by time. Every edit answers `{ items }` or `{ error }`; an
// edit that changes nothing answers the list it got. Times are always computed from one
// anchor, never added up. The limits are those of app/track_edits/model.py: a grid made
// here is never refused.

import { lastPosition } from './cueModel.js';

const BEATS_PER_BAR = 4;
const MAX_BEATS = 100_000;
const MIN_BPM_X100 = 1000;
const MAX_BPM_X100 = 65_535;
// Milliseconds per beat at a tempo of 0.01 BPM.
const MS_X100 = 6_000_000;

export const SEVERAL_TEMPOS = 'This track has more than one tempo';
const NO_GRID = 'This track has no beatgrid';
const BAD_BPM = 'The BPM must be between 10 and 655.35';

export const formatBpm = (bpmX100) => (bpmX100 / 100).toFixed(2);

/** "128.03" or "128,03" -> 12803, null for anything else. */
export function parseBpm(text) {
    const hit = /^(\d{1,3})(?:[.,](\d*))?$/.exec(String(text).trim());
    // `e2` and not `* 100`: 1.005 * 100 is below 100.5.
    return hit ? Math.round(Number(`${hit[1]}.${hit[2] || 0}e2`)) : null;
}

const FIELDS = ['time_ms', 'bpm_x100', 'beat'];

export function sameGrid(a, b) {
    if (a === b) return true;
    if (!a || !b || a.length !== b.length) return false;
    return a.every((beat, i) => FIELDS.every((f) => beat[f] === b[i][f]));
}

/** Short form for the browser's storage, which holds 5 MB for the whole app. */
export const packGrid = (beats) => beats.flatMap((b) => FIELDS.map((f) => b[f]));

export function unpackGrid(packed) {
    if (!packed.every(Number.isInteger) || packed.length % FIELDS.length)
        throw new Error('no beatgrid');
    return Array.from({ length: packed.length / FIELDS.length }, (_, i) =>
        Object.fromEntries(FIELDS.map((f, k) => [f, packed[i * FIELDS.length + k]]))
    );
}

/**
 * Last position (ms) a beat may have. `decodedS` is the length of the sound, which the
 * library's own (`durationS`, whole seconds) may miss or not know (0).
 */
export function gridEnd(durationS, decodedS) {
    if (!(decodedS > 0)) return durationS > 0 ? Math.round(durationS * 1000) : 0;
    return Math.min(Math.ceil(decodedS * 1000) - 1, lastPosition(durationS));
}

/** The one tempo (x100) of the grid; null without a grid or with several tempos. */
export function tempoOf(beats) {
    const tempo = beats?.[0]?.bpm_x100;
    return tempo && beats.every((b) => b.bpm_x100 === tempo) ? tempo : null;
}

/** Index of the last beat at or before `ms`, -1 before the first. */
function beatBefore(beats, ms) {
    let low = 0;
    let high = beats.length;
    while (low < high) {
        const mid = (low + high) >> 1;
        if (beats[mid].time_ms <= ms) low = mid + 1;
        else high = mid;
    }
    return low - 1;
}

/** Tempo (x100) at `ms`, 0 without a grid. */
export const bpmAt = (beats, ms) =>
    beats?.length ? beats[Math.max(0, beatBefore(beats, ms))].bpm_x100 : 0;

const isSound = (b) =>
    b.bpm_x100 > 0 &&
    b.bpm_x100 <= MAX_BPM_X100 &&
    b.beat >= 1 &&
    b.beat <= BEATS_PER_BAR &&
    b.time_ms >= 0;

const stepOf = (beat) => MS_X100 / beat.bpm_x100;

/** How far `y` is from one step behind `x`. */
const missOf = (x, y) => Math.abs(y.time_ms - x.time_ms - stepOf(x));

/** Whether `beats` holds a whole bar in even steps from entry `from` on: no stray beats. */
function hasBar(beats, from) {
    let run = 1;
    for (let i = from + 1; i < beats.length && run < BEATS_PER_BAR; i++) {
        const step = stepOf(beats[i - 1]);
        const off = Math.abs(beats[i].time_ms - beats[i - 1].time_ms - step);
        run = off <= step / 2 ? run + 1 : 1;
    }
    return run >= BEATS_PER_BAR;
}

/** How far `rival` and `b` are from one step before the first of `next` that fits one of them. */
function offsFromNext(rival, b, next) {
    const all = next.map((n) => [rival, b].map((x) => Math.abs(n.time_ms - x.time_ms - stepOf(b))));
    return all.find((offs) => Math.min(...offs) <= stepOf(b) / 2);
}

/**
 * Whether `next` goes on from `last`, the last beat kept, and not from `b`, which goes back
 * behind it: then `b` is the stray. Unless `b` follows the beat `before` both more closely
 * (1 ms: stored times are rounded).
 */
function goesOn(last, b, next, before) {
    const miss = missOf(last, next);
    if (miss > stepOf(last) / 2 || missOf(b, next) <= stepOf(b) / 2) return false;
    return !before || miss + 1 < missOf(before, b);
}

/**
 * Rekordbox may store beats the server only takes unchanged: they stay out of an edit. Where
 * the time goes back, either the new beat or those it goes back behind are strays. A whole
 * bar among those is a grid, and the new beat starts a second one. Where the beat after the
 * new one goes on from those, they stay as well. Else the beat closer to where its neighbour
 * puts it stays: the beat before them, or one of the next two at the start and where neither
 * fits the beat before (a hole, a beat with a wrong time).
 */
function sound(beats) {
    const good = beats.filter(isSound);
    const out = [];
    for (const [i, b] of good.entries()) {
        const at = beatBefore(out, b.time_ms - 1) + 1;
        const rival = out[at];
        if (rival) {
            if (hasBar(out, at)) continue;
            const before = out[at - 1];
            const next = good[i + 1];
            if (next && goesOn(out.at(-1), b, next, before)) continue;
            let offs = before && [rival, b].map((x) => missOf(before, x));
            if (!offs || Math.min(...offs) > stepOf(b) / 2) {
                offs = offsFromNext(rival, b, good.slice(i + 1, i + 3));
            }
            // 1 ms: stored times are rounded.
            if (!offs || offs[0] <= offs[1] + 1 || offs[1] > stepOf(b) / 2) continue;
            out.length = at;
        }
        out.push(b);
    }
    return out.length === beats.length ? beats : out;
}

/** Beats the wave shows from entry `i` up to the next one: it fills gaps (beatGrid.js). */
function shownFrom(beats, i) {
    const next = beats[i + 1];
    if (!next) return Infinity;
    return Math.max(1, Math.ceil((next.time_ms - beats[i].time_ms) / stepOf(beats[i]) - 0.5));
}

/** The shown beat next to `ms`: `{ index, k, ms }`, `k` beats behind entry `index`. */
function nearest(beats, ms) {
    const index = Math.max(0, beatBefore(beats, ms));
    const { time_ms } = beats[index];
    const step = stepOf(beats[index]);
    const k = Math.min(Math.max(0, Math.round((ms - time_ms) / step)), shownFrom(beats, index) - 1);
    const at = time_ms + k * step;
    const next = beats[index + 1];
    return next && next.time_ms - ms < Math.abs(ms - at)
        ? { index: index + 1, k: 0, ms: next.time_ms }
        : { index, k, ms: at };
}

/** `n` beats behind beat number `beat`; `n` may be negative. */
const countOn = (beat, n) =>
    ((((beat - 1 + n) % BEATS_PER_BAR) + BEATS_PER_BAR) % BEATS_PER_BAR) + 1;

// Moved grid -> the one it was made from and how far it is from there. A beat pushed out
// of the track comes back with the way back, over any number of moves. `counted`: its beats
// have new numbers, so the server no longer takes those outside of the track.
const origins = new WeakMap();

/** Moves all beats by `ms`; those outside of 0 and `endMs` are left out. */
export function shiftGrid(beats, ms, endMs) {
    const { full, by, counted } = origins.get(beats) || { full: beats, by: 0 };
    const total = by + Math.round(ms);
    if (total === by) return { items: beats };
    if (!total && !counted) return { items: full };
    const items = sound(full)
        .map((b) => ({ ...b, time_ms: b.time_ms + total }))
        .filter((b) => b.time_ms >= 0 && b.time_ms <= endMs);
    if (!items.length) return { items: beats };
    origins.set(items, { full, by: total, counted });
    return { items };
}

/** The beat next to `ms` moves there and takes all others with it. */
export function gridToPosition(beats, ms, endMs) {
    const list = sound(beats);
    if (!list.length) return { error: NO_GRID };
    return shiftGrid(beats, ms - nearest(list, ms).ms, endMs);
}

/** The beat next to `ms` becomes the 1, all others up to `endMs` count from there. */
export function firstBeatAt(beats, ms, endMs) {
    const list = sound(beats);
    if (!list.length) return { error: NO_GRID };
    const { index, k } = nearest(list, ms);
    // A moved grid: count on the one it was made from, so that the beats pushed out of the
    // track get their number as well and still come back.
    const origin = origins.get(beats);
    const all = origin ? sound(origin.full) : list;
    const by = origin?.by ?? 0;
    const skip = all.findIndex((b) => b.time_ms + by === list[0].time_ms);
    const places = [0];
    for (let i = 0; i < all.length - 1; i++) places.push(places[i] + shownFrom(all, i));
    const one = places[skip + index] + k;
    const full = all.map((b, i) => ({ ...b, beat: countOn(1, places[i] - one) }));
    const renumbered = list.map((b, i) => ({ ...b, beat: full[skip + i].beat }));
    if (sameGrid(renumbered, beats)) return { items: beats };
    const items = renumbered.filter((b) => b.time_ms <= endMs);
    if (!items.length) return { items: beats };
    if (origin || items.length < list.length) origins.set(items, { full, by, counted: true });
    return { items };
}

/** An even grid through the whole track with beat number `beat` at `ms`. */
function evenGrid(bpmX100, ms, beat, endMs) {
    if (!(bpmX100 >= MIN_BPM_X100 && bpmX100 <= MAX_BPM_X100)) return { error: BAD_BPM };
    const step = MS_X100 / bpmX100;
    const from = -Math.floor(ms / step);
    const count = Math.floor((endMs - ms) / step) - from + 1;
    if (count > MAX_BEATS) return { error: 'This track is too long for a grid of this BPM' };
    if (!(count > 0)) return { error: 'The length of this track is not known yet' };
    const items = Array.from({ length: count }, (_, i) => ({
        // `+ 0`: no negative zero.
        time_ms: Math.round(ms + (from + i) * step) + 0,
        bpm_x100: bpmX100,
        beat: countOn(beat, from + i),
    }));
    return { items };
}

/** Another tempo for a grid of one tempo; the beat next to `ms` stays where it is. */
export function setGridBpm(beats, bpmX100, ms, endMs) {
    const tempo = tempoOf(beats);
    if (!beats.length) return { error: NO_GRID };
    if (!tempo) return { error: SEVERAL_TEMPOS };
    if (bpmX100 === tempo) return { items: beats };
    const list = sound(beats);
    if (!list.length) return { error: NO_GRID };
    const anchor = nearest(list, ms);
    const beat = countOn(list[anchor.index].beat, anchor.k);
    return evenGrid(bpmX100, anchor.ms, beat, endMs);
}

/** Twice or half (`factor` 2 / 0.5) the tempo. */
export function scaleGridBpm(beats, factor, ms, endMs) {
    return setGridBpm(beats, Math.round((tempoOf(beats) ?? 0) * factor), ms, endMs);
}

/** A grid for a track without one: the 1 at `ms`. */
export const newGrid = (bpmX100, ms, endMs) => evenGrid(bpmX100, Math.round(ms), 1, endMs);
