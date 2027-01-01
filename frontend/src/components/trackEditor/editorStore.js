import { BACKEND_RESTARTED_EVENT } from '../../api/backendRestart';
import { cueEditClient } from '../../api/trackEdits';
import { TRACK_EDITOR_RETRY_MS } from '../../config/constants';
import { registerCloseFlush } from '../../utils/closeFlush';
import { log } from '../../utils/log';
import { createHistory } from './history';
import { createSaveQueue } from './saveQueue';

// The one save queue and the one undo history of the app: they outlive a track change and
// a page that is taken down, so nothing has to wait for an answer.

const troubleListeners = new Set();

export const editHistory = createHistory();
export const historyKey = (library, trackId) => `${library}|${trackId}`;

export const saveQueue = createSaveQueue({
    client: cueEditClient,
    storage: window.localStorage,
    // Called as methods of `clock`, which the browser's own timers refuse.
    clock: {
        now: () => Date.now(),
        setTimeout: (fn, ms) => window.setTimeout(fn, ms),
        clearTimeout: (id) => window.clearTimeout(id),
    },
    retryMs: TRACK_EDITOR_RETRY_MS,
    log: (text, err) => log.warn(`[TrackEditor] ${text}`, err ?? ''),
    onReplaced: (library, trackId) => editHistory.clear(historyKey(library, trackId)),
    onTrouble: (entry) => troubleListeners.forEach((fn) => fn(entry)),
});

/** `fn(entry)` for an edit that needs the user; returns the function that stops it. */
export function onEditTrouble(fn) {
    troubleListeners.add(fn);
    return () => troubleListeners.delete(fn);
}

window.addEventListener(BACKEND_RESTARTED_EVENT, () => saveQueue.kick());
registerCloseFlush(() => saveQueue.flush());
