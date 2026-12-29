import { useEffect } from 'react';
import { confirmModal } from '../ConfirmModal';
import { saveQueue } from './editorStore';
import { createLostEdits, createTurns } from './lostEdits.js';

/** Every dialog of the page goes through this: never one on top of another. */
export const inTurn = createTurns();

// Outlives the page: what the user keeps is not asked about again before the next start.
const lostEdits = createLostEdits({ queue: saveQueue, confirm: confirmModal, inTurn });

/** Asks about unsaved edits of tracks that are not in `library` any more. */
export function useLostEdits(library, active) {
    useEffect(() => {
        if (!active) return undefined;
        const stop = saveQueue.subscribe(lostEdits.look);
        lostEdits.show(library);
        return () => {
            stop();
            lostEdits.show('');
        };
    }, [library, active]);
}
