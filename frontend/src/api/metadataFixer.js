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
 * and polls to the end so a component awaits one promise.
 */

import api from './api';
import { errorCause } from '../utils/notifyError.js';
import {
    METADATA_FIXER_MAX_POLL_FAILURES,
    METADATA_FIXER_POLL_INTERVAL_MS,
} from '../config/constants';

const HTTP_CONFLICT = 409;
const HTTP_NOT_FOUND = 404;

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
    return detail || errorCause(error, fallback);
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

const pollJob = async (jobId, { onProgress, isCancelled } = {}) => {
    let failures = 0;
    for (;;) {
        await sleep(METADATA_FIXER_POLL_INTERVAL_MS);
        if (isCancelled?.()) return null;
        let job;
        try {
            const res = await api.get(`/api/metadata-fixer/jobs/${encodeURIComponent(jobId)}`);
            job = res.data?.data;
            failures = 0;
        } catch (e) {
            if (e?.response?.status === HTTP_NOT_FOUND) {
                throw new Error('The backend lost this job (was it restarted?).', { cause: e });
            }
            failures += 1;
            if (failures >= METADATA_FIXER_MAX_POLL_FAILURES) throw e;
            continue;
        }
        if (!job) continue;
        onProgress?.(job);
        if (job.status === 'done') return job.result ?? {};
        if (job.status === 'error') throw new Error(job.error || 'The job failed.');
    }
};

/**
 * Write the ticked findings. `items` = [{track_id, rule_id, before}] straight from the
 * scan; `reviewed` = the track count the user confirmed (required above the gate).
 * Resolves to `{start, result}` — `start` is the route's answer, `result` the job's.
 */
export const applyFixes = async (items, reviewed, opts) => {
    const res = await api.post('/api/metadata-fixer/apply', { items, reviewed });
    const start = res.data?.data ?? {};
    const result = await pollJob(start.job_id, opts);
    return { start, result };
};

export const revertRun = async (runId, opts) => {
    const res = await api.post('/api/metadata-fixer/revert', { run_id: runId });
    const start = res.data?.data ?? {};
    const result = await pollJob(start.job_id, opts);
    return { start, result };
};
