/**
 * Window event that opens a track on the Track-Editor page. The sender hands over
 * the list it shows, in its order: Previous / Next on the page follow it.
 */

// Same `lms:` prefix as LIBRARY_TRACKS_CHANGED_EVENT (utils/libraryEvents.js).
export const OPEN_TRACK_EDITOR_EVENT = 'lms:open-track-editor';

/** playlistId prefix of the page's own list: opening from it keeps the list. */
export const EDITOR_LIST_PREFIX = 'track-editor:';

export const isEditorList = (playlistId) => String(playlistId ?? '').startsWith(EDITOR_LIST_PREFIX);

/** Opens `track`; `tracks` is the list it was clicked in, `playlistId` that list's id. */
export const openTrackEditor = (track, { tracks = null, playlistId = null } = {}) => {
    if (!track) return;
    window.dispatchEvent(
        new CustomEvent(OPEN_TRACK_EDITOR_EVENT, { detail: { track, tracks, playlistId } })
    );
};

/** Calls `handler({ track, tracks, playlistId })`; returns the function that stops it. */
export const onOpenTrackEditor = (handler) => {
    const listener = (e) => handler(e.detail);
    window.addEventListener(OPEN_TRACK_EDITOR_EVENT, listener);
    return () => window.removeEventListener(OPEN_TRACK_EDITOR_EVENT, listener);
};
