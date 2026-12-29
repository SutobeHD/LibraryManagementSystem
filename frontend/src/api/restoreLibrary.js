/**
 * restoreLibrary — put a restarted backend back into the UI's library mode and XML file.
 *
 * Resolves to false when that failed: a request refused before must then not be resent,
 * because the backend may have another library open. A failed load or switch is an HTTP 200
 * with status "error".
 *
 * `api` comes in as a parameter, so the rule is testable without React.
 */

import { XML_IMPORT_TIMEOUT_MS } from '../config/constants';
import { libraryErrorText } from '../utils/xmlLibrary';

const RESTORABLE_MODES = ['live', 'xml'];
const NO_CAUSE = 'unknown error';
const SLOW = { timeout: XML_IMPORT_TIMEOUT_MS }; // a big rekordbox.xml takes half a minute

let running = 0;
let started = 0;
let shownReplaced = 0; // `replaced` as the page last saw it
let replacedBefore = 0; // what earlier backend processes counted

/**
 * The status as the page gets it. `replaced` counts the imports of one backend process and
 * starts again at 0 after a restart; the page would take that for another library and drop
 * the track in the player. Here it goes on from the last number the page saw.
 */
export function withPageCount(status) {
    shownReplaced = replacedBefore + (status.replaced ?? 0);
    return { ...status, replaced: shownReplaced };
}

/**
 * Call before asking for the library status. The returned function says whether the answer
 * may go to the page: not when a restore ran since, because the fresh backend may have
 * spoken of another mode or file, and the views would drop what they hold.
 */
export function watchLibraryRestore() {
    const before = running ? -1 : started;
    return () => started === before;
}

async function postChecked(api, url, body, accepts = () => false) {
    const res = await api.post(url, body, SLOW);
    if (res.data?.status !== 'success' && !accepts(res.data)) {
        throw new Error(libraryErrorText(res, NO_CAUSE));
    }
}

/**
 * @param {object} api axios instance
 * @param {object} ui
 * @param {string} ui.mode library mode of the UI
 * @param {string} [ui.path] file of the UI's library
 * @param {boolean} [ui.wasOpen] a library was open before the restart. If none was, an XML
 *   file that is still missing is the same state as before, not a failure.
 * @param {(cause: string) => void} [ui.onError] gets the reason of a failure
 */
export async function restoreLibrary(api, { mode, path, wasOpen = true, onError }) {
    if (!RESTORABLE_MODES.includes(mode)) return true;
    const xmlPath = mode === 'xml' ? path : null;
    running += 1;
    started += 1;
    try {
        const res = await api.get('/api/library/status');
        replacedBefore = shownReplaced - (res.data?.replaced ?? 0);
        if (res.data?.mode !== mode) {
            // Without `load: false` the switch reads the default XML file first, for nothing.
            await postChecked(api, '/api/library/mode', { mode, load: !xmlPath });
        }
        if (xmlPath) {
            const stillMissing = (data) => !wasOpen && data?.reason === 'missing';
            await postChecked(api, '/api/library/load', { path: xmlPath }, stillMissing);
        }
        return true;
    } catch (err) {
        console.error('[restoreLibrary] library reload after restart failed', err);
        onError?.(libraryErrorText(err, NO_CAUSE));
        return false;
    } finally {
        running -= 1;
    }
}
