import { useEffect } from 'react';

import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { refreshTrack } from '../../utils/trackRefresh';

// What the loader takes from a library row -> the editor's name for it (useTrackLoader.js).
const OPEN_FIELDS = { filepath: 'filepath', Title: 'title', Artist: 'artist' };
const ROW_FIELDS = ['path', 'Title', 'Artist'];

/**
 * Keeps the open track's file and names up to date when a tool of another view changed them
 * (Smart Rename, Name Fixer, converter rollback): export and save need the new path, toolbar
 * and export dialog the new names. Nothing is loaded again and the unsaved flag stays.
 */
export default function useOpenTrackRefresh({ trackMeta, dispatch, activeTrack, setActiveTrack }) {
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => {
                const fresh = refreshTrack(trackMeta, changes);
                if (fresh !== trackMeta) {
                    const payload = {};
                    for (const [from, to] of Object.entries(OPEN_FIELDS)) {
                        const value = fresh[from] === null ? '' : fresh[from];
                        if (value !== undefined && value !== trackMeta[to]) payload[to] = value;
                    }
                    if (Object.keys(payload).length > 0) {
                        dispatch({ type: 'SET_TRACK_META', payload });
                    }
                }
                // Picked, but its audio is still loading: again, with the new values.
                const id = activeTrack?.TrackID || activeTrack?.ID || activeTrack?.id;
                const picked = refreshTrack(activeTrack, changes);
                if (
                    String(id) !== String(trackMeta.id) &&
                    ROW_FIELDS.some((key) => picked?.[key] !== activeTrack?.[key])
                ) {
                    setActiveTrack(picked);
                }
            }),
        [trackMeta, activeTrack, dispatch, setActiveTrack]
    );
}
