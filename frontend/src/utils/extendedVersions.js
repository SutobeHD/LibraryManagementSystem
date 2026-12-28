/**
 * Pure helpers for the longer versions of a track (EXT mark, dialog, overview): which hits
 * are shown, and every text made from numbers. No React, no axios.
 */

export const BANDS = ['high', 'medium', 'low'];

const RANK = { high: 0, medium: 1, low: 2 };

/** Texts of a band. The colours live with the components. */
export const BAND_TEXT = {
    high: { label: 'High', tip: 'Very likely a longer version of the same track' },
    medium: { label: 'Medium', tip: 'Probably a longer version, have a look' },
    low: { label: 'Low', tip: 'Doubtful, often another track' },
};

export const extBadgeTitle = (band) =>
    `Longer version known (${BAND_TEXT[band].label.toLowerCase()} confidence). Click to see it.`;

/** `m:ss`, from one hour on `h:mm:ss`; a dash without a length. */
export const lengthText = (seconds) => {
    if (!Number.isFinite(seconds) || seconds <= 0) return '—';
    const total = Math.round(seconds);
    const pad = (n) => String(n).padStart(2, '0');
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    return h ? `${h}:${pad(m)}:${pad(total % 60)}` : `${m}:${pad(total % 60)}`;
};

export const longerText = (seconds) =>
    Number.isFinite(seconds) && seconds > 0 ? `+${lengthText(seconds)}` : '';

export const hitKey = (hit) => `${hit.source}:${hit.source_id}`;

/** The hits a user wants to see, in the backend's order. */
export const visibleHits = (hits, { showLow = false, showDismissed = false } = {}) =>
    (hits ?? []).filter(
        (h) => (showLow || h.band !== 'low') && (showDismissed || h.decision !== 'dismissed')
    );

/** The hit that stands for a track: the wanted one, else the surest, library first. */
export const bestHit = (hits) => {
    const open = hits.filter((h) => h.decision !== 'dismissed');
    const pool = open.length ? open : hits;
    return pool.reduce((best, hit) => {
        if (!best) return hit;
        const wanted = (hit.decision === 'accepted') - (best.decision === 'accepted');
        if (wanted) return wanted > 0 ? hit : best;
        return RANK[hit.band] < RANK[best.band] ? hit : best;
    }, null);
};

/**
 * The rows of the overview: `{ track, hits, best }`, surest first, then by artist and title.
 * `counts` = tracks per band of their best hit, before the band and text filters.
 */
export const overviewRows = (items, { band = null, showLow, showDismissed, text = '' } = {}) => {
    const counts = { high: 0, medium: 0, low: 0 };
    const needle = text.trim().toLowerCase();
    const rows = [];
    for (const item of items ?? []) {
        const hits = visibleHits(item.hits, { showLow, showDismissed });
        const best = bestHit(hits);
        if (!best) continue;
        counts[best.band] += 1;
        if (band && best.band !== band) continue;
        if (needle && !`${item.track.artist} ${item.track.title}`.toLowerCase().includes(needle)) {
            continue;
        }
        rows.push({ track: item.track, hits, best });
    }
    const name = (row) => `${row.track.artist} ${row.track.title}`;
    rows.sort((a, b) => RANK[a.best.band] - RANK[b.best.band] || name(a).localeCompare(name(b)));
    return { rows, counts };
};

/**
 * Library rows for the track table, in the order of `rows`, each with its `extended` entry.
 * A track the library list no longer has (hidden or just removed) is left out.
 */
export const withLibraryRows = (rows, libraryTracks) => {
    const byId = new Map((libraryTracks ?? []).map((t) => [String(t.id ?? t.ID), t]));
    return rows.flatMap((row) => {
        const track = byId.get(row.track.id);
        return track ? [{ ...track, extended: row }] : [];
    });
};

export const isRunning = (job) => job?.state === 'running';

/** `{ pct, text }` of a running search. */
export const progressOf = (job, stopping = false) => {
    const pct = job.total ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0;
    const text = stopping ? 'Stopping…' : `${job.done} / ${job.total}`;
    return { pct, text };
};

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** What the last search did, in one or two sentences. Empty while it runs or without one. */
export const jobSummary = (job) => {
    if (!job || isRunning(job)) return '';
    if (job.state === 'failed') return 'The search broke off. What was found stays.';
    const asked = plural(job.calls, 'SoundCloud search', 'SoundCloud searches');
    const found = `${plural(job.found_tracks, 'track')} with a hit`;
    const head = job.state === 'stopped' ? `Stopped at ${job.done} / ${job.total}` : 'Done';
    return [`${head}: ${asked}, ${found}.`, job.note].filter(Boolean).join(' ');
};

/** A sentence for the user from a failed request. */
export const extendedErrorText = (error, fallback) => {
    const status = error?.response?.status;
    const detail = error?.response?.data?.detail;
    if (detail === 'suggestion_store_unavailable') {
        return 'The list of found versions cannot be read. Restart the app and try again.';
    }
    if (status === 409) return 'A search is already running.';
    if (status === 404 && detail === 'Track not found') {
        return 'This track is no longer in the library.';
    }
    if (status === 404 && detail === 'Hit not found') {
        return 'This version is no longer in the list. Open the track again.';
    }
    return fallback;
};

/**
 * Reads a paged list to its end: `fetchPage({ offset, limit })` → `{ total, items, ... }`.
 * The first page's other fields are kept. A track that moved to the next page between two
 * requests is listed once.
 */
export const fetchAllItems = async (fetchPage, pageMax) => {
    const first = await fetchPage({ offset: 0, limit: pageMax });
    const items = new Map(first.items.map((item) => [item.track.id, item]));
    for (let offset = pageMax; offset < first.total; offset += pageMax) {
        const page = await fetchPage({ offset, limit: pageMax });
        if (!page.items.length) break;
        page.items.forEach((item) => items.set(item.track.id, item));
    }
    return { ...first, items: [...items.values()] };
};
