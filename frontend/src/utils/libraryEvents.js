/**
 * Window event for library rows a Utilities tool or an import (useAnnounceImports)
 * changed behind other views.
 * The Library view and the Artist Hub stay mounted but hidden (main.jsx
 * KEEP_ALIVE_VIEWS) and keep the lists they loaded: after Smart Rename (new file
 * path) or Batch Comment they re-read them, or Play and the editor would ask for
 * the old file; after an import the new tracks would be missing. The App re-reads the
 * library status for the sidebar's track count (useBackendLifecycle).
 */

// Same `lms:` prefix as BACKEND_RESTARTED_EVENT (api/backendRestart.js).
export const LIBRARY_TRACKS_CHANGED_EVENT = 'lms:library-tracks-changed';

/**
 * Tells every listener that library rows changed (file path, comment) or were added.
 */
export const announceLibraryTracksChanged = () => {
    window.dispatchEvent(new CustomEvent(LIBRARY_TRACKS_CHANGED_EVENT));
};

/**
 * Calls `handler` on every announcement; returns the function that stops it.
 */
export const onLibraryTracksChanged = (handler) => {
    window.addEventListener(LIBRARY_TRACKS_CHANGED_EVENT, handler);
    return () => window.removeEventListener(LIBRARY_TRACKS_CHANGED_EVENT, handler);
};

/**
 * Re-reads the one item a view has open (the Artist Hub's artist page) on every
 * announcement, and nothing while `item` is empty. Returns the function that stops it.
 */
export const reloadOnLibraryTracksChanged = (item, reload) =>
    onLibraryTracksChanged(() => {
        if (item) reload(item);
    });
