import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { fetchTrackEdits } from '../../api/trackEdits';
import { TRACK_EDITOR_POLL_MS } from '../../config/constants';
import {
    canEditCues,
    canEditGrid,
    failedRead,
    isDiscarding,
    isSettled,
    needsPoll,
    withLocalCues,
    withLocalGrid,
} from './editorModel.js';
import { editQueues, gridQueue, saveQueue } from './editorStore';

const IDLE = { id: null, status: 'loading', edits: null, message: '' };

/**
 * Cues, loops and grid of one track (`GET /api/track-edits/{id}`), asked again every
 * 3 s while the backend still loads them. `status` is 'loading' | 'ready' | 'error';
 * a library that is only starting up (503) stays 'loading' and says so in `message`.
 * `reload` starts over; `refresh` asks again and shows the old answer until the new one
 * is there, so a playing track plays on. A backend that is gone does not take the shown
 * track away either: it is asked again until it answers.
 *
 * `edits.cues` shows what the user made here, saved or not: `entry` is the save queue's
 * record of the track in `library` (editLibraryOf; '' while none is open), or null. An
 * answer never replaces an edit that is not saved yet. `editable` is false until the cues
 * were read. `edits.grid`, `gridEntry` and `gridEditable` are the same for the beatgrid.
 */
export function useTrackEdits(trackId, active, library) {
    const [state, setState] = useState(IDLE);
    const [attempt, setAttempt] = useState(0);
    const reload = useCallback(() => {
        setState(IDLE);
        setAttempt((n) => n + 1);
    }, []);
    const refresh = useCallback(() => setAttempt((n) => n + 1), []);

    // A backend that restarts closes the library for a moment: its edits stay on screen.
    const [lastLibrary, setLastLibrary] = useState(library);
    if (library && library !== lastLibrary) setLastLibrary(library);
    const shownLibrary = library || lastLibrary;
    useEffect(() => editQueues.forEach((queue) => queue.setLibrary(library)), [library]);
    const entry = useSyncExternalStore(saveQueue.subscribe, () =>
        trackId ? saveQueue.get(shownLibrary, trackId) : null
    );
    const gridEntry = useSyncExternalStore(gridQueue.subscribe, () =>
        trackId ? gridQueue.get(shownLibrary, trackId) : null
    );

    const current = state.id === trackId ? state : IDLE;
    // A settled answer is not asked for again when the page is shown again.
    const settled = isSettled(current, attempt);

    useEffect(() => {
        if (!trackId || !active || settled) return undefined;
        const controller = new AbortController();
        let timer = null;
        let failed = false;
        const ask = async () => {
            try {
                const answer = await fetchTrackEdits(trackId, { signal: controller.signal });
                if (library && canEditCues(answer.cues))
                    saveQueue.adopt(library, trackId, answer.cues);
                if (library && canEditGrid(answer.grid))
                    gridQueue.adopt(library, trackId, answer.grid);
                failed = false;
                setState({
                    id: trackId,
                    attempt,
                    status: 'ready',
                    edits: answer,
                    message: '',
                });
                if (needsPoll(answer)) timer = setTimeout(ask, TRACK_EDITOR_POLL_MS);
            } catch (err) {
                if (controller.signal.aborted) return;
                if (!failed && err.response?.status !== 503)
                    console.error('[TrackEditor] cues and beatgrid not loaded', err);
                failed = true;
                setState((last) => failedRead(last, trackId, attempt, err));
                // An error is settled, which stops this timer.
                timer = setTimeout(ask, TRACK_EDITOR_POLL_MS);
            }
        };
        ask();
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
        // `settled` ends the polling by itself: `ask` sets no timer then.
    }, [trackId, active, settled, attempt, library]);

    const edits = useMemo(
        () => withLocalGrid(withLocalCues(current.edits, entry), gridEntry),
        [current.edits, entry, gridEntry]
    );
    const editable = !!entry && canEditCues(current.edits?.cues) && !isDiscarding(entry);
    const gridEditable =
        !!gridEntry && canEditGrid(current.edits?.grid) && !isDiscarding(gridEntry);
    return {
        ...current,
        edits,
        entry,
        gridEntry,
        library: shownLibrary,
        editable,
        gridEditable,
        reload,
        refresh,
    };
}
