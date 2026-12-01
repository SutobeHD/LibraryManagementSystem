/**
 * shortcutMatch — pure key-combo matching for the DJ Edit DAW shortcuts.
 *
 * Combo format: ['Ctrl+']['Shift+']['Alt+']key, as SettingsShortcuts'
 * KeyCapture records it: a letter upper-case ('Ctrl+Z'), a named key as its
 * e.key ('ArrowLeft', 'Delete'), the space bar as 'Space' (its e.code).
 */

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
