/**
 * Library writes that other views have to hear about (utils/libraryEvents.js): a Name
 * Fixer job, its revert and a converter rollback. The requests and the announcement are
 * handed in, so the node tests need neither axios nor a window.
 */

const HTTP_NOT_FOUND = 404;

/** Answered with a 4xx: the backend turned the request down before it wrote anything. */
const isRefused = (error) => {
    const status = error?.response?.status;
    return status >= 400 && status < 500;
};

/** `{ id, ...fields }` per library row; only the rows of `ids` when they are given. */
export const rowChanges = (rows, fields, ids) => {
    const wanted = ids && new Set(ids.map(String));
    return rows
        .map((row) => {
            const change = { id: String(row.ID ?? row.id) };
            for (const field of fields) change[field] = row[field];
            return change;
        })
        .filter((change) => !wanted || wanted.has(change.id));
};

/**
 * `(fields, ids?) => Promise`: reads the library once and announces its rows. When the
 * read fails it announces without rows, so the lists at least read themselves again.
 * Never rejects.
 */
export const createRowAnnouncer =
    ({ fetchTracks, announce }) =>
    async (fields, ids) => {
        let changes;
        try {
            changes = rowChanges((await fetchTracks()).data, fields, ids);
        } catch (e) {
            console.error('[libraryEvents] changed rows not read, announced without them', e);
        }
        announce(changes);
    };

/**
 * `(start, { changed, onProgress, isCancelled }) => Promise<{ start, result }>`: starts a
 * backend job and polls it to its end. `start()` resolves to the route's answer with the
 * `job_id`; `changed()` runs once after the end, also after an error, because a part may be
 * written by then, and never when `start` was refused (4xx). A start without an answer
 * (timeout, 5xx) may have begun the job: it is announced at once, but without a `job_id`
 * nobody can wait for its end, so rows written later stay old.
 *
 * A caller that is gone (`isCancelled`) gets no more progress and `result: null`, but the
 * job is still watched: it goes on writing, and the other views are still there.
 */
export const createJobRunner = ({ readJob, sleep, maxFailures }) => {
    const watch = async (jobId, onProgress) => {
        let failures = 0;
        for (;;) {
            await sleep();
            let job;
            try {
                job = await readJob(jobId);
                failures = 0;
            } catch (e) {
                if (e?.response?.status === HTTP_NOT_FOUND) {
                    throw new Error('The backend lost this job (was it restarted?).', { cause: e });
                }
                failures += 1;
                if (failures >= maxFailures) throw e;
                continue;
            }
            if (!job) continue;
            onProgress(job);
            if (job.status === 'done') return job.result ?? {};
            if (job.status === 'error') throw new Error(job.error || 'The job failed.');
        }
    };

    return async (startJob, { changed, onProgress, isCancelled }) => {
        const isGone = () => Boolean(isCancelled?.());
        let start;
        try {
            start = await startJob();
        } catch (e) {
            if (!isRefused(e)) await changed();
            throw e;
        }
        let result;
        try {
            result = await watch(start.job_id, (job) => {
                if (!isGone()) onProgress?.(job);
            });
        } catch (e) {
            if (!isGone()) throw e;
            console.error('[libraryEvents] job failed after its page was left', e);
        } finally {
            await changed();
        }
        return { start, result: isGone() ? null : result };
    };
};

/**
 * `(error?) => Promise`: to be called once after the rollback request, with its error if it
 * failed. Silent after a refusal; after a timeout or a 5xx a part may be rolled back.
 */
export const createRollbackAnnouncer = (announceRows) => async (error) => {
    if (isRefused(error)) return;
    await announceRows(['path', 'Bitrate', 'SampleRate']);
};
