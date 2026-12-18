/**
 * shortcutMatch — pure key handling for the DJ Edit DAW shortcuts: combo
 * matching, the saved-binding merge, and what a keydown triggers.
 *
 * Combo format: ['Ctrl+']['Shift+']['Alt+']key, as SettingsShortcuts'
 * KeyCapture records it: a letter upper-case ('Ctrl+Z'), a named key as its
 * e.key ('ArrowLeft', 'Delete'), the space bar as 'Space' (its e.code).
 */

export const DEFAULT_SHORTCUTS = {
    play_pause: 'Space',
    jump_start: 'Home',
    jump_end: 'End',
    scrub_back: 'ArrowLeft',
    scrub_fwd: 'ArrowRight',
    split: 'Ctrl+E',
    delete: 'Delete',
    undo: 'Ctrl+Z',
    redo: 'Ctrl+Shift+Z',
    copy: 'Ctrl+C',
    paste: 'Ctrl+V',
    duplicate: 'Ctrl+D',
    save: 'Ctrl+S',
    open: 'Ctrl+O',
};

// Match order; the first match wins when two actions share a combo.
const ACTION_ORDER = [
    'play_pause',
    'jump_start',
    'jump_end',
    'scrub_back',
    'scrub_fwd',
    'split',
    'delete',
    'redo',
    'undo',
    'copy',
    'paste',
    'duplicate',
    'save',
    'open',
];

/**
 * Returns true if a KeyboardEvent matches a combo string.
 *
 * A letter arrives as e.key 'z' unless Shift is held, while the combo stores
 * 'Z', so single characters compare case-insensitively. Comparing them exactly
 * left every Ctrl+letter default (undo, split, copy, paste, duplicate, save,
 * open) dead; only Ctrl+Shift+Z fired.
 */
export function matches(e, combo) {
    if (!combo) return false;
    const parts = combo.split('+');
    const key = parts[parts.length - 1];
    const ctrl = parts.includes('Ctrl');
    const shift = parts.includes('Shift');
    const alt = parts.includes('Alt');
    if (e.ctrlKey !== ctrl || e.shiftKey !== shift || e.altKey !== alt) return false;
    if (e.code === key || e.key === key) return true;
    return (
        key.length === 1 &&
        typeof e.key === 'string' &&
        e.key.length === 1 &&
        e.key.toUpperCase() === key.toUpperCase()
    );
}

/** True while the user types into a field: shortcuts must not fire there. */
export function isTypingTarget(target) {
    if (!target) return false;
    if (target.isContentEditable) return true;
    return (
        typeof target.closest === 'function' && target.closest('input, select, textarea') !== null
    );
}

/**
 * The `shortcuts` settings value merged onto the defaults, or null when it is
 * not a bindings object (never saved, or a broken settings file).
 */
export function mergeShortcuts(saved) {
    if (!saved || typeof saved !== 'object' || Array.isArray(saved)) return null;
    return { ...DEFAULT_SHORTCUTS, ...saved };
}

/**
 * What a keydown does in the DAW: `{ action }` (a DEFAULT_SHORTCUTS name),
 * `{ slip: true }` (Shift down) or `{ hotcue: 1..8 }`; null leaves the key to
 * the page.
 *
 * `active` is false while another view is on screen. The DAW stays mounted,
 * hidden, after its first visit (main.jsx KEEP_ALIVE_VIEWS) and listens on
 * window, and every action calls preventDefault: without this gate Space,
 * Delete, 1-8 and the Ctrl shortcuts in the Library drove the hidden editor
 * (Ctrl+C copied nothing, Ctrl+S tried to save its project, Ctrl+O opened its
 * file picker).
 */
export function dawKeyDown(e, shortcuts, active) {
    if (!active || isTypingTarget(e.target)) return null;
    for (const action of ACTION_ORDER) {
        if (!matches(e, shortcuts[action])) continue;
        // Ctrl+Arrow never scrubs: it falls through to the other bindings.
        if (e.ctrlKey && (action === 'scrub_back' || action === 'scrub_fwd')) continue;
        return { action };
    }
    if (e.key === 'Shift') return { slip: true };
    const num = parseInt(e.key, 10);
    if (num >= 1 && num <= 8 && !e.ctrlKey && !e.altKey) return { hotcue: num };
    return null;
}

/**
 * What a keyup does: `{ slip: false }` when it releases the Shift that turned
 * slip mode on (`slipOn`), else null. Not gated on the active view: a Shift
 * held while the user leaves the editor must still end slip mode.
 */
export function dawKeyUp(e, slipOn) {
    return slipOn && e.key === 'Shift' ? { slip: false } : null;
}
