import { useEffect } from 'react';
import { confirmModal } from '../ConfirmModal';
import { gridQueue, saveQueue } from './editorStore';
import { createLostEdits, createTurns } from './lostEdits.js';

/** Every dialog of the page goes through this: never one on top of another. */
export const inTurn = createTurns();

// Outlives the page: what the user keeps is not asked about again before the next start.
const lost = [
    { queue: saveQueue, what: 'cue edit' },
    { queue: gridQueue, what: 'beatgrid edit' },
].map(({ queue, what }) => ({
    queue,
    edits: createLostEdits({ queue, what, confirm: confirmModal, inTurn }),
}));

/** Asks about unsaved edits of tracks that are not in `library` any more. */
export function useLostEdits(library, active) {
    useEffect(() => {
        if (!active) return undefined;
        const stops = lost.map(({ queue, edits }) => queue.subscribe(edits.look));
        lost.forEach(({ edits }) => edits.show(library));
        return () => {
            stops.forEach((stop) => stop());
            lost.forEach(({ edits }) => edits.show(''));
        };
    }, [library, active]);
}
