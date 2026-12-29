/**
 * useUnsavedGuard — asks before unsaved edits are replaced by another track or project.
 *
 * Every way in goes through here twice: when it is picked, and again right before HYDRATE,
 * because the editor stays usable while the new audio decodes. One question is open at a time
 * and it answers for the newest pick; everything picked before that is dropped. Nothing is
 * asked while the Studio is hidden: the pick waits until it is the visible view.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import toast from 'react-hot-toast';

import { confirmModal } from '../ConfirmModal';

// Library rows carry `path`, older .rbep-derived tracks one of the other names.
export const trackFile = (track) =>
    track.FilePath || track.filepath || track.Location || track.path || '';
export const trackId = (track) => track.TrackID || track.ID || track.id || '';

/**
 * @param {Object} opts
 * @param {{ current: Object }} opts.stateRef - Latest DAW state
 * @param {boolean} opts.active - The Studio is the visible view
 * @param {{ current: { requested: number, shown: number } }} opts.loads - See useDawProject
 * @param {{ current: Object|null }} opts.settled - The `state.project` whose edits need no
 *   question any more: discarded, or written by a save. Every edit makes a new project object.
 *   By identity, because `dirty` is still set in `stateRef` until React has rendered the save.
 * @param {() => Promise<boolean>} opts.save - True only when the project was written
 * @param {number} opts.droppedPicks - Goes up when the library its picks came from is gone
 * @param {() => void} opts.onKeep - The open project stays, whatever was picked
 */
export default function useUnsavedGuard({
    stateRef,
    active,
    loads,
    settled,
    save,
    droppedPicks,
    onKeep,
}) {
    const [asking, setAsking] = useState(false);
    const askingRef = useRef(false);
    const activeRef = useRef(active);
    const waiting = useRef(null); // { load, isTrack, resolve } of the newest load that needs an answer
    const refused = useRef(0); // loads up to this number must not replace the project any more
    const droppedTracks = useRef(0); // the same for library tracks only, not for project files
    const seenDrops = useRef(droppedPicks);
    const question = useRef(null); // AbortController of the open question

    const unsaved = useCallback(() => {
        const { sourceBuffer, project } = stateRef.current;
        return Boolean(sourceBuffer) && project.dirty && project !== settled.current;
    }, [stateRef, settled]);

    const answerWaiting = useCallback((go) => {
        const request = waiting.current;
        waiting.current = null;
        request?.resolve(go);
    }, []);

    /** The open project stays, also against loads that are still decoding. */
    const keepOpen = useCallback(() => {
        refused.current = loads.current.requested;
        answerWaiting(false);
        onKeep();
    }, [loads, answerWaiting, onKeep]);

    const ask = useCallback(async () => {
        if (askingRef.current || !waiting.current || !activeRef.current) return;
        askingRef.current = true;
        setAsking(true);
        let go = false;
        question.current = new AbortController();
        try {
            const answer =
                !unsaved() ||
                (await confirmModal({
                    title: 'Unsaved changes',
                    message: `"${stateRef.current.project.name}" has unsaved changes. Save them before something else is loaded?`,
                    confirmLabel: 'Save',
                    discardLabel: 'Discard',
                    cancelLabel: 'Cancel',
                    signal: question.current.signal,
                }));
            if (answer === 'discard') {
                settled.current = stateRef.current.project;
                go = true;
            } else if (answer) {
                const saved = !unsaved() || (await save());
                go = saved && !unsaved();
                if (saved && !go) {
                    toast.error('Changed while saving. The project stays open, nothing was loaded');
                }
            }
        } finally {
            // Answered first: a render in between must not find the load waiting and ask again.
            if (go) answerWaiting(true);
            else keepOpen();
            askingRef.current = false;
            setAsking(false);
        }
    }, [stateRef, settled, save, unsaved, answerWaiting, keepOpen]);

    useEffect(() => {
        activeRef.current = active;
        if (active) ask();
    }, [active, ask]);

    // The library is gone: its tracks do not open any more, waiting or still decoding. What is
    // open stays, also as the active track, or picking the dropped row again would load nothing.
    // Runs before the effects that pick and load, so a new pick is not hit.
    useEffect(() => {
        if (seenDrops.current === droppedPicks) return;
        seenDrops.current = droppedPicks;
        droppedTracks.current = loads.current.requested;
        onKeep();
        if (!waiting.current?.isTrack) return;
        answerWaiting(false);
        question.current?.abort();
    }, [droppedPicks, loads, answerWaiting, onKeep]);

    /** The number of a new pick in `loads`. An earlier "Discard" does not count for it. */
    const startPick = useCallback(() => {
        settled.current = null;
        loads.current.requested += 1;
        return loads.current.requested;
    }, [loads, settled]);

    /**
     * Whether `load` may replace what is open. Resolves false when the user keeps the project
     * or a newer load took over. `onWait` runs when the answer has to come from the user.
     * `isTrack`: a library track, not a project file.
     */
    const mayReplace = useCallback(
        async (load, { onWait, isTrack = false } = {}) => {
            if (load < loads.current.shown || load <= refused.current) return false;
            if (isTrack && load <= droppedTracks.current) return false;
            if (waiting.current && load < waiting.current.load) return false;
            answerWaiting(false);
            if (!unsaved()) return true;
            onWait?.();
            return new Promise((resolve) => {
                waiting.current = { load, isTrack, resolve };
                ask();
            });
        },
        [loads, unsaved, answerWaiting, ask]
    );

    /**
     * Whether a picked track is to be loaded. The track that is already open is not, except
     * with `reload` (a fresh start) and nothing unsaved.
     */
    const mayLoadTrack = useCallback(
        async (track, { reload = false } = {}) => {
            const load = startPick();
            const { sourceBuffer, trackMeta } = stateRef.current;
            const isOpen =
                Boolean(sourceBuffer) &&
                trackFile(track) === trackMeta.filepath &&
                String(trackId(track)) === String(trackMeta.id);
            if (isOpen && (!reload || unsaved())) {
                keepOpen();
                return false;
            }
            return mayReplace(load, { isTrack: true });
        },
        [stateRef, startPick, unsaved, keepOpen, mayReplace]
    );

    return { asking, startPick, mayReplace, mayLoadTrack };
}
