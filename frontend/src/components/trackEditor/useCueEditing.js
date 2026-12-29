import { useCallback, useEffect, useRef } from 'react';
import { confirmModal } from '../ConfirmModal';
import { useToast } from '../ToastContext';
import { withReadonly } from './cueModel.js';
import { nameOf } from './lostEdits.js';
import { editHistory, historyKey, onEditTrouble, saveQueue } from './editorStore';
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

/**
 * What the user does to the cue list of the open track. `entry` and `editable` come from
 * useTrackEdits; `damagedRev` is the revision of a stored edit that cannot be read, or
 * null. A choice between two states is offered while the page is `active`.
 */
export function useCueEditing({
    trackId,
    title,
    library,
    entry,
    editable,
    active,
    damagedRev,
    reload,
}) {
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
        const open = saveQueue.get(library, trackId)?.conflict;
        if (!open) return;
        askedRef.current = open;
        const reason = REASONS[open.reason];
        const isOpen = () => saveQueue.get(library, trackId)?.conflict === open;
        const name = titlesRef.current.get(trackId);
        const choice = await inTurn(
            () =>
                isOpen() &&
                confirmModal({
                    title: 'Which cues and loops do you want?',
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
        if (choice) saveQueue.resolve(library, trackId, choice === 'keep', name);
        else saveQueue.postpone(library, trackId);
    }, [library, trackId]);

    // Once per conflict: closed without a choice it waits for Retry.
    useEffect(() => {
        if (active && conflict && askedRef.current !== conflict) choose();
    }, [active, conflict, choose]);

    // The open track says it in its header, every other one needs a word here.
    useEffect(
        () =>
            onEditTrouble((e) => {
                if (e.lost) return; // asked about by useLostEdits
                const shown = active && e.library === library && e.trackId === trackId;
                const name = titlesRef.current.get(e.trackId) || nameOf(e);
                if (e.status === 'refused')
                    toastRef.current.info(`"${name}" was changed elsewhere and is shown as it is`);
                else if (!shown)
                    toastRef.current.error(`Cue edits of "${name}" are not saved: ${e.message}`);
            }),
        [active, library, trackId]
    );

    const key = historyKey(library, trackId);
    const can = editHistory.can(key);

    /** `edit(items)` -> `{ items }` or `{ error }` (cueModel.js). True when it was done. */
    const change = (edit) => {
        const now = saveQueue.get(library, trackId);
        if (!editable || !now) {
            toast.error('The cues of this track cannot be edited right now');
            return false;
        }
        const { items, error } = edit(now.items);
        if (error) {
            toast.error(error);
            return false;
        }
        if (items !== now.items) {
            editHistory.push(key, now.items);
            saveQueue.edit(library, trackId, items, title);
        }
        return true;
    };

    /** `direction` is 'undo' or 'redo'. */
    const travel = (direction) => {
        const now = saveQueue.get(library, trackId);
        if (!editable || !now) return;
        const items = editHistory[direction](key, now.items);
        if (items) saveQueue.edit(library, trackId, withReadonly(items, now.items), title);
    };

    const discard = async () => {
        const sure = await inTurn(() =>
            confirmModal({
                title: 'Discard my edits',
                message:
                    'Discard your cue and loop edits for this track and show the Rekordbox state again?',
                confirmLabel: 'Discard',
                danger: true,
            })
        );
        if (!sure) return;
        if (damagedRev !== null) {
            saveQueue.discard(library, trackId, damagedRev);
            await saveQueue.flush();
            reload();
            return;
        }
        const now = saveQueue.get(library, trackId);
        if (!now) return;
        editHistory.push(key, now.items);
        saveQueue.discard(library, trackId);
    };

    /** The button or link of the status line (`action` of editStatus). */
    const act = (action) => {
        if (action === 'retry') saveQueue.retry(library, trackId);
        else if (conflict) choose();
        else saveQueue.offerNewBase(library, trackId);
    };

    return {
        change,
        discard,
        act,
        undo: () => travel('undo'),
        redo: () => travel('redo'),
        canUndo: editable && can.undo,
        canRedo: editable && can.redo,
        canDiscard:
            damagedRev !== null || (editable && (entry.dirty || entry.part?.source === 'app')),
    };
}
