// The one toast for a format-swap rollback result (POST /api/library/format-swap/rollback).
// One toast, not a success plus an error one: ToastContext ids are Date.now(), so two
// toasts in the same tick shared an id and the success toast's timer removed both.

const MAX_REASONS = 3;

/**
 * @param {object} data rollback summary from the backend
 * @returns {{ kind: 'success' | 'error', message: string }}
 */
export function rollbackToast(data) {
    const {
        rows_restored: rows = 0,
        audio_restored: audio = 0,
        target_deleted: deleted = 0,
        skipped = [],
        aborted = false,
        tracks_in_manifest: total = 0,
    } = data || {};
    const tracksDone = data?.tracks_done ?? total;
    const counts = `${rows} tracks, ${audio} originals restored, ${deleted} converted files removed`;

    const problems = [];
    if (skipped.length > 0) {
        // Left as they are (moved or converted again since, name taken, audio gone).
        const reasons = skipped
            .slice(0, MAX_REASONS)
            .map((s) => s.reason)
            .join('; ');
        const more = skipped.length > MAX_REASONS ? ` (+${skipped.length - MAX_REASONS} more)` : '';
        problems.push(`${skipped.length} track(s) not rolled back: ${reasons}${more}.`);
    }
    if (aborted) {
        // Rekordbox started mid-rollback: the backend stopped before the rest.
        const untouched = Math.max(0, total - tracksDone);
        problems.push(
            `Rollback stopped: Rekordbox is running, ${untouched} track(s) untouched. Close it and run the rollback again.`
        );
    }
    if (problems.length === 0) {
        return { kind: 'success', message: `Rolled back: ${counts}.` };
    }
    const changed = rows + audio + deleted > 0 ? `Rolled back: ${counts}. ` : '';
    return { kind: 'error', message: `${changed}${problems.join(' ')}` };
}
