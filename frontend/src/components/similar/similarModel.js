// Logic of the "Similar tracks" panel: which state it shows and every text in it. Pure, so
// node:test covers it. Reasons, notes and failures come from the API as English sentences and
// are only trimmed here; similarModel.test.js fails when one this file looks for changes there.

/** Newly stored tracks after which a panel without results asks again during a scan. */
export const RELOAD_EVERY_STORED = 25;

export const NO_FILE_DETAIL = 'This track has no local file';
export const NO_LIBRARY_VECTORS_DETAIL = 'No track has sound data yet';
export const NO_TRACK_VECTOR_DETAIL = 'This track has no sound data yet';

const RUNNING = new Set(['preparing', 'running', 'stopping']);
export const isScanRunning = (status) => RUNNING.has(status?.state);

// ── Numbers ──────────────────────────────────────────────────────────────────

export const matchPercent = (score) => {
    const n = Number(score);
    return Number.isFinite(n) ? Math.min(100, Math.max(0, Math.round(n * 100))) : 0;
};

/** Two decimals like the track table. */
export const formatBpm = (bpm) => (Number(bpm) > 0 ? Number(bpm).toFixed(2) : '-');

export const etaText = (seconds) => {
    if (seconds == null || !Number.isFinite(Number(seconds))) return '';
    if (seconds < 60) return 'less than 1 min left';
    const minutes = Math.round(seconds / 60);
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return `about ${[h && `${h} h`, m && `${m} min`].filter(Boolean).join(' ')} left`;
};

export const trackCount = (n) => `${n} ${n === 1 ? 'track' : 'tracks'}`;

// ── Reasons and notes ────────────────────────────────────────────────────────

const capitalized = (text) => text.charAt(0).toUpperCase() + text.slice(1);

export const reasonsText = (reasons) =>
    (reasons || []).map(({ text }) => capitalized(String(text || ''))).join(' · ');

export const NO_MATCH_NOTE = 'No similar track found: ';
export const NO_OTHER_NOTE = 'no other track has sound data';

// The API counts in the plural ("1 are by the same artist").
const SINGULAR = { differ: 'differs', are: 'is', have: 'has' };

/** The note without the "nothing found" the panel says itself, and with a correct singular. */
export const noteText = (note) =>
    (note || '')
        .replace(`${NO_MATCH_NOTE}${NO_OTHER_NOTE}`, capitalized(NO_OTHER_NOTE))
        .replace(NO_MATCH_NOTE, 'None of the tracks with sound data fits: ')
        .replace(/\b1 (tracks )?(differ|are|have)\b/g, (_, noun, verb) =>
            [1, noun && 'track', SINGULAR[verb]].filter(Boolean).join(' ')
        );

// ── Request errors and the panel state ───────────────────────────────────────

const detailOf = (error) => {
    const detail = error?.response?.data?.detail;
    return typeof detail === 'string' ? detail : '';
};

export const SHUTTING_DOWN_DETAIL = 'The app is shutting down.';

/** A readable sentence for a failed request; `fallback` when nothing better is known. */
export const requestErrorText = (error, fallback) => {
    const status = error?.response?.status;
    if (error?.code === 'ECONNABORTED') return 'The backend did not answer in time.';
    if (!error?.response) return 'The backend cannot be reached.';
    if (status === 401) return 'The session has expired. Restart the app.';
    if (status === 404) return 'The track is no longer in the library.';
    const detail = detailOf(error);
    if (status === 503 && (!detail || detail === SHUTTING_DOWN_DETAIL)) {
        return `${fallback} The app is shutting down. Start it again first.`;
    }
    if (!detail) return fallback;
    // A full sentence ("Rekordbox is running. Close it before …") stands on its own.
    return detail.endsWith('.') ? `${fallback} ${detail}` : `${fallback} (${detail})`;
};

const STREAMING_PATH = /^(soundcloud|spotify|tidal|beatport):/;

/**
 * True when the row itself says there is no local file, so the backend need not be asked.
 * A row without a `path` field (a hit of this panel) says nothing.
 */
export const hasNoLocalFile = (track) =>
    typeof track?.path === 'string' && (!track.path || STREAMING_PATH.test(track.path));

/**
 * What the panel shows. `kind`: loading | no-file | no-library-vectors | no-track-vector |
 * error | empty | results. Answers kept from before a quiet reload win over `loading`.
 */
export const viewState = ({ error, data, noFile }) => {
    if (noFile) return { kind: 'no-file' };
    if (error) {
        const detail = detailOf(error);
        if (detail.startsWith(NO_FILE_DETAIL)) return { kind: 'no-file' };
        if (detail.startsWith(NO_LIBRARY_VECTORS_DETAIL)) return { kind: 'no-library-vectors' };
        if (detail.startsWith(NO_TRACK_VECTOR_DETAIL)) return { kind: 'no-track-vector' };
        return {
            kind: 'error',
            text: requestErrorText(error, 'The search for similar tracks failed.'),
        };
    }
    if (!data) return { kind: 'loading' };
    return { kind: data.results?.length ? 'results' : 'empty' };
};

// ── Sound scan (POST/GET /api/track-vectors/backfill) ────────────────────────

/** Progress and result line of the scan; null when none ran since the app started. */
export const scanView = (status) => {
    if (!status || status.state === 'idle') return null;
    const { state, done = 0, total = 0, stored = 0, failed = 0, missing = 0 } = status;
    const percent = total > 0 ? Math.min(100, Math.floor((done / total) * 100)) : 0;
    const failedText = failed ? `, ${failed} without a result` : '';
    // Tracks whose file is gone are only counted, `failures` does not list them.
    const missingText = missing ? `, ${missing} ${missing === 1 ? 'file' : 'files'} not found` : '';
    const result = `${trackCount(stored)} added${failedText}${missingText}.`;
    if (state === 'preparing') return { percent: 0, text: 'Preparing the scan…' };
    if (state === 'stopping') return { percent, text: 'Stopping the scan…' };
    if (state === 'running') {
        const eta = etaText(status.eta_s);
        return {
            percent,
            text: `${done} of ${trackCount(total)}${failedText}${eta ? ` · ${eta}` : ''}`,
        };
    }
    if (state === 'cancelled') return { percent, text: `Scan stopped: ${result}` };
    if (state === 'failed')
        return { percent, text: status.error || 'The scan failed.', isError: true };
    return { percent: 100, text: `Scan finished: ${result}` };
};

/**
 * Why the last scan gave this very track no sound data; '' when it did not say.
 * `asked` = { jobId, trackIds } of the last scan started here: `missing` is only a count, so
 * it names the track when the scan was for this one alone.
 */
export const seedFailure = (status, trackId, asked) => {
    const isSeed = (id) => String(id) === String(trackId);
    const failure = (status?.failures || []).find((f) => isSeed(f.track_id));
    if (failure) return failure.reason;
    const onlySeed = asked?.trackIds?.length === 1 && isSeed(asked.trackIds[0]);
    const fileGone = onlySeed && asked.jobId === status?.job_id && status?.missing > 0;
    return fileGone ? 'the file is gone' : '';
};

/**
 * Whether the answer on screen is older than the scan's results: always after a run ended,
 * and every RELOAD_EVERY_STORED new tracks while the panel has nothing to list.
 */
export const needsReload = ({ status, kind, queriedAt, storedAtQuery }) => {
    if (!status || !queriedAt || kind === 'loading') return false;
    if (isScanRunning(status)) {
        const waiting = ['no-library-vectors', 'no-track-vector', 'empty'].includes(kind);
        return waiting && Math.abs((status.stored || 0) - storedAtQuery) >= RELOAD_EVERY_STORED;
    }
    return Boolean(status.finished_at) && status.finished_at * 1000 > queriedAt;
};

// ── Playlists ────────────────────────────────────────────────────────────────

/** Playlists a track can be added to: no folders, no smart lists. */
export const normalPlaylists = (nodes) =>
    (nodes || []).flatMap((node) => [
        ...(String(node.Type) === '1' ? [node] : []),
        ...normalPlaylists(node.Children),
    ]);

/** The add route answers 200 even when it could not write. */
export const wasAdded = (response) => response?.data?.status === 'success';
