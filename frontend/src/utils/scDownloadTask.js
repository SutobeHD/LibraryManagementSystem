/** The single-track download of the SoundCloud view: which task it is, and when it is loaded. */

// Until the file is here. Converting, tagging, analysis and import come after it.
const LOADING_STATES = new Set(['Queued', 'Resolving', 'Downloading']);

/** Task id in the axios response of POST /api/soundcloud/download, or null. */
export const startedTaskId = (response) => response?.data?.data?.task_id ?? null;

/** True while a polled task waits for its download or loads; false for an unknown task. */
export const isLoadingTask = (task) => LOADING_STATES.has(task?.status);

/** URL field after a started download: empty, unless a newer URL was entered meanwhile. */
export const urlAfterStart = (current, submitted) => (current === submitted ? '' : current);

/** What the answer of POST /api/soundcloud/download-playlist says in the toast. */
export const playlistDownloadText = (data) => {
    const {
        queued = 0,
        skipped = 0,
        force_reset: reset = 0,
        already_downloaded: already = 0,
        already_running: running = 0,
        likes_cut_at: cutAt = 0,
    } = data || {};
    const loaded = already - running;
    return [
        `${queued - already} Downloads gestartet`,
        skipped ? ` (${skipped} übersprungen)` : '',
        loaded ? ` · ${loaded} bereits vorhanden` : '',
        running ? ` · ${running} laufen bereits` : '',
        reset ? ` · Registry-Reset: ${reset}` : '',
        '.',
        cutAt ? ` Nur die ersten ${cutAt} Likes, auf SoundCloud gibt es mehr.` : '',
    ].join('');
};
