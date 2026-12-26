// Texts and decisions of FileTypeRepairCard (AIFF rows stored with FileType 6 instead of 12).
// Data: GET /api/library/format-swap/file-type-repair and its `job`.

import { FILE_TYPE_REPAIR_SECONDS_PER_TRACK } from '../../config/constants.js';

const MAX_REASONS = 3;

const count = (n) => Number(n || 0).toLocaleString('en-US');
const tracks = (n) => `${count(n)} ${n === 1 ? 'track' : 'tracks'}`;

export const isJobRunning = (job) => !!job && !job.finished;

/**
 * What a poll answer means for the card. A finished job is kept even when the reload of the
 * counts fails, or the card would show "Repairing" for good. No job = the server restarted.
 */
export const afterPoll = (polled) => ({
    job: polled.job ?? null,
    reload: !isJobRunning(polled.job),
});

/** The card is only there while something can be repaired, undone or is running. */
export const isCardVisible = (scan, job) =>
    isJobRunning(job) ||
    (!!scan?.available && (scan.to_repair > 0 || scan.last_batch?.can_undo === true));

/** `other` = tracks with another code that does not fit the file; they are never changed. */
export const introText = (toRepair, other = 0) => {
    const intro = oldCodeText(toRepair);
    if (!other) return intro;
    const rest =
        other === 1
            ? '1 track has another type code that does not match its file.'
            : `${count(other)} tracks have another type code that does not match their file.`;
    return `${intro} ${rest} This repair leaves ${other === 1 ? 'it' : 'them'} as is.`;
};

const oldCodeText = (toRepair) => {
    if (!toRepair) return 'No AIFF track has the old type code.';
    const what =
        toRepair === 1
            ? '1 AIFF track is stored with an old type code.'
            : `${count(toRepair)} AIFF tracks are stored with an old type code.`;
    return `${what} Rekordbox uses 12 for AIFF, earlier versions of this app wrote 6.`;
};

/** Repair buttons for `toRepair` rows: `limit` null = all of them. */
export const repairButtons = (toRepair, trialCount) => {
    if (!toRepair) return [];
    const all = {
        limit: null,
        count: toRepair,
        label: toRepair === 1 ? 'Repair 1 track' : `Repair all ${count(toRepair)}`,
    };
    if (toRepair <= trialCount) return [all];
    const trial = {
        limit: trialCount,
        count: trialCount,
        label: `Repair ${trialCount} as a trial`,
    };
    return [trial, all];
};

const SAFETY =
    'A backup of the Rekordbox database is made first. Rekordbox must be closed. ' +
    'Only the type code changes, your audio files stay as they are.';

const duration = (n) => {
    const minutes = Math.round((n * FILE_TYPE_REPAIR_SECONDS_PER_TRACK) / 60);
    if (minutes < 1) return '';
    return ` This takes about ${minutes} ${minutes === 1 ? 'minute' : 'minutes'}.`;
};

export const repairConfirm = (n) => ({
    title: `Repair ${tracks(n)}?`,
    message: `The type code of ${tracks(n)} is set from 6 to 12.${duration(n)}\n\n${SAFETY}`,
    confirmLabel: 'Repair',
});

export const undoConfirm = (n) => ({
    title: `Undo the repair of ${tracks(n)}?`,
    message: `The type code of ${tracks(n)} is set back from 12 to 6. Tracks that changed since are left alone.${duration(n)}\n\n${SAFETY}`,
    confirmLabel: 'Undo repair',
});

export const progressText = (job) => {
    const done = job.changed + job.skipped + job.failed;
    const verb = job.kind === 'undo' ? 'Undoing' : 'Repairing';
    return `${verb} ${count(done)} of ${count(job.total)}`;
};

/**
 * The one line that sums up a finished run.
 * @returns {{ ok: boolean, text: string }}
 */
export function resultLine(job) {
    const done = job.kind === 'undo' ? 'Set back' : 'Repaired';
    const listed = job.names?.length > 0 && job.names.length === job.changed;
    const parts = [`${done} ${tracks(job.changed)}${listed ? `: ${job.names.join(', ')}` : ''}.`];
    if (job.skipped > 0) parts.push(`${count(job.skipped)} skipped.`);
    if (job.failed > 0) parts.push(`${count(job.failed)} failed.`);
    const problems = job.problems || [];
    if (problems.length > 0) {
        const more = job.skipped + job.failed - MAX_REASONS;
        const reasons = problems.slice(0, MAX_REASONS).map((p) => `${p.name} (${p.reason})`);
        parts.push(`${reasons.join('; ')}${more > 0 ? ` and ${count(more)} more` : ''}.`);
    }
    if (job.aborted) parts.push('Stopped because Rekordbox was opened. Close it and start again.');
    if (job.error) parts.push(job.error);
    return { ok: !job.aborted && !job.error && !job.failed, text: parts.join(' ') };
}
