/**
 * useAnnounceImports — tells the kept-alive views that a background task brought tracks
 * into the library (utils/libraryEvents.js), so the Library view lists them without a
 * page reload.
 *
 * Fed with the task snapshots the global progress banner already polls: that covers every
 * way in (dropped files, folders, folder scans, watched folders, SoundCloud, format swap),
 * also while the import view is closed. Nothing is announced while no task completed.
 *
 * Each announcement re-reads the whole track list, so a batch is announced once, when its
 * last task ended — and every IMPORT_ANNOUNCE_MAX_WAIT_MS while a long one still runs.
 */
import { useEffect, useRef } from 'react';
import { announceLibraryTracksChanged } from '../utils/libraryEvents.js';
import { isAnyTaskRunning } from './useTaskPolling.js';

export const IMPORT_ANNOUNCE_MAX_WAIT_MS = 30_000;

const completedIds = (tasks) =>
    new Set(Object.keys(tasks).filter((id) => tasks[id]?.status === 'Completed'));

/**
 * Watches one task endpoint: call the returned function with every `{ id: task }` snapshot.
 * The first one is the baseline — what it lists as completed is in the list already.
 */
export const createImportWatch = ({
    announce = announceLibraryTracksChanged,
    now = () => Date.now(),
} = {}) => {
    let known = null;
    let waitingSince = null; // first completed task that is not announced yet

    return (tasks) => {
        if (!tasks || typeof tasks !== 'object') return;
        const completed = completedIds(tasks);
        const isNew = known !== null && [...completed].some((id) => !known.has(id));
        known = completed;
        if (isNew && waitingSince === null) waitingSince = now();
        if (waitingSince === null) return;
        if (isAnyTaskRunning(tasks) && now() - waitingSince < IMPORT_ANNOUNCE_MAX_WAIT_MS) return;
        waitingSince = null;
        announce();
    };
};

/** `tasks`: the data of useTaskPolling for one endpoint (undefined until the first answer). */
export const useAnnounceImports = (tasks) => {
    const watchRef = useRef(null);
    useEffect(() => {
        watchRef.current ??= createImportWatch();
        watchRef.current(tasks);
    }, [tasks]);
};
