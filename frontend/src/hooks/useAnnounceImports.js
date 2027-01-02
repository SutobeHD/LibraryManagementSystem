/**
 * useAnnounceImports — tells the kept-alive views that a background task brought tracks
 * into the library (utils/libraryEvents.js), so the Library view lists them without a
 * page reload, and that playlists may have changed.
 *
 * Fed with the task snapshots the global progress banner already polls: that covers every
 * way in (dropped files, folders, folder scans, watched folders, SoundCloud, format swap),
 * also while the import view is closed. A file the library knew already ('Skipped',
 * 'Linked') brings no track but may have gone into a playlist: then only the playlists
 * are announced. Failed tasks announce nothing.
 *
 * Each announcement re-reads whole lists, so a batch is announced once, when its last
 * task ended — and every IMPORT_ANNOUNCE_MAX_WAIT_MS while a long one still runs.
 */
import { useEffect, useRef } from 'react';
import { announceLibraryTracksChanged, announcePlaylistsChanged } from '../utils/libraryEvents.js';
import { isAnyTaskRunning } from './useTaskPolling.js';

export const IMPORT_ANNOUNCE_MAX_WAIT_MS = 30_000;

// End states after which a playlist may hold the track.
const IN_PLAYLIST_STATES = new Set(['Completed', 'Skipped', 'Linked']);

const endedIds = (tasks) =>
    new Set(Object.keys(tasks).filter((id) => IN_PLAYLIST_STATES.has(tasks[id]?.status)));

/**
 * Watches one task endpoint: call the returned function with every `{ id: task }` snapshot.
 * The first one is the baseline — what it lists as ended is in the lists already.
 */
export const createImportWatch = ({
    announce = announceLibraryTracksChanged,
    announcePlaylists = announcePlaylistsChanged,
    now = () => Date.now(),
} = {}) => {
    let known = null;
    let waitingSince = null; // first ended task that is not announced yet
    let newTracks = false; // one of the waiting tasks brought a track

    return (tasks) => {
        if (!tasks || typeof tasks !== 'object') return;
        const ended = endedIds(tasks);
        const fresh = known === null ? [] : [...ended].filter((id) => !known.has(id));
        known = ended;
        if (fresh.length > 0) waitingSince ??= now();
        newTracks ||= fresh.some((id) => tasks[id].status === 'Completed');
        if (waitingSince === null) return;
        if (isAnyTaskRunning(tasks) && now() - waitingSince < IMPORT_ANNOUNCE_MAX_WAIT_MS) return;
        waitingSince = null;
        if (newTracks) announce();
        newTracks = false;
        announcePlaylists();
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
