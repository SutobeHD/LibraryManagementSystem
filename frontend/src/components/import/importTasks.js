/**
 * File rows of the import view against the backend's GET /api/import/tasks snapshot.
 *
 * Pure: the view asks which tasks still run *before* it updates its rows. Collecting that
 * inside a setState updater does not work - React runs the updater later, so the poll loop
 * saw "nothing running" after its first answer and the rows stayed at "Analyzing".
 */

import { IMPORT_TASK_LOST_AFTER_POLLS } from '../../config/constants.js';

export const LOST_TASK_TEXT = 'Status no longer available, check the library';

const TERMINAL = new Set(['Completed', 'Failed', 'Skipped']);

/** The ids out of `ids` that are still running; one the tracker does not list yet counts. */
export const runningTaskIds = (ids, tasks) =>
    new Set([...ids].filter((id) => !TERMINAL.has(tasks[id]?.status)));

/**
 * Counts, per id in `ids`, the answers in a row that did not list it. Call it once per
 * successful poll; a failed request says nothing about a task.
 *
 * Returns the new counts and `lost`: the ids to give up. The backend lists a task before it
 * hands out the id, so a missing one was finished and dropped, or the backend restarted.
 */
export const countMissing = (ids, tasks, counts = new Map()) => {
    const next = new Map();
    const lost = new Set();
    for (const id of ids) {
        if (tasks[id]) continue;
        const missed = (counts.get(id) ?? 0) + 1;
        if (missed >= IMPORT_TASK_LOST_AFTER_POLLS) lost.add(id);
        else next.set(id, missed);
    }
    return { counts: next, lost };
};

/** `row` once its task is given up: ended, but neither done nor failed. */
export const lostRow = (row) => ({ ...row, status: 'lost', error: LOST_TASK_TEXT });

// Every non-terminal stage stays "uploading": bar + spinner say "still working".
const rowStatus = (taskStatus) => {
    if (taskStatus === 'Failed') return 'error';
    return TERMINAL.has(taskStatus) ? 'success' : 'uploading'; // Skipped = in the library = done
};

/** `row` with what its task reports; unchanged while the tracker does not list the task. */
export const rowFromTask = (row, task) => {
    if (!task) return row;
    return {
        ...row,
        status: rowStatus(task.status),
        stage: task.status,
        convertedPath: task.converted_path || row.convertedPath,
        backupPath: task.backup_path || row.backupPath,
        note: task.note || row.note,
        progress: typeof task.progress === 'number' ? task.progress : row.progress,
        trackId: task.local_track_id || row.trackId,
        bpm: typeof task.bpm === 'number' ? task.bpm : row.bpm,
        totalTime: typeof task.total_time === 'number' ? task.total_time : row.totalTime,
        error: task.status === 'Failed' ? task.error || 'Import failed' : row.error,
    };
};
