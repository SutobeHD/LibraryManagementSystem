/**
 * Level of detail (LOD) of the timeline waveform, picked from the frame time.
 *
 * Level 1 is the finest. A late frame makes the waveform one level coarser,
 * GOOD_FRAMES_TO_REFINE good frames in between make it one level finer.
 */

export const MIN_LOD = 1;
export const MAX_LOD = 4;
/** Longer than this = the frame came late. */
export const LATE_FRAME_MS = 22;
/** Shorter than this = good. Has to include 60 Hz (16.7 ms). */
export const GOOD_FRAME_MS = 18;
/** Longer than this = a pause (window hidden, dialog open), not a slow frame. */
export const PAUSE_MS = 250;
export const GOOD_FRAMES_TO_REFINE = 60;

/**
 * @param {number} level       current level
 * @param {number} goodFrames  good frames counted so far
 * @param {number} frameMs     time since the previous frame
 * @returns {{level: number, goodFrames: number, rebuild: boolean}}
 *          `rebuild` is true only when the level changed
 */
export function lodStep(level, goodFrames, frameMs) {
    let next = level;
    let good = goodFrames;
    if (frameMs > PAUSE_MS) return { level, goodFrames, rebuild: false };
    if (frameMs > LATE_FRAME_MS) {
        good = 0;
        next = Math.min(MAX_LOD, level + 1);
    } else if (frameMs < GOOD_FRAME_MS) {
        good += 1;
        if (good >= GOOD_FRAMES_TO_REFINE) {
            good = 0;
            next = Math.max(MIN_LOD, level - 1);
        }
    }
    return { level: next, goodFrames: good, rebuild: next !== level };
}
