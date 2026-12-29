/**
 * Mini-player decisions without the DOM (components/Player.jsx).
 *
 * The browser queues `play` and `pause`, so an event can describe a moment that is already
 * over: always judge it by what the <audio> element says now.
 */
import { isSameSelection } from './trackRefresh.js';

/**
 * Does this `pause` mean that the user (media key, headset, system) paused the track?
 * `switching` is true while the element has a new source that was not started yet.
 */
export const pauseCounts = (audio, switching) =>
    Boolean(audio) &&
    audio.paused && // else: the new track, or the next click, already plays
    !audio.ended && // onEnded does it
    !audio.error && // onError does it
    !switching;

/** Does this `play` mean that the element plays? A source that failed only looks like it. */
export const playCounts = (audio) => Boolean(audio) && !audio.paused && !audio.error;

// The player is not mounted while the editor or the ranking is open.
let lastState = null;

/** Keeps `{ track, playing, time }` for the next time the player is mounted. */
export const rememberPlayer = (state) => {
    lastState = state;
};

/** The remembered state if `track` is still the same selection, else null (a new pick plays). */
export const recallPlayer = (track) =>
    track && lastState?.track && isSameSelection(track, lastState.track) ? lastState : null;
