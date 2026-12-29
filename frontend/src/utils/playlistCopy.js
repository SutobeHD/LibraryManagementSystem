/**
 * "Duplizieren" in the playlist tree: a copy with the same content, or a text that says
 * what is missing. `PlaylistBrowser.jsx` only shows the result.
 */
import { loadListWithRetry } from './loadRetry.js';

/** One create call writes every track of the list: 0.1 s each, measured in live mode. */
export const PLAYLIST_COPY_TIMEOUT_MS = 20 * 60_000;
/** A text that names what is missing takes longer to read than "dupliziert". */
export const PLAYLIST_COPY_TOAST_MS = 12_000;
/** More names than this would fill the screen; the rest is counted. */
export const PLAYLIST_COPY_MAX_NAMES = 10;
/**
 * Pause before each create call. The XML library names a new node after the millisecond it
 * was made in (`pl_<ms>`), and Python's clock on Windows moves in steps of 15.6 ms: calls
 * closer together give two nodes one id, and a folder can become its own parent.
 */
export const PLAYLIST_COPY_GAP_MS = 40;

let running = false;

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const isFolder = (node) => node.Type === '0';

/**
 * An intelligent list of Rekordbox: its rules are XML in `smart_list`, which no route can
 * write. App and XML lists carry them as an object in `SmartList`.
 */
const isRekordboxSmartList = (node) =>
    node.Type === '4' && (!node.SmartList || typeof node.SmartList !== 'object');

/** Every list below `node`, folders not included. */
const listsIn = (node) =>
    (node.Children || []).flatMap((child) => (isFolder(child) ? listsIn(child) : [child]));

const nameList = (names) => {
    const shown = names.slice(0, PLAYLIST_COPY_MAX_NAMES).map((n) => `"${n}"`);
    const rest = names.length - shown.length;
    return shown.join(', ') + (rest > 0 ? ` und ${rest} weitere` : '');
};

const errorReason = (err) => {
    const detail = err?.response?.data?.detail;
    if (typeof detail === 'string' && detail) return detail;
    return err?.message || 'unbekannter Fehler';
};

const readTrackIds = async (api, pid, sleep) => {
    const rows = await loadListWithRetry(
        (config) => api.get(`/api/playlist/${encodeURIComponent(pid)}/tracks`, config),
        { sleep }
    );
    return rows
        .map((t) => t.id ?? t.ID)
        .filter((id) => id !== undefined && id !== null && id !== '')
        .map(String);
};

/** POST one create route. @returns {Promise<string>} the new id; throws with a readable text. */
const create = async ({ api, sleep, run }, url, body) => {
    await sleep(PLAYLIST_COPY_GAP_MS);
    let res;
    try {
        res = await api.post(url, body, { timeout: PLAYLIST_COPY_TIMEOUT_MS });
    } catch (err) {
        if (err?.response) throw new Error(errorReason(err), { cause: err });
        // The backend may still be writing: nobody knows how much of it arrived.
        throw new Error(
            `Keine Antwort vom Backend (${errorReason(err)}), "${body.name}" kann unvollständig sein`,
            { cause: err }
        );
    }
    // Some playlist routes answer 200 with `status: "error"`.
    const { status, id, detail, message } = res?.data || {};
    if (status !== 'success' || !id) {
        throw new Error(detail || message || `"${body.name}" konnte nicht angelegt werden`);
    }
    const newId = String(id);
    if (run.ids.has(newId)) {
        throw new Error(
            `Das Backend hat die ID ${newId} zweimal vergeben, die Kopie ist fehlerhaft`
        );
    }
    run.ids.add(newId);
    run.created = true;
    return newId;
};

const copyTracks = async (node, name, parentId, ctx) => {
    const { api, sleep, run } = ctx;
    const wanted = await readTrackIds(api, node.ID, sleep);
    wanted.forEach((id) => run.seen.add(id));
    const newId = await create(ctx, '/api/playlists/create', {
        name,
        parent_id: parentId,
        type: '1',
        track_ids: wanted,
    });
    run.lists += 1; // it exists, whatever the read-back says
    let got;
    try {
        got = await readTrackIds(api, newId, sleep);
    } catch (err) {
        throw new Error(
            `"${name}" ist angelegt, konnte aber nicht geprüft werden (${errorReason(err)})`,
            { cause: err }
        );
    }
    if (got.length !== wanted.length) {
        run.differs.push(`"${name}": ${got.length} von ${wanted.length} Tracks kopiert`);
    } else if (got.some((id, i) => id !== wanted[i])) {
        run.differs.push(`"${name}": andere Tracks oder Reihenfolge als das Original`);
    }
};

const copyNode = async (node, name, parentId, ctx) => {
    const { run } = ctx;
    if (isRekordboxSmartList(node)) return; // named in the text, see duplicatePlaylist
    run.current = name;
    if (isFolder(node)) {
        const newId = await create(ctx, '/api/playlists/create', {
            name,
            parent_id: parentId,
            type: '0',
        });
        for (const child of node.Children || []) {
            await copyNode(child, child.Name, newId, ctx);
        }
        return;
    }
    if (node.Type === '4') {
        await create(ctx, '/api/playlists/smart/create', {
            name,
            parent_id: parentId,
            criteria: node.SmartList,
        });
        run.lists += 1;
    } else {
        await copyTracks(node, name, parentId, ctx);
    }
};

/**
 * Copies a playlist, an app smart list or a folder with everything in it next to the
 * original, as "<name> (Kopie)".
 *
 * @param {object} node row of `GET /api/playlists/tree`
 * @param {{get: Function, post: Function}} api the axios client
 * @param {object} [options]
 * @param {(text: string) => void} [options.onStart] called once the copy begins, with a text
 *   to show: a list of 355 tracks took 35 s
 * @param {(ms: number) => Promise<void>} [options.sleep] pause between read attempts and
 *   create calls, for tests
 * @returns {Promise<null | {type: 'success'|'info'|'error', text: string, duration?: number,
 *   reload: boolean, error?: Error}>} the toast to show and whether the tree has to be read
 *   again; `null` while another copy still runs
 */
export async function duplicatePlaylist(node, api, { onStart, sleep = pause } = {}) {
    if (running) return null;
    if (isRekordboxSmartList(node)) {
        return {
            type: 'error',
            text:
                `"${node.Name}" ist eine intelligente Liste von Rekordbox und kann hier nicht ` +
                'kopiert werden. Bitte in Rekordbox duplizieren.',
            duration: PLAYLIST_COPY_TOAST_MS,
            reload: false,
        };
    }

    running = true;
    onStart?.(`"${node.Name}" wird dupliziert …`);
    const copyName = `${node.Name} (Kopie)`;
    const inFolder = isFolder(node) ? listsIn(node) : [];
    const skipped = inFolder.filter(isRekordboxSmartList).map((n) => n.Name);
    const run = {
        current: copyName,
        created: false,
        lists: 0,
        differs: [],
        seen: new Set(), // track ids found in the originals
        ids: new Set(), // ids of the new nodes
    };
    let inFolderView = [];
    let error = null;
    try {
        // Live mode shows the lists of a folder together with rows stored on the folder itself.
        if (isFolder(node)) inFolderView = await readTrackIds(api, node.ID, sleep);
        await copyNode(node, copyName, node.ParentID || 'ROOT', { api, sleep, run });
    } catch (err) {
        error = err;
    } finally {
        running = false;
    }

    const notes = [...run.differs];
    if (error && !run.created) {
        return {
            type: 'error',
            text: `Duplizieren fehlgeschlagen: ${error.message}`,
            duration: PLAYLIST_COPY_TOAST_MS,
            reload: true,
            error,
        };
    }
    if (skipped.length) {
        notes.push(`Intelligente Listen von Rekordbox nicht kopiert: ${nameList(skipped)}`);
    }
    const loose = inFolderView.filter((id) => !run.seen.has(id)).length;
    if (loose && !error) {
        notes.push(`Direkt im Ordner statt in einer Liste, nicht kopiert: ${loose} Tracks`);
    }
    if (error && !isFolder(node)) {
        notes.unshift(error.message); // the list exists, only the read-back failed
    } else if (error) {
        const total = inFolder.length - skipped.length;
        notes.unshift(
            `Duplizieren abgebrochen bei "${run.current}": ${error.message}`,
            `${run.lists} von ${total} Listen sind in "${copyName}"`
        );
    } else if (!notes.length) {
        return { type: 'success', text: `"${node.Name}" dupliziert`, reload: true };
    } else if (isFolder(node)) {
        notes.unshift(`"${node.Name}" nicht vollständig dupliziert`);
    }
    return {
        type: error || run.differs.length ? 'error' : 'info',
        // A route's own text already ends with a full stop.
        text: notes.map((n) => n.replace(/\.$/, '')).join('. '),
        duration: PLAYLIST_COPY_TOAST_MS,
        reload: true,
        ...(error && { error }),
    };
}
