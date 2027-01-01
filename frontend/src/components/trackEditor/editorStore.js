import { BACKEND_RESTARTED_EVENT } from '../../api/backendRestart';
import { cueEditClient, gridEditClient } from '../../api/trackEdits';
import { TRACK_EDITOR_RETRY_MS } from '../../config/constants';
import { registerCloseFlush } from '../../utils/closeFlush';
import { log } from '../../utils/log';
import { packGrid, sameGrid, unpackGrid } from './gridModel.js';
import { createHistory } from './history';
import { createSaveQueue } from './saveQueue';

// The save queues (one per part) and the one undo history of the app: they outlive a track change and
// a page that is taken down, so nothing has to wait for an answer.

const troubleListeners = new Set();

export const editHistory = createHistory();
export const historyKey = (library, trackId) => `${library}|${trackId}`;

// Called as methods of `clock`, which the browser's own timers refuse.
const clock = {
    now: () => Date.now(),
    setTimeout: (fn, ms) => window.setTimeout(fn, ms),
    clearTimeout: (id) => window.clearTimeout(id),
};

const queueOf = (part, options) =>
    createSaveQueue({
        storage: window.localStorage,
        clock,
        retryMs: TRACK_EDITOR_RETRY_MS,
        log: (text, err) => log.warn(`[TrackEditor] ${text}`, err ?? ''),
        onReplaced: (library, trackId) => editHistory.clear(historyKey(library, trackId), part),
        onTrouble: (entry) => troubleListeners.forEach((fn) => fn(entry, part)),
        ...options,
    });

export const saveQueue = queueOf('cues', { client: cueEditClient });
export const gridQueue = queueOf('grid', {
    client: gridEditClient,
    same: sameGrid,
    merge: null,
    prefix: 'lms.trackEdits.gridPending|',
    what: 'beatgrid edit',
    pack: packGrid,
    unpack: unpackGrid,
});
export const editQueues = [saveQueue, gridQueue];

/** `fn(entry, part)` for an edit that needs the user; returns the function that stops it. */
export function onEditTrouble(fn) {
    troubleListeners.add(fn);
    return () => troubleListeners.delete(fn);
}

window.addEventListener(BACKEND_RESTARTED_EVENT, () => editQueues.forEach((q) => q.kick()));
registerCloseFlush(() => Promise.all(editQueues.map((q) => q.flush())));
