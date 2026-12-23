// What POST /api/audio/render answered, in words for the user.

/**
 * The library part of a finished render: `{ ok, text }`.
 *
 * `track_id` is null when no library row was written, `library_note` says why. A note
 * next to an id means the row exists but is incomplete, so that is not `ok` either.
 */
export const libraryOutcome = (data) => {
    const note = typeof data?.library_note === 'string' ? data.library_note.trim() : '';
    if (note) return { ok: false, text: `File saved. ${note}` };
    if (data?.track_id) return { ok: true, text: 'New track added to library.' };
    return { ok: false, text: 'File saved. Not added to the library.' };
};

/** Why a render failed: the backend's own text (409 while Rekordbox runs), else the error's. */
export const renderErrorText = (err) => {
    const detail = err?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail.trim();
    return err?.message || String(err);
};
