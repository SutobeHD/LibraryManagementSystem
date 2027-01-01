// Key matching of the Track-Editor page. Letters go by e.key and digits by e.code:
// a German keyboard swaps Y/Z, and Shift changes what a digit key types.

const ZOOM_KEYS = { '+': 1, '=': 1, '-': -1 };
const PAGE_KEYS = { PageUp: -1, PageDown: 1 };
const ARROWS = { ArrowLeft: -1, ArrowRight: 1 };
const LETTER_KEYS = { q: 'quantize', m: 'memory', i: 'loopIn', o: 'loopOut', l: 'loop' };
// Held down, these two go on.
const HISTORY_KEYS = { z: 'undo', y: 'redo' };

/**
 * keydown event -> action, or null for a key the page leaves alone.
 * `{ type: 'none' }` is a held key that must not act again (but not scroll either).
 */
export function editorKeyAction(e) {
    const letter = String(e.key).toLowerCase();
    if ((e.ctrlKey || e.metaKey) && !e.altKey && letter in HISTORY_KEYS) {
        if (e.shiftKey) return letter === 'z' ? { type: 'redo' } : null;
        return { type: HISTORY_KEYS[letter] };
    }
    // Alt+Left / Alt+Right, which would else leave the page in the browser.
    if (e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.key in ARROWS)
        return { type: 'gridShift', dir: ARROWS[e.key] };
    if (e.ctrlKey || e.metaKey || e.altKey) return null;
    if (e.code === 'Space') return { type: e.repeat ? 'none' : 'toggle' };
    if (e.key in ARROWS)
        return { type: 'step', dir: ARROWS[e.key], unit: e.shiftKey ? 'bar' : 'beat' };
    if (e.key in PAGE_KEYS) return { type: e.repeat ? 'none' : 'track', dir: PAGE_KEYS[e.key] };
    const digit = /^Digit([1-8])$/.exec(e.code || '');
    if (digit) {
        if (e.repeat) return { type: 'none' };
        return { type: e.shiftKey ? 'clear' : 'pad', slot: Number(digit[1]) - 1 };
    }
    if (e.key in ZOOM_KEYS) return { type: 'zoom', dir: ZOOM_KEYS[e.key] };
    if (e.key === 'Delete') return { type: e.repeat ? 'none' : 'remove' };
    if (e.key === 'F2') return { type: e.repeat ? 'none' : 'rename' };
    if (letter in LETTER_KEYS) return { type: e.repeat ? 'none' : LETTER_KEYS[letter] };
    return null;
}

const TEXT_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT']);

/**
 * Whether the focus belongs to something else: a text field, or an element outside
 * the page (a dialog or menu renders next to it). `root` is the page's element.
 */
export function focusIsElsewhere(focused, root, body) {
    if (!focused || focused === body) return false;
    if (TEXT_TAGS.has(focused.tagName) || focused.isContentEditable) return true;
    if (root?.contains(focused)) return false;
    // The nav tab that opened the page keeps the focus: not a dialog, not a menu.
    return !!focused.closest?.('[role="menu"], [role="dialog"], .fixed');
}

// Without a grid the arrows still move, in fixed steps (s).
const FREE_STEP = { beat: 0.01, bar: 1 };
// A beat this close (s) counts as "here"; wider while playing, or Left would only
// ever return to the beat that just passed.
const HERE_PARKED = 0.01;
const HERE_PLAYING = 0.15;

/** Time one beat / bar away from `time`; `beats` come from computeBeats. */
export function stepTime({ time, dir, unit, beats, duration, playing = false }) {
    const clamp = (t) => Math.min(Math.max(0, t), duration || Infinity);
    if (!beats?.length) return clamp(time + dir * FREE_STEP[unit]);
    const stops = unit === 'bar' ? beats.filter((b) => b.isDownbeat) : beats;
    if (dir > 0) {
        const next = stops.find((b) => b.time > time + HERE_PARKED);
        return clamp(next ? next.time : time);
    }
    const here = playing ? HERE_PLAYING : HERE_PARKED;
    const prev = stops.findLast((b) => b.time < time - here);
    return clamp(prev ? prev.time : 0);
}
