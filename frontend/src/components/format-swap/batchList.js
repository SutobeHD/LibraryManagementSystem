// Text of the "Rollback prior batch" list (GET /api/library/format-swap/manifests).

import { formatBytes } from '../artistHub/mergeCopy.js';

/** A finished batch has nothing left to put back. */
export const canRollBack = (batch) => batch.status !== 'rolled_back';

const stateText = (batch) => {
    const missing = batch.originals_missing || 0;
    const note = missing > 0 ? ` (${missing} original${missing === 1 ? '' : 's'} not found)` : '';
    if (batch.status === 'rolled_back') {
        return batch.tracks_rolled_back > 0 ? 'rolled back' : 'nothing to roll back';
    }
    if (batch.status === 'partly_rolled_back') {
        return `partly rolled back, ${batch.tracks_open} open${note}`;
    }
    return `open${note}`;
};

/** One line per batch: when, target, tracks, scope, state, size of its database snapshot. */
export const batchLabel = (batch) =>
    [
        batch.timestamp,
        batch.target,
        `${batch.tracks} tracks`,
        batch.scope_kind,
        stateText(batch),
        `snapshot ${formatBytes(batch.snapshot_bytes) ?? 'missing'}`,
    ]
        .filter(Boolean)
        .join(' · ');

/** What all snapshots take on disk; empty when there are none. */
export const snapshotTotal = (batches) => {
    const total = formatBytes(batches.reduce((sum, b) => sum + (b.snapshot_bytes || 0), 0));
    return total ? `The database snapshots in there take ${total}; none is deleted by itself.` : '';
};
