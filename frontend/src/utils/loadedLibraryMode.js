/**
 * The mode of the loaded library for code outside React props, such as the track menu.
 * main.jsx sets it from GET /api/library/status.
 */
let current = null;

export const setLibraryMode = (mode) => {
    current = mode ?? null;
};

/** PATCH /api/tracks/batch refuses BPM and Key on a live library (app/track_fields.py). */
export const canEditBpmKey = () => current !== 'live';
