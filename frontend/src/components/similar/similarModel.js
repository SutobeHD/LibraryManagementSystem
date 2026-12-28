// Logic of the "Ähnliche Tracks" panel: which state it shows and every text in it. Pure, so
// node:test covers it. The API answers in English; the sentences translated here come from
// app/recommender_similar.py, app/track_vector_builder.py, app/track_vector_backfill.py and
// app/main.py (similarModel.test.js fails when one of them changes there). Anything unknown is shown as the API wrote it.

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
    if (seconds < 60) return 'noch unter 1 Min.';
    const minutes = Math.round(seconds / 60);
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return `noch etwa ${[h && `${h} Std.`, m && `${m} Min.`].filter(Boolean).join(' ')}`;
};

const tracks = (n) => `${n} ${n === 1 ? 'Track' : 'Tracks'}`;

// ── Reasons and notes ────────────────────────────────────────────────────────

const SOUND_LABEL = {
    timbre: 'Klang',
    harmony: 'Harmonien',
    brightness: 'Helligkeit',
    dynamics: 'Lautheit und Dynamik',
};

const SOUND_LEVEL = [
    ['very similar ', 'sehr ähnlich'],
    ['roughly similar ', 'entfernt ähnlich'],
    ['similar ', 'ähnlich'],
];

const REASON_START = [
    ['same tempo', 'Gleiches Tempo'],
    ['close tempo', 'Nahes Tempo'],
    ['same key', 'Gleiche Tonart'],
    ['matching key', 'Passende Tonart'],
    ['same genre', 'Gleiches Genre'],
    ['shared tags', 'Gemeinsame Tags'],
];

export const reasonText = ({ feature, text } = {}) => {
    const raw = String(text || '');
    if (SOUND_LABEL[feature]) {
        const level = SOUND_LEVEL.find(([start]) => raw.startsWith(start));
        return level ? `${SOUND_LABEL[feature]}: ${level[1]}` : raw;
    }
    const hit = REASON_START.find(([start]) => raw.startsWith(`${start} (`));
    if (!hit) return raw;
    const values = raw.slice(hit[0].length + 1);
    // Only numbers and keys are joined by "and"; a genre may carry the word itself.
    const isPair = feature === 'tempo' || feature === 'key';
    return `${hit[1]} ${isPair ? values.replace(' and ', ' und ') : values}`;
};

export const reasonsText = (reasons) => (reasons || []).map(reasonText).join(' · ');

// API words -> [one track, several tracks]
const FILTERED = {
    'differ too much in tempo': ['weicht im Tempo zu stark ab', 'weichen im Tempo zu stark ab'],
    'differ too much in length': [
        'weicht in der Länge zu stark ab',
        'weichen in der Länge zu stark ab',
    ],
    'are by the same artist': ['ist vom selben Artist', 'sind vom selben Artist'],
    'are in a playlist with this track': [
        'steht mit diesem Track in einer Playlist',
        'stehen mit diesem Track in einer Playlist',
    ],
    'have another key': ['hat eine andere Tonart', 'haben eine andere Tonart'],
    'have too little in common': ['hat zu wenig gemeinsam', 'haben zu wenig gemeinsam'],
};
export const FILTER_PHRASES = Object.keys(FILTERED);

const UNKNOWN_WORD = { tempo: 'Tempo', length: 'Länge', key: 'Tonart' };

const filteredText = (part) => {
    const [, n, words] = part.match(/^(\d+) (.+)$/) || [];
    const german = FILTERED[words];
    return german ? `${n} ${german[n === '1' ? 0 : 1]}` : part;
};

const NOTE_RULES = [
    [
        /No similar track found: no other track has sound data\./,
        () => 'Noch kein anderer Track hat Klangdaten.',
    ],
    [
        /No similar track found: ([^.]+)\./,
        (_, parts) =>
            `Von den Tracks mit Klangdaten passt keiner: ${parts
                .split(', ')
                .map(filteredText)
                .join(', ')}.`,
    ],
    [
        /Not filtered by ([^:]+): unknown for this track\./,
        (_, names) =>
            `Nicht gefiltert nach ${names
                .split(' and ')
                .map((name) => UNKNOWN_WORD[name] || name)
                .join(' und ')}: bei diesem Track unbekannt.`,
    ],
    [
        /Only (\d+) tracks have sound data, so the comparison is rough\./,
        (_, n) =>
            `Erst ${tracks(Number(n))} mit Klangdaten, der Vergleich ist deshalb noch ungenau.`,
    ],
    [
        /The seed track has none of the weighted properties\./,
        () => 'Bei diesem Track fehlen alle Angaben für den Vergleich.',
    ],
];

export const noteText = (note) => translate(NOTE_RULES, note);

// ── Request errors and the panel state ───────────────────────────────────────

const detailOf = (error) => {
    const detail = error?.response?.data?.detail;
    return typeof detail === 'string' ? detail : '';
};

export const REKORDBOX_RUNS_DETAIL = 'Rekordbox is running. Close it before ';
export const NO_LIBRARY_DETAIL = 'No library is loaded.';

/** A readable sentence for a failed request; `fallback` when nothing better is known. */
export const requestErrorText = (error, fallback) => {
    const status = error?.response?.status;
    if (error?.code === 'ECONNABORTED') return 'Das Backend hat nicht rechtzeitig geantwortet.';
    if (!error?.response) return 'Das Backend ist nicht erreichbar.';
    if (status === 401) return 'Die Sitzung ist abgelaufen. Bitte die App neu starten.';
    if (status === 404) return 'Der Track steht nicht mehr in der Bibliothek.';
    const detail = detailOf(error);
    if (detail.startsWith(REKORDBOX_RUNS_DETAIL)) {
        return `${fallback} Rekordbox läuft gerade, bitte zuerst schließen.`;
    }
    if (detail === NO_LIBRARY_DETAIL) return `${fallback} Es ist keine Bibliothek geladen.`;
    return detail ? `${fallback} (${detail})` : fallback;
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
            text: requestErrorText(error, 'Die Suche nach ähnlichen Tracks ist fehlgeschlagen.'),
        };
    }
    if (!data) return { kind: 'loading' };
    return { kind: data.results?.length ? 'results' : 'empty' };
};

// ── Sound scan (POST/GET /api/track-vectors/backfill) ────────────────────────

const FAILURE_REASON = [
    [/^the file is gone$/, () => 'die Datei fehlt'],
    [/^the file cannot be read \((.+)\)$/, (_, why) => `die Datei ist nicht lesbar (${why})`],
    [/^audio too short$/, () => 'der Track ist zu kurz'],
    [/^only ([\d.]+) s of audible sound$/, (_, s) => `nur ${s} s hörbarer Ton`],
    [/^no sound in the file$/, () => 'die Datei enthält keinen Ton'],
    [
        /^this file makes the scan process crash$/,
        () => 'diese Datei bringt den Scan-Prozess zum Absturz',
    ],
];

const RUN_ERROR = [
    [/^The scan process keeps crashing\.$/, () => 'der Scan-Prozess stürzt immer wieder ab.'],
    [/^The scan broke off \((.+)\)\.$/, (_, why) => `unerwarteter Fehler (${why}).`],
    [/^The scan could not start \((.+)\)\.$/, (_, why) => `er konnte nicht starten (${why}).`],
];

const translate = (rules, text) =>
    rules.reduce((result, [pattern, german]) => result.replace(pattern, german), text || '');

export const failureText = (reason) => translate(FAILURE_REASON, reason);

/** Progress and result line of the scan; null when none ran since the app started. */
export const scanView = (status) => {
    if (!status || status.state === 'idle') return null;
    const { state, done = 0, total = 0, stored = 0, failed = 0, missing = 0 } = status;
    const percent = total > 0 ? Math.min(100, Math.floor((done / total) * 100)) : 0;
    const failedText = failed ? `, ${failed} ohne Ergebnis` : '';
    // Tracks whose file is gone are only counted, `failures` does not list them.
    const missingText = missing
        ? `, ${missing} ${missing === 1 ? 'Datei' : 'Dateien'} nicht gefunden`
        : '';
    if (state === 'preparing') return { percent: 0, text: 'Scan wird vorbereitet…' };
    if (state === 'stopping') return { percent, text: 'Scan wird angehalten…' };
    if (state === 'running') {
        const eta = etaText(status.eta_s);
        return {
            percent,
            text: `${done} von ${tracks(total)}${failedText}${eta ? ` · ${eta}` : ''}`,
        };
    }
    if (state === 'cancelled') {
        return {
            percent,
            text: `Scan angehalten: ${tracks(stored)} neu erfasst${failedText}${missingText}.`,
        };
    }
    if (state === 'failed') {
        return {
            percent,
            text: `Scan abgebrochen${status.error ? `: ${translate(RUN_ERROR, status.error)}` : '.'}`,
            isError: true,
        };
    }
    return {
        percent: 100,
        text: `Scan fertig: ${tracks(stored)} neu erfasst${failedText}${missingText}.`,
    };
};

/**
 * Why the last scan gave this very track no sound data; '' when it did not say.
 * `asked` = { jobId, trackIds } of the last scan started here: `missing` is only a count, so
 * it names the track when the scan was for this one alone.
 */
export const seedFailure = (status, trackId, asked) => {
    const isSeed = (id) => String(id) === String(trackId);
    const failure = (status?.failures || []).find((f) => isSeed(f.track_id));
    if (failure) return failureText(failure.reason);
    const onlySeed = asked?.trackIds?.length === 1 && isSeed(asked.trackIds[0]);
    const fileGone = onlySeed && asked.jobId === status?.job_id && status?.missing > 0;
    return fileGone ? 'die Datei fehlt' : '';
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
