// Pure helpers of the Track-Editor page: times, list order, grid and status texts.
import { baseOf } from '../../utils/rowOverrides.js';

/** Seconds -> "05:47.820" (minutes run past 59: "72:10.000"). */
export function formatClock(seconds) {
    const ms = Math.max(0, Math.round((Number(seconds) || 0) * 1000));
    const m = Math.floor(ms / 60000);
    const s = Math.floor((ms % 60000) / 1000);
    const pad = (n, len) => String(n).padStart(len, '0');
    return `${pad(m, 2)}:${pad(s, 2)}.${pad(ms % 1000, 3)}`;
}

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

/** Where the shown cues come from. */
export function sourceLabel(edits, libraryMode) {
    if (!edits) return '';
    const { cues, grid } = edits;
    if (cues?.source === 'app' || grid?.source === 'app') return 'Edited in this app';
    const xml =
        libraryMode === 'xml' || cues?.cue_source === 'xml' || cues?.base_cue_source === 'xml';
    return xml ? 'From Rekordbox XML' : 'From Rekordbox';
}

/** The answer in `state` is final and belongs to `attempt`: nothing to ask again. */
export const isSettled = (state, attempt) =>
    state.attempt === attempt &&
    (state.status === 'error' || (state.status === 'ready' && !needsPoll(state.edits)));

/** Still loading somewhere in the backend: ask again. */
export const needsPoll = (edits) =>
    edits?.cues?.state === 'loading' || edits?.grid?.state === 'loading';
