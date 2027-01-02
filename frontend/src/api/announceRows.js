/** announcedWrites.js with the app's axios calls and the window event. */

import { announceLibraryTracksChanged } from '../utils/libraryEvents';
import { createRollbackAnnouncer, createRowAnnouncer } from './announcedWrites';
import { fetchLibraryTracks } from './api';

export const announceRows = createRowAnnouncer({
    fetchTracks: fetchLibraryTracks,
    announce: announceLibraryTracksChanged,
});

/** After `POST /api/library/format-swap/rollback`; the backend has its rows up to date then. */
export const announceRollback = createRollbackAnnouncer(announceRows);
