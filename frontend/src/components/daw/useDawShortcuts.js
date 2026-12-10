/**
 * useDawShortcuts — keyboard-shortcut binding for the DJ Edit DAW.
 *
 * Owns:
 *   • `shortcutsRef` — configurable combo strings, loaded once from
 *     /api/settings (key `shortcuts`) on mount and merged onto the defaults.
 *     Stored in a ref so the keydown listener closure always reads the
 *     latest bindings without needing to be re-registered.
 *   • The keydown / keyup listener wiring (window). Combo matching lives in
 *     `shortcutMatch.js` (pure, unit-tested).
 *
 * Receives action handlers + special-case handlers (Shift slip-mode, hot-cue
 * 1..8) from `useDawKeyhandlers`.
 */
import { useEffect, useRef } from 'react';

import api from '../../api/api';
import { SETTINGS_SAVED_EVENT } from '../../utils/settingsEvents';
import { isTypingTarget, matches } from './shortcutMatch';

const DEFAULT_SHORTCUTS = {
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

export default function useDawShortcuts({ handlers, onShiftDown, onShiftUp, onHotcue }) {
    // Configurable keyboard shortcuts — loaded from /api/settings on mount.
    // Stored in a ref (not state) so the keydown handler closure always reads
    // the latest value without needing to be re-registered on every settings change.
    const shortcutsRef = useRef({ ...DEFAULT_SHORTCUTS });

    // Load configurable shortcuts from settings on mount, and again on every
    // Settings save: the DAW stays mounted after its first visit, so a binding
    // saved later otherwise only applied after an app reload.
    useEffect(() => {
        const apply = (saved) => {
            if (saved && typeof saved === 'object') {
                shortcutsRef.current = { ...DEFAULT_SHORTCUTS, ...saved };
            }
        };
        api.get('/api/settings')
            .then((res) => apply(res.data?.shortcuts))
            .catch((err) => console.warn('[useDawShortcuts] settings load failed', err));
        const onSaved = (e) => apply(e.detail?.shortcuts);
        window.addEventListener(SETTINGS_SAVED_EVENT, onSaved);
        return () => window.removeEventListener(SETTINGS_SAVED_EVENT, onSaved);
    }, []);

    // KEYBOARD SHORTCUTS (EC8: capture all DAW-relevant keys)
    // Uses shortcutsRef for configurable bindings; ref lookup is always current
    // even though this effect only re-registers when action handlers change.
    useEffect(() => {
        const sc = () => shortcutsRef.current; // alias for brevity

        const handleKeyDown = (e) => {
            if (isTypingTarget(e.target)) return;

            // Play / Pause
            if (matches(e, sc().play_pause)) {
                handlers.play_pause(e);
                return;
            }

            // Jump to Start / End
            if (matches(e, sc().jump_start)) {
                handlers.jump_start(e);
                return;
            }
            if (matches(e, sc().jump_end)) {
                handlers.jump_end(e);
                return;
            }

            // Scrub Back / Forward (handler short-circuits when Ctrl is held)
            if (matches(e, sc().scrub_back) && !e.ctrlKey) {
                handlers.scrub_back(e);
                return;
            }
            if (matches(e, sc().scrub_fwd) && !e.ctrlKey) {
                handlers.scrub_fwd(e);
                return;
            }

            // Split / Ripple Delete
            if (matches(e, sc().split)) {
                handlers.split(e);
                return;
            }
            if (matches(e, sc().delete)) {
                handlers.delete(e);
                return;
            }

            // Undo (must check redo first — redo has Shift modifier)
            if (matches(e, sc().redo)) {
                handlers.redo(e);
                return;
            }
            if (matches(e, sc().undo)) {
                handlers.undo(e);
                return;
            }

            // Copy / Paste / Duplicate
            if (matches(e, sc().copy)) {
                handlers.copy(e);
                return;
            }
            if (matches(e, sc().paste)) {
                handlers.paste(e);
                return;
            }
            if (matches(e, sc().duplicate)) {
                handlers.duplicate(e);
                return;
            }

            // Save / Open
            if (matches(e, sc().save)) {
                handlers.save(e);
                return;
            }
            if (matches(e, sc().open)) {
                handlers.open(e);
                return;
            }

            // Shift (held) — Slip mode
            if (e.key === 'Shift') {
                onShiftDown();
                return;
            }

            // 1–8 — Hot cue jump
            const num = parseInt(e.key);
            if (num >= 1 && num <= 8 && !e.ctrlKey && !e.altKey) {
                onHotcue(num);
                return;
            }
        };

        const handleKeyUp = (e) => {
            if (e.key === 'Shift') {
                onShiftUp();
            }
        };

        window.addEventListener('keydown', handleKeyDown);
        window.addEventListener('keyup', handleKeyUp);
        return () => {
            window.removeEventListener('keydown', handleKeyDown);
            window.removeEventListener('keyup', handleKeyUp);
        };
    }, [handlers, onShiftDown, onShiftUp, onHotcue]);

    return { shortcutsRef };
}
