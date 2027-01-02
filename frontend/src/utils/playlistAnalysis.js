/**
 * "Analysieren..." in the playlist tree: analyses every track of a playlist with one
 * `POST /api/library/analyze-batch`.
 *
 * A track takes about a minute. The run lives here and not in `PlaylistBrowser.jsx`, so it
 * goes on while another page is open; the view only shows `current()`. One run at a time,
 * like the backend.
 */
import { analysisOutcome } from './analysisOutcome.js';
import { announceLibraryTracksChanged } from './libraryEvents.js';
import { loadListWithRetry } from './loadRetry.js';
import { libraryErrorText } from './xmlLibrary.js';

const BATCH_URL = '/api/library/analyze-batch';
/** The user may be elsewhere when a run ends: longer on screen than the usual 3 s. */
export const PLAYLIST_ANALYSIS_TOAST_MS = 12_000;

const parseJson = (text) => {
    try {
        return JSON.parse(text);
    } catch {
        return null;
    }
};

/**
 * Reads JSON lines out of an answer that is still growing. `feed` gets the whole text so
 * far and passes on the lines that are complete; `end` also takes a last one without a line
 * end. A cut or unreadable line is left out.
 */
export function createLineReader(onLine) {
    let read = 0;
    const pass = (line) => {
        const value = parseJson(line);
        if (value && typeof value === 'object') onLine(value);
    };
    const feed = (text) => {
        for (let end = text.indexOf('\n', read); end !== -1; end = text.indexOf('\n', read)) {
            pass(text.slice(read, end));
            read = end + 1;
        }
    };
    const end = (text) => {
        feed(text);
        pass(text.slice(read));
        read = Math.max(read, text.length);
    };
    return { feed, end };
}

/** The ids of the rows of a playlist, each once: a playlist can hold a track twice. */
export const trackIdsOf = (rows) => {
    const ids = rows.map((row) => String(row.id ?? row.ID ?? ''));
    return [...new Set(ids.filter(Boolean))];
};

const counts = ({ analyzed, skipped, errors, firstError }) => {
    const parts = [`${analyzed} analysed`];
    if (skipped) parts.push(`${skipped} skipped (already analysed)`);
    if (errors) parts.push(`${errors} failed${firstError ? ` (${firstError})` : ''}`);
    return parts.join(', ');
};

/** `{ text, type }` of the message at the end of a run. */
export function runSummary(run, { stopped = false, failure = '' } = {}) {
    const { name, done, total, errors, analyzed, plain } = run;
    if (done >= total) {
        const type = errors ? 'error' : analyzed ? 'success' : 'info';
        return { type, text: `"${name}": ${counts(run)}.` };
    }
    const sofar = `${done} of ${total} tracks: ${counts(run)}.`;
    if (stopped) {
        return {
            type: 'info',
            text: `"${name}" stopped after ${sofar} A track already in work is still finished.`,
        };
    }
    if (done > 0) {
        const why = failure || run.lastError;
        return {
            type: 'error',
            text: `"${name}" ended early after ${sofar}${why ? ` ${why}` : ''}`,
        };
    }
    if (failure || run.lastError) {
        return { type: 'error', text: `"${name}" not analysed: ${failure || run.lastError}` };
    }
    if (plain) return { type: 'info', text: `"${name}": ${plain}` };
    return { type: 'error', text: `"${name}" not analysed: the backend sent no result.` };
}

/** Takes one line of the answer into the run. A line that is no track counts nothing. */
const addLine = (run, line) => {
    const failed = line.status === 'error';
    if (line.track_id != null) {
        run.done = line.index ?? run.done + 1;
        run.total = line.total ?? run.total;
        run.analyzed = line.analyzed ?? run.analyzed;
        run.skipped = line.skipped ?? run.skipped;
        run.errors = line.errors ?? run.errors;
        if (failed) run.firstError ||= line.error || '';
        if (line.status === 'ok') {
            const { updates } = analysisOutcome(line);
            if (Object.keys(updates).length) {
                run.changes.push({ id: String(line.track_id), ...updates });
            }
        }
    }
    run.lastError = failed ? line.error || line.reason || '' : '';
    run.plain = line.data?.message ?? run.plain;
};

// The answer stays text. An error body becomes an object again: the axios interceptors and
// libraryErrorText read its `detail`.
const keepText = (data, _headers, status) =>
    status >= 400 && typeof data === 'string' ? (parseJson(data) ?? data) : data;

/** The run and its controls. One per app (`playlistAnalysis`); tests make their own. */
export function createPlaylistAnalysis({ announce = announceLibraryTracksChanged } = {}) {
    const listeners = new Set();
    let active = null; // { run, controller, read }
    let shown = null; // what the bar shows: { name, done, total }, or null

    const show = (next) => {
        shown = next;
        listeners.forEach((listener) => listener());
    };

    const execute = async ({ name, ids, depth, api, notify }) => {
        const run = {
            name,
            total: ids.length,
            done: 0,
            analyzed: 0,
            skipped: 0,
            errors: 0,
            changes: [],
            firstError: '',
            lastError: '',
            plain: '',
        };
        const showRun = () => show({ name, done: run.done, total: run.total });
        const reader = createLineReader((line) => addLine(run, line));
        const controller = new AbortController();
        let request = null;
        // responseText is '' once the request is aborted, so `stop` reads before it aborts.
        const read = () => {
            reader.feed(request?.responseText ?? '');
            if (run.done !== shown?.done || run.total !== shown?.total) showRun();
        };
        active = { controller, read };
        showRun();

        let failure = '';
        try {
            const res = await api.post(
                BATCH_URL,
                { track_ids: ids, force: false, depth },
                {
                    timeout: 0,
                    signal: controller.signal,
                    responseType: 'text',
                    transformResponse: keepText,
                    onDownloadProgress: ({ event }) => {
                        request = event?.target ?? null;
                        read();
                    },
                }
            );
            reader.end(res.data ?? '');
        } catch (err) {
            if (!controller.signal.aborted) {
                console.error('[playlistAnalysis] analyze-batch failed', err);
                failure = libraryErrorText(err, 'no answer');
            }
        }
        active = null;
        show(null);
        // An empty list would make every view read the whole library again.
        if (run.changes.length) announce(run.changes);
        const { text, type } = runSummary(run, { stopped: controller.signal.aborted, failure });
        notify(text, type, PLAYLIST_ANALYSIS_TOAST_MS);
    };

    const refuseSecond = (notify) => {
        if (!active) return false;
        notify(`"${shown.name}" is still being analysed. One playlist at a time.`, 'info');
        return true;
    };

    return {
        /** `{ name, done, total }` of the run, or null. The same object until it changes. */
        current: () => shown,

        subscribe: (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },

        /** Ends the run. The backend finishes the track it is working on. */
        stop: () => {
            active?.read();
            active?.controller.abort();
        },

        /**
         * Reads the tracks of `node`, asks for the depth and analyses them. Resolves when the
         * run is over or did not start; every outcome but "Cancel" is told by `notify`.
         *
         * @param {{ID: string, Name: string}} node playlist or smart playlist
         * @param {object} deps
         * @param {object} deps.api axios client
         * @param {(question: {count: number, subject: string}) => Promise<?string>} deps.ask
         *   the depth, or null for "Cancel"
         * @param {(text: string, type: string, ms?: number) => void} deps.notify
         */
        start: async (node, { api, ask, notify }) => {
            if (refuseSecond(notify)) return;
            const name = node.Name;
            let ids;
            try {
                ids = trackIdsOf(
                    await loadListWithRetry((config) =>
                        api.get(`/api/playlist/${node.ID}/tracks?_=${Date.now()}`, config)
                    )
                );
            } catch (err) {
                console.error('[playlistAnalysis] playlist not read', err);
                notify(`"${name}" not analysed: ${libraryErrorText(err, 'no answer')}`, 'error');
                return;
            }
            // Never send an empty list: the route would analyse the whole library.
            if (ids.length === 0) {
                notify(`"${name}" has no tracks to analyse.`, 'info');
                return;
            }
            const count = ids.length;
            const subject = `${name} (${count} ${count === 1 ? 'track' : 'tracks'})`;
            const depth = await ask({ count, subject });
            if (!depth || refuseSecond(notify)) return;
            await execute({ name, ids, depth, api, notify });
        },
    };
}

export const playlistAnalysis = createPlaylistAnalysis();
