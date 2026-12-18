/**
 * useDawShortcuts — keyboard-shortcut binding for the DJ Edit DAW.
 *
 * Owns:
 *   • `shortcutsRef` — configurable combo strings, loaded from /api/settings
 *     (key `shortcuts`) on mount and on every Settings save, merged onto the
 *     defaults. Stored in a ref so the keydown listener closure always reads
 *     the latest bindings without needing to be re-registered.
 *   • The keydown / keyup listener wiring (window). What a key does is decided
 *     in `shortcutMatch.js` (pure, unit-tested).
 *
 * `active` is false while another view is on screen: the DAW stays mounted
 * (hidden) after its first visit, and its keys must not act there.
 *
 * Receives action handlers + special-case handlers (Shift slip-mode, hot-cue
 * 1..8) from `useDawKeyhandlers`.
 */
import { useEffect, useRef } from 'react';

import api from '../../api/api';
import { SETTINGS_SAVED_EVENT } from '../../utils/settingsEvents';
import { DEFAULT_SHORTCUTS, dawKeyDown, dawKeyUp, mergeShortcuts } from './shortcutMatch';

export default function useDawShortcuts({
    active = true,
    handlers,
    onShiftDown,
    onShiftUp,
    onHotcue,
}) {
    // Configurable keyboard shortcuts — loaded from /api/settings on mount.
    // Stored in a ref (not state) so the keydown handler closure always reads
    // the latest value without needing to be re-registered on every settings change.
    const shortcutsRef = useRef({ ...DEFAULT_SHORTCUTS });
    // True between the Shift keydown that turned slip mode on and its keyup.
    const slipRef = useRef(false);

    // Load configurable shortcuts from settings on mount, and again on every
    // Settings save: the DAW stays mounted after its first visit, so a binding
    // saved later otherwise only applied after an app reload.
    useEffect(() => {
        const apply = (saved) => {
            const merged = mergeShortcuts(saved);
            if (merged) shortcutsRef.current = merged;
        };
        api.get('/api/settings')
            .then((res) => apply(res.data?.shortcuts))
            .catch((err) => console.warn('[useDawShortcuts] settings load failed', err));
        const onSaved = (e) => apply(e.detail?.shortcuts);
        window.addEventListener(SETTINGS_SAVED_EVENT, onSaved);
        return () => window.removeEventListener(SETTINGS_SAVED_EVENT, onSaved);
    }, []);

    // KEYBOARD SHORTCUTS (EC8: capture all DAW-relevant keys)
    useEffect(() => {
        const handleKeyDown = (e) => {
            const hit = dawKeyDown(e, shortcutsRef.current, active);
            if (!hit) return;
            if (hit.action) {
                handlers[hit.action](e);
            } else if (hit.slip) {
                slipRef.current = true;
                onShiftDown();
            } else if (hit.hotcue) {
                onHotcue(hit.hotcue);
            }
        };

        const handleKeyUp = (e) => {
            if (!dawKeyUp(e, slipRef.current)) return;
            slipRef.current = false;
            onShiftUp();
        };

        window.addEventListener('keydown', handleKeyDown);
        window.addEventListener('keyup', handleKeyUp);
        return () => {
            window.removeEventListener('keydown', handleKeyDown);
            window.removeEventListener('keyup', handleKeyUp);
        };
    }, [active, handlers, onShiftDown, onShiftUp, onHotcue]);

    return { shortcutsRef };
}
