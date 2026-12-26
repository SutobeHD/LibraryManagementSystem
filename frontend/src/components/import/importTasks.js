/**
 * File rows of the import view against the backend's GET /api/import/tasks snapshot.
 *
 * Pure: the view asks which tasks still run *before* it updates its rows. Collecting that
 * inside a setState updater does not work - React runs the updater later, so the poll loop
 * saw "nothing running" after its first answer and the rows stayed at "Analyzing".
 */

const TERMINAL = new Set(['Completed', 'Failed', 'Skipped']);

/** The ids out of `ids` that are still running; one the tracker does not list yet counts. */
export const runningTaskIds = (ids, tasks) =>
    new Set([...ids].filter((id) => !TERMINAL.has(tasks[id]?.status)));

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
