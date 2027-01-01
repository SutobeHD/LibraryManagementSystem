import api from './api';

// Cue, loop and beatgrid edits of the Track-Editor page, kept by the app itself. Nothing here
// reaches Rekordbox, an audio file or a USB stick (app/track_edits/routes.py).

const urlOf = (trackId) => `/api/track-edits/${encodeURIComponent(trackId)}`;

/** Key of a library file. An import into the same file keeps it: the edits stay its own. */
export const editLibraryOf = (status) =>
    status?.loaded ? `${status.mode || 'loaded'}|${status.path || ''}` : '';

/** `{ track, cues, grid }`. */
export const fetchTrackEdits = async (trackId, config) =>
    (await api.get(urlOf(trackId), config)).data;

/** The stored cue edit alone, also of a track that has left the library: `{ items, rev, path }`. */
export const fetchStoredCues = async (trackId, config) =>
    (await api.get(`${urlOf(trackId)}/cues`, config)).data;

/**
 * All stored edits of the open library:
 * `{ content_id, parts: [{ part, rev, updated_at }], title, artist, path, in_library }`.
 */
export const fetchEditedTracks = async (config) => (await api.get('/api/track-edits', config)).data;

/** What a save queue needs; every call but `library` answers the new state of the part. */
const clientOf = (part, bodyOf) => ({
    library: async () => editLibraryOf((await api.get('/api/library/status')).data),
    put: async (trackId, body) => (await api.put(`${urlOf(trackId)}/${part}`, bodyOf(body))).data,
    discard: async (trackId, rev) =>
        (await api.delete(`${urlOf(trackId)}/${part}`, { params: { rev } })).data,
});

export const cueEditClient = clientOf('cues', (body) => body);
export const gridEditClient = clientOf('grid', ({ items, ...body }) => ({ ...body, beats: items }));
