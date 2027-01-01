/**
 * metadataFixer — HTTP surface of the metadata (artist/title) fixer.
 *
 * Routes (`app/main.py`, "METADATA FIXER"), all behind the session Bearer the shared
 * axios instance attaches:
 *
 *   GET  /api/metadata-fixer/scan        → report (pure read, writes nothing)
 *   GET  /api/metadata-fixer/scan.csv    → the report as CSV
 *   POST /api/metadata-fixer/apply       → { status, data: { job_id, total, tracks, skipped } }
 *   POST /api/metadata-fixer/revert      → { status, data: { job_id, total, run_id } }
 *   GET  /api/metadata-fixer/runs        → { runs: [...], total }
 *   GET  /api/metadata-fixer/jobs/{id}   → { status, data: job }
 *
 * Apply and revert are the only writers. Both run as background jobs; `runJob` posts
 * and polls to the end so a component awaits one promise. After the end it announces the
 * new names to the other views (announcedWrites.js), also when the page was left meanwhile.
 */

import { createJobRunner } from './announcedWrites';
import { announceRows } from './announceRows';
import api from './api';
import {
    METADATA_FIXER_MAX_POLL_FAILURES,
    METADATA_FIXER_POLL_INTERVAL_MS,
} from '../config/constants';

const HTTP_CONFLICT = 409;
// The row fields a fix or its revert changes.
const NAME_FIELDS = ['Title', 'Artist'];

const detailOf = (error) => {
    const detail = error?.response?.data?.detail;
    return typeof detail === 'string' && detail.trim() ? detail.trim() : '';
};

/** A sentence for the user: Rekordbox's 409 in plain words, else the backend detail. */
export const errorMessage = (error, fallback) => {
    const detail = detailOf(error);
    if (error?.response?.status === HTTP_CONFLICT && /rekordbox/i.test(detail)) {
        return 'Rekordbox is open and holds the library. Close Rekordbox, then try again.';
    }
    return detail || error?.message || fallback;
};

const sleep = (ms) =>
    new Promise((resolve) => {
        setTimeout(resolve, ms);
    });

export const scanLibrary = async () => (await api.get('/api/metadata-fixer/scan')).data;

export const listRuns = async () => {
    const res = await api.get('/api/metadata-fixer/runs');
    return Array.isArray(res.data?.runs) ? res.data.runs : [];
};

/** The scan as a CSV Blob (the caller saves it). */
export const fetchScanCsv = async () => {
    const res = await api.get('/api/metadata-fixer/scan.csv', { responseType: 'blob' });
    return res.data;
};

const runJob = createJobRunner({
    readJob: async (jobId) => {
        const res = await api.get(`/api/metadata-fixer/jobs/${encodeURIComponent(jobId)}`);
        return res.data?.data;
    },
    sleep: () => sleep(METADATA_FIXER_POLL_INTERVAL_MS),
    maxFailures: METADATA_FIXER_MAX_POLL_FAILURES,
});

const startJob = (path, body) => async () => (await api.post(path, body)).data?.data ?? {};

/**
 * Write the ticked findings. `items` = [{track_id, rule_id, before}] straight from the
 * scan; `reviewed` = the track count the user confirmed (required above the gate).
 * Resolves to `{start, result}` — `start` is the route's answer, `result` the job's, or
 * null when `opts.isCancelled()` says the page is gone.
 */
export const applyFixes = (items, reviewed, opts) =>
    runJob(startJob('/api/metadata-fixer/apply', { items, reviewed }), {
        ...opts,
        changed: () =>
            announceRows(
                NAME_FIELDS,
                items.map((item) => item.track_id)
            ),
    });

/** Take one run back. Its result names no tracks, so every row is announced. */
export const revertRun = (runId, opts) =>
    runJob(startJob('/api/metadata-fixer/revert', { run_id: runId }), {
        ...opts,
        changed: () => announceRows(NAME_FIELDS),
    });
