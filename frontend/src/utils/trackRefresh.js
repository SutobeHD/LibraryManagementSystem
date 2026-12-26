/**
 * Brings track rows a view already holds up to date after a batch changed them
 * (utils/libraryEvents.js), without reading the library again.
 *
 * A change is `{ id, ...fields }`, e.g. `{ id: '7', path: 'C:/new.mp3' }` or
 * `{ id: '7', Comment: 'x' }`. The held objects are never written to: a changed row is a
 * new object, an unchanged one stays the same object, so React skips it.
 */

// The names under which the lists and the editor carry the file path; the editor reads
// the older ones first (daw/useTrackLoader.js).
const PATH_KEYS = ['path', 'Path', 'FilePath', 'filepath', 'Location'];

// new row -> the row it was made from. Kept apart: a click hands the row object of a list to
// the player, so the list's next version of it must not pass for the selection's.
const SELECTION_FROM = new WeakMap();
const LIST_ROW_FROM = new WeakMap();

const rowId = (row) => row?.ID ?? row?.id ?? row?.TrackID;

const byId = (changes) => new Map(changes.map((change) => [String(change.id), change]));

const refreshed = (row, change, madeFrom) => {
    if (!row || !change) return row;
    const fields = {};
    const put = (key, value) => {
        if (value !== undefined && row[key] !== value) fields[key] = value;
    };
    for (const [key, value] of Object.entries(change)) {
        if (key === 'id') continue;
        put(key, value);
        if (key === 'path') PATH_KEYS.filter((k) => k in row).forEach((k) => put(k, value));
    }
    if (Object.keys(fields).length === 0) return row;
    const next = { ...row, ...fields };
    madeFrom.set(next, row);
    return next;
};

/** The held track with its change applied; the same object when none is for it. */
export const refreshTrack = (track, changes) => {
    if (!track || !changes?.length) return track;
    return refreshed(track, byId(changes).get(String(rowId(track))), SELECTION_FROM);
};

/** The held list with the changes applied, order kept; the same array when none matched. */
export const refreshTracks = (rows, changes) => {
    if (!rows?.length || !changes?.length) return rows;
    const lookup = byId(changes);
    const next = rows.map((row) => refreshed(row, lookup.get(String(rowId(row))), LIST_ROW_FROM));
    return next.some((row, i) => row !== rows[i]) ? next : rows;
};

const cameFrom = (next, prev, madeFrom) => {
    for (let row = next; row; row = madeFrom.get(row)) {
        if (row === prev) return true;
    }
    return false;
};

/**
 * True when `next` is the selected track `prev` itself or came out of it through
 * refreshTrack: the same selection with newer values. The same track picked again from a
 * list is not, also when that list was refreshed from the row picked before.
 */
export const isSameSelection = (next, prev) => cameFrom(next, prev, SELECTION_FROM);

/** True when the list row `next` is `prev` itself or came out of it through refreshTracks. */
export const isSameListRow = (next, prev) => cameFrom(next, prev, LIST_ROW_FROM);
