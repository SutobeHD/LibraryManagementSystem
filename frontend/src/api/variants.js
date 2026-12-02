/**
 * variants — HTTP surface of the variant detector (`app/main.py`, "Variant detector").
 *
 * Every call goes through the shared axios instance (Bearer token, baseURL, 401
 * handling). The routes answer `{status: 'ok', data: {...}}`; these helpers return
 * the `data` payload.
 *
 *   GET  /api/variants/{track_id}                → {track_id, variants[], cluster | null}
 *   GET  /api/variants/stats                     → sidecar counters + last scan
 *   POST /api/variants/scan                      → {job_id, total}
 *   GET  /api/variants/scan/{job_id}             → {status, total, done, result?, error?}
 *   POST /api/variants/{track_id}/pin-canonical  → {track_id, is_canonical, canonical_track_id}
 *
 * `cluster` is null until a scan has seen the track. Writes touch only the
 * `variants.db` sidecar, never master.db or the audio files.
 */

import api from './api';
import { VARIANT_SCAN_MAX_POLL_FAILURES, VARIANT_SCAN_POLL_INTERVAL_MS } from '../config/constants';

const JOB_DONE = 'done';
const JOB_ERROR = 'error';
const HTTP_NOT_FOUND = 404;

const dataOf = (res) => res?.data?.data ?? null;

const sleep = (ms) =>
    new Promise((resolve) => {
        setTimeout(resolve, ms);
    });

/** The stored rows and the cluster of one library track. */
export const fetchTrackVariants = async (trackId) => {
    const res = await api.get(`/api/variants/${encodeURIComponent(trackId)}`);
    return dataOf(res);
};

export const fetchVariantStats = async () => dataOf(await api.get('/api/variants/stats'));

/**
 * Run a title-only scan and resolve with its summary (`variant_detector.summarize`).
 * Without `trackIds` the whole library is scanned; with them only their clusters.
 * Resolves `null` when `isCancelled()` turns true — the scan still finishes server-side.
 */
export const runVariantScan = async ({ trackIds, onProgress, isCancelled } = {}) => {
    const body = trackIds?.length ? { full: false, track_ids: trackIds } : { full: true };
    const started = dataOf(await api.post('/api/variants/scan', body));
    onProgress?.({ status: 'queued', done: 0, total: started?.total ?? 0 });
    let failures = 0;
    for (;;) {
        await sleep(VARIANT_SCAN_POLL_INTERVAL_MS);
        if (isCancelled?.()) return null;
        let job;
        try {
            job = dataOf(await api.get(`/api/variants/scan/${encodeURIComponent(started.job_id)}`));
            failures = 0;
        } catch (err) {
            if (err?.response?.status === HTTP_NOT_FOUND) {
                throw new Error('The backend lost this scan (was it restarted?).');
            }
            failures += 1;
            if (failures >= VARIANT_SCAN_MAX_POLL_FAILURES) throw err;
            continue;
        }
        if (!job) continue;
        onProgress?.(job);
        if (job.status === JOB_DONE) return job.result ?? job;
        if (job.status === JOB_ERROR) throw new Error(job.error || 'The variant scan failed.');
    }
};

/** Pin (or unpin) a track as its cluster's original; one pin per cluster. */
export const pinCanonicalVariant = async (trackId, isCanonical = true) => {
    const res = await api.post(`/api/variants/${encodeURIComponent(trackId)}/pin-canonical`, {
        is_canonical: isCanonical,
    });
    return dataOf(res);
};
