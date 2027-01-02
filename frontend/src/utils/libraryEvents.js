/**
 * Window event for library rows a Utilities tool or an import (useAnnounceImports)
 * changed behind other views.
 * The Library view and the Artist Hub stay mounted but hidden (main.jsx
 * KEEP_ALIVE_VIEWS) and keep the lists they loaded, as do the ranking queue, the
 * editor and the player: after Smart Rename (new file path) or Batch Comment they bring
 * those rows up to date (trackRefresh.js), or Play and the editor would ask for the old
 * file; after an import the Library view reads its lists again, or the new tracks would be
 * missing. The App re-reads the library status for the sidebar's track count
 * (useBackendLifecycle).
 */

// Same `lms:` prefix as BACKEND_RESTARTED_EVENT (api/backendRestart.js).
export const LIBRARY_TRACKS_CHANGED_EVENT = 'lms:library-tracks-changed';

/**
 * Tells every listener that library rows changed or were added.
 *
 * @param {{id: string}[]} [changes] one `{ id, ...new fields }` per row, e.g. `path` or
 *   `Comment`. Without them (e.g. an import) a list can only be read again.
 */
export const announceLibraryTracksChanged = (changes = []) => {
    window.dispatchEvent(new CustomEvent(LIBRARY_TRACKS_CHANGED_EVENT, { detail: { changes } }));
};

/**
 * Calls `handler(changes)` on every announcement; `changes` is an empty list when the
 * announcer did not know them. Returns the function that stops it.
 */
export const onLibraryTracksChanged = (handler) => {
    const listener = (event) => handler(event.detail?.changes ?? []);
    window.addEventListener(LIBRARY_TRACKS_CHANGED_EVENT, listener);
    return () => window.removeEventListener(LIBRARY_TRACKS_CHANGED_EVENT, listener);
};

/**
 * Re-reads the one item a view has open (the Artist Hub's artist page) on every
 * announcement, and nothing while `item` is empty. Returns the function that stops it.
 */
export const reloadOnLibraryTracksChanged = (item, reload) =>
    onLibraryTracksChanged(() => {
        if (item) reload(item);
    });

export const PLAYLISTS_CHANGED_EVENT = 'lms:playlists-changed';

/**
 * Tells the Library view that another view made playlists or filled them: an import into
 * a playlist (useAnnounceImports), SoundCloud sync and merge, the artist playlists. Apart
 * from "tracks changed", so a batch of known files does not re-read the whole track list.
 */
export const announcePlaylistsChanged = () => {
    window.dispatchEvent(new CustomEvent(PLAYLISTS_CHANGED_EVENT));
};

/** Calls `handler()` on every announcement. Returns the function that stops it. */
export const onPlaylistsChanged = (handler) => {
    const listener = () => handler();
    window.addEventListener(PLAYLISTS_CHANGED_EVENT, listener);
    return () => window.removeEventListener(PLAYLISTS_CHANGED_EVENT, listener);
};

export const LIBRARY_SWITCHED_EVENT = 'lms:library-switched';

/**
 * Tells the App that another library is open now, or none: Settings > Library switched the
 * mode ('xml' or 'live'). Every list, header and queue on screen belongs to the old one.
 */
export const announceLibrarySwitched = (mode) => {
    window.dispatchEvent(new CustomEvent(LIBRARY_SWITCHED_EVENT, { detail: { mode } }));
};

/** Calls `handler(mode)` on every switch. Returns the function that stops it. */
export const onLibrarySwitched = (handler) => {
    const listener = (event) => handler(event.detail.mode);
    window.addEventListener(LIBRARY_SWITCHED_EVENT, listener);
    return () => window.removeEventListener(LIBRARY_SWITCHED_EVENT, listener);
};
