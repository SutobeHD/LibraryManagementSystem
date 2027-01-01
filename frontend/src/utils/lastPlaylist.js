/**
 * The playlist the Library view shows, so Smart Rename can start with it instead of the
 * whole library. Kept in memory only, for this session.
 */
import { onLibrarySwitched } from './libraryEvents.js';

let lastId = null;

/** The Library view shows this node now; without an id (Collection, deleted) none is open. */
export const rememberPlaylist = (id) => {
    lastId = id ? String(id) : null;
};

/** Id of the playlist, smart list or folder that was open last, or null. */
export const lastPlaylistId = () => lastId;

// An id belongs to one library: in the next one it can name another playlist.
onLibrarySwitched(() => rememberPlaylist(null));

/**
 * Scope of a tool that starts with the playlist that was open last.
 *
 * @param {object} state
 * @param {string|null} state.chosen what the user picked; it always wins
 * @param {string|null} state.lastId `lastPlaylistId()` when the tool was opened
 * @param {{id: string}[]} state.playlists the playlists the tool offers
 * @param {boolean} state.loaded false while that list is still on its way
 * @param {string} state.wholeLibrary the scope for anything the tool does not offer
 * @returns {string} '' as long as the list is needed and not there yet
 */
export const startScope = ({ chosen, lastId: last, playlists, loaded, wholeLibrary }) => {
    if (chosen) return chosen;
    if (!last) return wholeLibrary;
    if (!loaded) return '';
    return playlists.some((p) => p.id === last) ? last : wholeLibrary;
};
