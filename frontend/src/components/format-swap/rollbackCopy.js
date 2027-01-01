// The one toast for a format-swap rollback result (POST /api/library/format-swap/rollback).
// One toast, not a success plus an error one: ToastContext ids are Date.now(), so two
// toasts in the same tick shared an id and the success toast's timer removed both.

const MAX_REASONS = 3;

function reasonList(entries) {
    const reasons = entries
        .slice(0, MAX_REASONS)
        .map((entry) => entry.reason)
        .join('; ');
    const more = entries.length - MAX_REASONS;
    return more > 0 ? `${reasons} (+${more} more)` : reasons;
}

/**
 * @param {object} data rollback summary from the backend
 * @returns {{ kind: 'success' | 'info' | 'error', message: string }}
 */
export function rollbackToast(data) {
    const {
        rows_restored: rows = 0,
        audio_restored: audio = 0,
        target_deleted: deleted = 0,
        skipped = [],
        kept = [],
        aborted = false,
        tracks_in_manifest: total = 0,
    } = data || {};
    const tracksDone = data?.tracks_done ?? total;
    const counts = `${rows} tracks, ${audio} originals restored, ${deleted} converted files removed`;
    // The track is back, only its converted file stays: it was edited after the batch.
    const keptNote =
        kept.length > 0 ? ` ${kept.length} converted file(s) kept: ${reasonList(kept)}.` : '';
    const done = `Rolled back: ${counts}.${keptNote}`;

    const problems = [];
    if (skipped.length > 0) {
        // Left as they are (moved or converted again since, name taken, audio gone).
        problems.push(`${skipped.length} track(s) not rolled back: ${reasonList(skipped)}.`);
    }
    if (aborted) {
        // Rekordbox started mid-rollback: the backend stopped before the rest.
        const untouched = Math.max(0, total - tracksDone);
        problems.push(
            `Rollback stopped: Rekordbox is running, ${untouched} track(s) untouched. Close it and run the rollback again.`
        );
    }
    if (problems.length === 0) {
        return { kind: kept.length > 0 ? 'info' : 'success', message: done };
    }
    const changed = rows + audio + deleted > 0 ? `${done} ` : '';
    return { kind: 'error', message: `${changed}${problems.join(' ')}` };
}
