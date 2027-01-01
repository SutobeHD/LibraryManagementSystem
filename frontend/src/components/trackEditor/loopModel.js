// Loop and beat arithmetic of the Track-Editor page, pure. Times in seconds; `beats` come
// from computeBeats (by time). A loop is `{ in, out, on }`, `out` null until it is set.

export const BEAT_LOOP_LENGTHS = [0.5, 1, 2, 4, 8, 16, 32];
export const BEAT_LOOP_DEFAULT = 16;
export const NO_LOOP = { in: null, out: null, on: false };

// The engine jumps back once the playhead is past Out: at the very end it never is.
const END_MARGIN_S = 0.05;
const MS = 1000;
const wholeMs = (time) => Math.round(time * MS) / MS;

/** Index of the last beat at or before `time`, -1 before the first. */
function beatBefore(beats, time) {
    let low = 0;
    let high = beats.length;
    while (low < high) {
        const mid = (low + high) >> 1;
        if (beats[mid].time <= time) low = mid + 1;
        else high = mid;
    }
    return low - 1;
}

/** Time of the beat next to `time`; `time` itself without a grid. */
export function nearestBeat(beats, time) {
    if (!beats?.length) return time;
    const at = beatBefore(beats, time);
    const before = beats[Math.max(0, at)].time;
    const after = beats[Math.min(beats.length - 1, at + 1)].time;
    return time - before <= after - time ? before : after;
}

// Start of the beat interval a position is counted in: past both ends of the grid the
// first and the last interval go on.
const intervalAt = (beats, index) => Math.max(0, Math.min(beats.length - 2, index));

/** Position of `time` in beats, fractions included. Needs two beats. */
export function beatPosition(beats, time) {
    const i = intervalAt(beats, beatBefore(beats, time));
    return i + (time - beats[i].time) / (beats[i + 1].time - beats[i].time);
}

/** Time of a position in beats. */
export function timeAtBeat(beats, position) {
    const i = intervalAt(beats, Math.floor(position));
    return beats[i].time + (position - i) * (beats[i + 1].time - beats[i].time);
}

/** Beat loops need a tempo, so two beats. */
export const hasTempo = (beats) => (beats?.length ?? 0) > 1;

const FULL = 'This loop would end behind the track';

/** Loop of `length` beats from `start`, switched on: `{ loop }` or `{ error }`. */
export function beatLoop(beats, start, length, duration) {
    if (!hasTempo(beats)) return { error: 'Beat loops need a beatgrid' };
    const out = wholeMs(timeAtBeat(beats, beatPosition(beats, start) + length));
    if (duration && out > duration) return { error: FULL };
    return { loop: { in: wholeMs(start), out, on: true } };
}

/** Length of a loop in beats, to 1/100; null without a loop or a tempo. */
export function loopBeats(beats, loop) {
    if (loop.in === null || loop.out === null || !hasTempo(beats)) return null;
    const length = beatPosition(beats, loop.out) - beatPosition(beats, loop.in);
    return Math.round(length * 100) / 100;
}

/** Next length one step (`dir` -1 / 1) from `length`, which may be one between two steps. */
export function stepLength(length, dir) {
    const steps = BEAT_LOOP_LENGTHS;
    return dir > 0
        ? (steps.find((s) => s >= length * 2 - 0.01) ?? steps.at(-1))
        : (steps.findLast((s) => s <= length / 2 + 0.01) ?? steps[0]);
}

/** Half or twice (`dir` -1 / 1) the loop with In fixed: `{ loop, length }` or `{ error }`. */
export function resizeLoop(beats, loop, dir, duration) {
    const now = loopBeats(beats, loop);
    if (now === null) return { error: 'Beat loops need a beatgrid' };
    const length = Math.min(32, Math.max(0.5, dir > 0 ? now * 2 : now / 2));
    // Past the longest or the shortest one already: "twice" must not make it shorter.
    if (dir > 0 ? length <= now : length >= now) return { loop, length: now };
    const { loop: next, error } = beatLoop(beats, loop.in, length, duration);
    return error ? { error } : { loop: { ...next, on: loop.on }, length };
}

const msBetween = (from, to) => Math.round(to * MS) - Math.round(from * MS);

/**
 * Where the dragged edge of a stored loop goes for the pointer at `time`: with a grid the
 * nearest beat on its side of the `other` edge, with `free` or without a grid any time at
 * least 1 ms away from it. `start` is where the edge was: it stays there when nothing fits.
 */
export function loopEdgeAt(beats, { edge, start, other }, time, { free, duration }) {
    const isOut = edge === 'out';
    const fits = (t) =>
        t >= 0 && t <= duration && (isOut ? msBetween(other, t) : msBetween(t, other)) >= 1;
    if (!free && beats?.length) {
        const allowed = beats.filter((b) => fits(b.time));
        return allowed.length ? nearestBeat(allowed, time) : start;
    }
    const at = isOut
        ? Math.min(Math.max(time, other + 1 / MS), duration)
        : Math.max(Math.min(time, other - 1 / MS), 0);
    return fits(at) ? at : start;
}

/** In at `time`. An Out that is not after it is dropped, and the loop switched off. */
export function setLoopIn(loop, time) {
    const at = wholeMs(time);
    return loop.out !== null && loop.out > at
        ? { loop: { ...loop, in: at } }
        : { loop: { in: at, out: null, on: false } };
}

/** Out at `time`: `{ loop }`, switched on, or `{ error }`. */
export function setLoopOut(loop, time) {
    if (loop.in === null) return { error: 'Set the loop start first (I)' };
    const at = wholeMs(time);
    if (at <= loop.in) return { error: 'The loop end must be after its start' };
    return { loop: { ...loop, out: at, on: true } };
}

/** A jump to `time` leaves the running loop. */
export const leavesLoop = (loop, time) =>
    loop.on && loop.out !== null && (time < loop.in - 1 / MS || time >= loop.out);

/** Out for the engine, which has to see the playhead pass it. */
export const engineOut = (loop, duration) =>
    duration ? Math.min(loop.out, duration - END_MARGIN_S) : loop.out;

/** Where a new point goes: with `quantize` onto the beat next to `time`. */
export const pointAt = (beats, time, quantize) => (quantize ? nearestBeat(beats, time) : time);

/** `{ in_ms, out_ms }` of a cue set now: the loop that is on, else the point at `time`. */
export const newCuePosition = (loop, time) =>
    loop.on && loop.out !== null
        ? { in_ms: Math.round(loop.in * MS), out_ms: Math.round(loop.out * MS) }
        : { in_ms: Math.round(time * MS), out_ms: null };
