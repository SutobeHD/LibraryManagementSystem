/**
 * Which stored playlist entry a table row stands for. A playlist can hold a track more than
 * once, so the track id does not tell; the position in the unsorted, unfiltered list
 * (GET /api/playlist/{pid}/tracks) does. Sorting and searching keep the row objects of that
 * list, so a row is found by identity.
 */
import { baseOf } from './rowOverrides.js';

export const ORDER_LOCKED_HINT =
    "Tracks can only be moved in the playlist's own order: clear the search and click the sorted column header until the sorting is off.";

/** Position of `row` in the stored list, -1 when it is no row of it (the list was reloaded). */
export const storedPosition = (stored, row) => stored.indexOf(baseOf(row));

/** Where the entry at `position` is once the entries at `gone` (same list) were removed. */
export const positionAfterRemovals = (position, gone) =>
    position - gone.filter((g) => g < position).length;

/**
 * Body fields of POST /api/playlists/reorder for a drop of visible row `from` on row `to`,
 * null while the table is sorted or searched: a visible row is no place in the playlist then.
 * (sortTracks and filterTracks return the stored list itself when they change nothing.)
 */
export function planMove(stored, visible, from, to) {
    if (visible !== stored) return null;
    return { from_index: from, target_index: to };
}
