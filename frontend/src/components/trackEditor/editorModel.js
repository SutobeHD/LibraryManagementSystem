// Pure helpers of the Track-Editor page: times, list order, grid and status texts.
import { samePath } from '../../utils/duplicateMaster.js';
import { baseOf } from '../../utils/rowOverrides.js';
import { PASSING } from './saveQueue.js';

const SAVED_HERE = 'Saved in this app - not in Rekordbox or on USB yet';

/** Seconds -> "05:47.820" (minutes run past 59: "72:10.000"). */
export function formatClock(seconds) {
    const ms = Math.max(0, Math.round((Number(seconds) || 0) * 1000));
    const m = Math.floor(ms / 60000);
    const s = Math.floor((ms % 60000) / 1000);
    const pad = (n, len) => String(n).padStart(len, '0');
    return `${pad(m, 2)}:${pad(s, 2)}.${pad(ms % 1000, 3)}`;
}

/** Length in beats -> "16 beats", "1/2 beat", "3.02 beats". */
export const formatBeats = (beats) =>
    `${beats === 0.5 ? '1/2' : beats} ${beats <= 1 ? 'beat' : 'beats'}`;

export const editorTrackId = (t) => String(t?.id || t?.ID || '');

/**
 * Index of the open track `id` in the shown order, or -1. A playlist may hold it twice;
 * `openRow` (`{ item, index }` of openStep) tells which one: by object, which survives
 * sorting and searching, else by index, which survives a list that was read again.
 */
export function openIndex(tracks, id, openRow = null) {
    if (!id || !tracks?.length) return -1;
    const at = openRow ? tracks.indexOf(openRow.item) : -1;
    if (at >= 0 && editorTrackId(tracks[at]) === id) return at;
    if (editorTrackId(tracks[openRow?.index]) === id) return openRow.index;
    return tracks.findIndex((t) => editorTrackId(t) === id);
}

/**
 * Index of the track `dir` (-1 / 1) steps from the open one in the shown order, or -1.
 * An open track that is not in the list (another library, a search that hides it) sits
 * outside of it: next is the first row, previous the last.
 */
export function neighbourIndex(tracks, id, dir, openRow = null) {
    if (!id || !tracks?.length) return -1;
    const at = openIndex(tracks, id, openRow);
    if (at < 0) return dir > 0 ? 0 : tracks.length - 1;
    const next = at + dir;
    return next >= 0 && next < tracks.length ? next : -1;
}

/**
 * What opening `next` changes while track `openId` is shown. The open track keeps its
 * wave, so its sound and its Play button too: only the open row moves.
 */
export function openStep(openId, next, { list = null, play = false } = {}) {
    // By object, not by id: a playlist may hold the track twice. A row edited in place is
    // handed over as a copy, the list holds its base.
    const item = baseOf(next);
    const openRow = { item, index: list ? list.indexOf(item) : -1 };
    return editorTrackId(next) === openId
        ? { load: false, openRow }
        : { load: true, openRow, autoplay: play };
}

/**
 * Key of the loaded library, '' without one. A mode or XML file switch changes it, and so does
 * an import or a new library in the same file (`replaced` of GET /api/library/status).
 */
export const libraryKeyOf = (status) =>
    status?.loaded ? `${status.mode || 'loaded'}|${status.path || ''}|${status.replaced ?? 0}` : '';

/**
 * What the page does when the library key goes from `seen.now` to `key`; `seen.last` is
 * the last one that was not ''. 'replace': another library, nothing read before counts.
 * 'refresh': the first one, or the same one loaded again. '' : nothing to do.
 */
export function libraryStep(seen, key) {
    if (!key || key === seen.now) return '';
    return seen.last && seen.last !== key ? 'replace' : 'refresh';
}

/**
 * `{ last, now, serial }` after the library key became `key`. `serial` goes up by one per
 * 'replace': as a React key it mounts a hidden view again, which drops the old library's lists.
 */
export const followLibrary = (seen, key) => ({
    last: key || seen.last,
    now: key,
    serial: seen.serial + (libraryStep(seen, key) === 'replace' ? 1 : 0),
});

/** Rows of an opened list with their current library data; unknown rows stay. */
export function refreshRows(rows, library) {
    const byId = new Map((library || []).map((t) => [editorTrackId(t), t]));
    return rows.map((t) => {
        const now = byId.get(editorTrackId(t));
        return now ? { ...t, ...now } : t;
    });
}

/** Playlist tree -> picker rows `{ id, name, depth, folder }`; folders stay as headings. */
export function flattenPlaylists(nodes, depth = 0) {
    return (nodes || []).flatMap((n) => {
        const folder = String(n.Type) === '0';
        const row = { id: String(n.ID), name: n.Name || '?', depth, folder };
        return folder ? [row, ...flattenPlaylists(n.Children, depth + 1)] : [row];
    });
}

/** `/api/track-edits` grid -> entries for computeBeats; [] unless a real grid was read. */
export function gridEntries(grid) {
    if (grid?.state !== 'ok') return [];
    return (grid.items || []).map((g) => ({
        time: g.time_ms / 1000,
        bpm: g.bpm_x100 / 100,
        beat: g.beat,
    }));
}

/** Line shown while there is no grid on the wave; '' with one. */
export function gridNotice(grid) {
    switch (grid?.state) {
        case 'ok':
            return grid.items?.length ? '' : 'No beatgrid';
        case 'none':
            return 'No beatgrid';
        case 'error':
            return 'Beatgrid could not be read';
        default:
            return 'Beatgrid loading...';
    }
}

/** Line of an empty cue panel; `none` is its text for a track without any. */
export function cueNotice(cues, none) {
    if (!cues || cues.state === 'loading') return 'Cues loading...';
    if (cues.state === 'error') return 'Cues could not be read';
    return none;
}

/** The cues (or the grid) were read, so a list made from them is complete. */
export const canEditCues = (cues) => cues?.state === 'ok' || cues?.state === 'none';
export const canEditGrid = canEditCues;

/** The edits of `entry` are on their way out: nothing to build on until they are gone. */
export const isDiscarding = (entry) =>
    entry.op === 'discard' && (entry.status === 'waiting' || entry.status === 'saving');

function withLocal(name, edits, entry) {
    if (!entry || !canEditCues(edits?.[name])) return edits;
    const part = entry.part || edits[name];
    const state = entry.items.length ? 'ok' : part.state;
    return { ...edits, [name]: { ...part, state, items: entry.items } };
}

/** The answer of GET with the cues of the save queue's `entry` in place of its own. */
export const withLocalCues = (edits, entry) => withLocal('cues', edits, entry);
/** The same for the beatgrid. */
export const withLocalGrid = (edits, entry) => withLocal('grid', edits, entry);

/**
 * Rekordbox changed the cues (or the grid) after they were edited here. With another cue source than
 * the edit's the server cannot tell; two different states then count as changed.
 */
export function isBaseChanged(cues) {
    if (cues?.source !== 'app') return false;
    if (cues.base_changed) return true;
    return (
        cues.base_cue_source !== cues.cue_source &&
        !!cues.current_token &&
        cues.base_token !== cues.current_token
    );
}

const line = (text, tone = '', action = '', detail = '') => ({ text, tone, action, detail });

/** What `part` has to say about its save, null when there is nothing. */
function partStatus(part, entry, isOpen) {
    if (entry?.dirty) {
        if (entry.status === 'conflict') return line('Not saved', 'bad', 'choose', entry.message);
        if (entry.status === 'failed' || entry.status === 'stuck')
            return line('Not saved', 'bad', 'retry', entry.message);
        return isOpen ? line('Saving...') : line('Not saved', 'bad', '', 'No library is loaded');
    }
    if (isBaseChanged(part))
        return line(
            'Changed in Rekordbox since your edit',
            'warn',
            'choose',
            'Click to keep your edits or to take the Rekordbox state'
        );
    return null;
}

/**
 * Line in the header: `{ text, tone, detail, action, part }`. `tone` 'bad' for an edit that
 * is not saved, 'warn' for one that needs a decision, 'app' for a saved one. `action` is
 * 'retry', 'choose' (keep the edits or take the other state) or ''; `part` ('cues' or
 * 'grid') is the one it is about. `isOpen`: the library of the entries is the open one.
 * Saved means both parts are: the worse line of the two is shown.
 */
export function editStatus({ edits, entry, gridEntry = null, libraryMode, isOpen = true }) {
    const lines = [
        { part: 'cues', ...partStatus(edits?.cues, entry, isOpen) },
        { part: 'grid', ...partStatus(edits?.grid, gridEntry, isOpen) },
    ].filter((l) => l.text);
    const worst = lines.find((l) => l.tone === 'bad') || lines.find((l) => !l.tone) || lines[0];
    if (worst) return worst;
    const text = sourceLabel(edits, libraryMode);
    return line(text, text === SAVED_HERE ? 'app' : '');
}

/**
 * Stored edits (`rows` of `GET /api/track-edits`) with what the save queue knows better:
 * Map of track id to `{ rev, unsaved }`. `part` is 'cues' or 'grid'; `marks` are its queue's.
 */
export function editedTracks(rows, marks, part = 'cues') {
    const edited = new Map();
    for (const row of rows) {
        const stored = row.parts.find((p) => p.part === part);
        if (stored) edited.set(String(row.content_id), { rev: stored.rev, unsaved: false });
    }
    marks.forEach((mark, id) => {
        if (mark === 'none') edited.delete(id);
        else edited.set(id, { rev: edited.get(id)?.rev ?? null, unsaved: mark === 'unsaved' });
    });
    return edited;
}

// A drive, a root or a server share; a streaming track has a URI, a lost row maybe nothing.
const FULL_PATH = /^(?:[a-z]:)?[\\/]/i;
const cuesPartOf = (row) => row.parts.find((p) => p.part === 'cues');

/**
 * The stored cue edit of an earlier library entry of the file at `path`, or null: its
 * track has left the library (a new import, a new id). Of several the newest.
 */
export function earlierEdit(rows, path) {
    if (!FULL_PATH.test(path || '')) return null;
    const timeOf = (row) => cuesPartOf(row).updated_at || '';
    return rows
        .filter((row) => !row.in_library && cuesPartOf(row) && samePath(row.path, path))
        .reduce((best, row) => (!best || timeOf(row) > timeOf(best) ? row : best), null);
}

/**
 * Edits whose track is no longer in the library, without those a track of the library has
 * replaced: it took them over (`taken`: old content id -> track ids) or has the same file.
 * It counts only while it has a cue edit itself (`edited`, see editedTracks).
 */
export function leftBehind(rows, taken, edited) {
    const present = rows.filter((row) => row.in_library && edited.has(String(row.content_id)));
    return rows.filter(
        (row) =>
            !row.in_library &&
            !taken.get(String(row.content_id))?.some((id) => edited.has(id)) &&
            !(row.path && present.some((p) => samePath(p.path, row.path)))
    );
}

/** Where the shown cues come from. */
export function sourceLabel(edits, libraryMode) {
    if (!edits) return '';
    const { cues, grid } = edits;
    if (cues?.source === 'app' || grid?.source === 'app') return SAVED_HERE;
    const xml =
        libraryMode === 'xml' || cues?.cue_source === 'xml' || cues?.base_cue_source === 'xml';
    return xml ? 'From Rekordbox XML' : 'From Rekordbox';
}

/** The answer in `state` is final and belongs to `attempt`: nothing to ask again. */
export const isSettled = (state, attempt) =>
    state.attempt === attempt &&
    (state.status === 'error' || (state.status === 'ready' && !needsPoll(state.edits)));

/**
 * State of the page after a GET for `trackId` failed; `last` is the one before. A track
 * that is on screen stays there, with its cues, while the backend is away: only an answer
 * about the track itself takes it down. A dev proxy without a backend answers a bare 500.
 */
export function failedRead(last, trackId, attempt, err) {
    const status = err.response?.status ?? 0;
    const detail = err.response?.data?.detail;
    const hasReason = typeof detail === 'string';
    const away = !status || PASSING.has(status) || (status >= 500 && !hasReason);
    if (away && last.id === trackId && last.edits) return last;
    const state = { id: trackId, attempt, edits: null };
    if (status === 503 && detail !== 'no library is loaded')
        return { ...state, status: 'loading', message: 'Library is loading...' };
    const reason = hasReason ? detail : err.message;
    return { ...state, status: 'error', message: `Track could not be read: ${reason}` };
}

/** Still loading somewhere in the backend: ask again. */
export const needsPoll = (edits) =>
    edits?.cues?.state === 'loading' || edits?.grid?.state === 'loading';
