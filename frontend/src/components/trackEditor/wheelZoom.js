// Ctrl+wheel on the main wave, pure.

// A mouse wheel sends 100 px a notch, less on a scaled display (33 at 300 %); a touchpad
// pinch many events of a few px each.
const NOTCH_PX = 30;

/**
 * One wheel event: `sum` is what earlier small ones have left. Answers `{ dir, sum }`,
 * `dir` 1 (in), -1 (out) or 0 while a touchpad has not moved far enough.
 */
export function wheelNotch(sum, { deltaY, deltaMode = 0 }) {
    // Lines or pages: only a real wheel counts in those.
    if (deltaMode && deltaY) return { dir: deltaY < 0 ? 1 : -1, sum: 0 };
    const total = sum * deltaY < 0 ? deltaY : sum + deltaY;
    if (Math.abs(total) < NOTCH_PX) return { dir: 0, sum: total };
    return { dir: total < 0 ? 1 : -1, sum: 0 };
}

/** The zoom one step (`dir` -1 / 1) from `zoom`, the same one at either end. */
export const zoomStep = (steps, zoom, dir) => steps[steps.indexOf(zoom) + dir] ?? zoom;

/** Scroll position that keeps `time` (s) at `x` px from the left edge of the view. */
export const anchorScroll = ({ time, x }, duration, scrollWidth) =>
    duration > 0 ? Math.max(0, (time / duration) * scrollWidth - x) : 0;
