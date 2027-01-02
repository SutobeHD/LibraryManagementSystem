import { useCallback, useEffect, useRef } from 'react';
import { confirmModal } from '../ConfirmModal';
import { useToast } from '../ToastContext';
import { withReadonly } from './cueModel.js';
import { nameOf } from './lostEdits.js';
import { editHistory, gridQueue, historyKey, onEditTrouble, saveQueue } from './editorStore';
import { inTurn } from './useLostEdits';

const REASONS = {
    base_moved: {
        text: 'was changed in Rekordbox since your edit in this app.',
        other: 'Show the Rekordbox state',
    },
    rev: {
        text: 'was changed in another window of this app.',
        other: 'Show the other state',
    },
};

const CUES = {
    name: 'cues',
    queue: saveQueue,
    // What undo and redo bring back is as old as the step, Rekordbox's own cues are not.
    merge: withReadonly,
    question: 'Which cues and loops do you want?',
    edits: 'Cue edits',
    locked: 'The cues of this track cannot be edited right now',
};
const GRID = {
    name: 'grid',
    queue: gridQueue,
    merge: (items) => items,
    question: 'Which beatgrid do you want?',
    edits: 'Beatgrid edits',
    locked: 'The beatgrid of this track cannot be edited right now',
};

/** Edits of one part (CUES or GRID) of the open track; `entry` is its queue's record. */
function usePart(part, { trackId, title, library, entry, editable, active }) {
    const { queue } = part;
    const toast = useToast();
    const toastRef = useRef(toast);
    const askedRef = useRef(null);
    const titlesRef = useRef(new Map());
    useEffect(() => {
        toastRef.current = toast;
        if (trackId && title) titlesRef.current.set(trackId, title);
    });

    const conflict = entry?.conflict || null;
    const choose = useCallback(async () => {
        const open = part.queue.get(library, trackId)?.conflict;
        if (!open) return;
        askedRef.current = open;
        const reason = REASONS[open.reason];
        const isOpen = () => part.queue.get(library, trackId)?.conflict === open;
        const name = titlesRef.current.get(trackId);
        const choice = await inTurn(
            () =>
                isOpen() &&
                confirmModal({
                    title: part.question,
                    message: `"${name || trackId}" ${reason.text}`,
                    confirmLabel: 'Continue',
                    cancelLabel: 'Decide later',
                    options: [
                        { id: 'keep', label: 'Keep my edits' },
                        { id: 'other', label: reason.other, sub: 'Your edits here are dropped' },
                    ],
                    defaultOption: 'keep',
                })
        );
        // Settled or replaced while the dialog was open.
        if (!isOpen()) return;
        if (choice) part.queue.resolve(library, trackId, choice === 'keep', name);
        else part.queue.postpone(library, trackId);
    }, [part, library, trackId]);

    // Once per conflict: closed without a choice it waits for Retry.
    useEffect(() => {
        if (active && conflict && askedRef.current !== conflict) choose();
    }, [active, conflict, choose]);

    // The open track says it in its header, every other one needs a word here.
    useEffect(
        () =>
            onEditTrouble((e, from) => {
                if (from !== part.name) return;
                if (e.lost) return; // asked about by useLostEdits
                const shown = active && e.library === library && e.trackId === trackId;
                const name = titlesRef.current.get(e.trackId) || nameOf(e);
                if (e.status === 'refused')
                    toastRef.current.info(`"${name}" was changed elsewhere and is shown as it is`);
                else if (!shown)
                    toastRef.current.error(
                        `${part.edits} of "${name}" are not saved: ${e.message}`
                    );
            }),
        [part, active, library, trackId]
    );

    const key = historyKey(library, trackId);
    return {
        editable,
        canDiscard: editable && (entry.dirty || entry.part?.source === 'app'),

        /** `edit(items)` -> `{ items }` or `{ error }`. True when it was done. */
        change(edit) {
            const now = queue.get(library, trackId);
            if (!editable || !now) {
                toast.error(part.locked);
                return false;
            }
            const { items, error } = edit(now.items);
            if (error) {
                toast.error(error);
                return false;
            }
            if (items !== now.items) {
                editHistory.push(key, { part: part.name, items: now.items });
                queue.edit(library, trackId, items, title);
            }
            return true;
        },

        /** `direction` is 'undo' or 'redo', `step` the one of this part it leads to. */
        travel(direction, step) {
            const now = queue.get(library, trackId);
            if (!editable || !now) return;
            editHistory[direction](key, { part: part.name, items: now.items });
            queue.edit(library, trackId, part.merge(step.items, now.items), title);
        },

        discard() {
            const now = queue.get(library, trackId);
            if (!now) return;
            editHistory.push(key, { part: part.name, items: now.items });
            queue.discard(library, trackId);
        },

        decide() {
            if (conflict) choose();
            else queue.offerNewBase(library, trackId);
        },
    };
}

const askDiscard = (message) =>
    inTurn(() =>
        confirmModal({ title: 'Discard my edits', message, confirmLabel: 'Discard', danger: true })
    );

/**
 * What the user does to the cues and the beatgrid of the open track. `cues` and `grid`
 * are `{ entry, editable, damagedRev }` from useTrackEdits; `damagedRev` is the revision
 * of a stored edit while the track cannot be read, or null. A choice between two states
 * is offered while the page is `active`. Undo and redo go through both parts in the order
 * they were edited.
 */
export function useEditing({ trackId, title, library, active, cues, grid, reload }) {
    const open = { trackId, title, library, active };
    const cuePart = usePart(CUES, { ...open, entry: cues.entry, editable: cues.editable });
    const gridPart = usePart(GRID, { ...open, entry: grid.entry, editable: grid.editable });
    const parts = { cues: cuePart, grid: gridPart };

    const next = editHistory.next(historyKey(library, trackId));
    const can = (step) => !!step && parts[step.part].editable;
    const travel = (direction) => {
        // Not `next`: several key presses may come before the next render.
        const step = editHistory.next(historyKey(library, trackId))[direction];
        if (can(step)) parts[step.part].travel(direction, step);
    };

    const isDamaged = cues.damagedRev !== null || grid.damagedRev !== null;
    const discardDamaged = async () => {
        if (
            !(await askDiscard(
                grid.damagedRev === null
                    ? 'Discard your cue and loop edits for this track and show the Rekordbox state again?'
                    : 'Discard all your edits for this track, its beatgrid too, and show the Rekordbox state again?'
            ))
        )
            return;
        if (cues.damagedRev !== null) saveQueue.discard(library, trackId, cues.damagedRev);
        if (grid.damagedRev !== null) gridQueue.discard(library, trackId, grid.damagedRev);
        await Promise.all([saveQueue.flush(), gridQueue.flush()]);
        reload();
    };
    const discard = async () => {
        if (isDamaged) {
            await discardDamaged();
            return;
        }
        const sure = await askDiscard(
            'Discard your cue and loop edits for this track and show the Rekordbox state again?'
        );
        if (sure) cuePart.discard();
    };
    const discardGrid = async () => {
        const sure = await askDiscard(
            'Discard your beatgrid edits for this track and show the grid of Rekordbox again?'
        );
        if (sure) gridPart.discard();
    };

    /** The button or link of the status line (`action` and `part` of editStatus). */
    const act = ({ action, part }) => {
        if (action === 'retry') {
            saveQueue.retry(library, trackId);
            gridQueue.retry(library, trackId);
        } else {
            parts[part].decide();
        }
    };

    return {
        change: cuePart.change,
        changeGrid: gridPart.change,
        discard,
        discardGrid,
        act,
        undo: () => travel('undo'),
        redo: () => travel('redo'),
        canUndo: can(next.undo),
        canRedo: can(next.redo),
        canDiscard: isDamaged || cuePart.canDiscard,
        canDiscardGrid: gridPart.canDiscard,
    };
}
