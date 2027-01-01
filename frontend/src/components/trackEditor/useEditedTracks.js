import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { fetchEditedTracks } from '../../api/trackEdits';
import { editedTracks } from './editorModel.js';
import { saveQueue } from './editorStore';

const NONE = new Map();

/**
 * Tracks of the open library with a cue edit in this app: Map of track id to
 * `{ rev, unsaved }`, the same Map until one is added or removed. `library` is the key of
 * the edits; `libraryKey` is '' while none is open and changes with every import.
 */
export function useEditedTracks(library, libraryKey) {
    const [stored, setStored] = useState({ library: '', rows: [] });
    useEffect(() => {
        if (!library || !libraryKey) return undefined;
        const controller = new AbortController();
        fetchEditedTracks({ signal: controller.signal })
            .then((rows) => setStored({ library, rows: Array.isArray(rows) ? rows : [] }))
            .catch((err) => {
                if (!controller.signal.aborted)
                    console.error('[TrackEditor] list of edited tracks not loaded', err);
            });
        return () => controller.abort();
    }, [library, libraryKey]);

    const marks = useSyncExternalStore(saveQueue.subscribe, () => saveQueue.marks(library));
    return useMemo(
        () => (library ? editedTracks(stored.library === library ? stored.rows : [], marks) : NONE),
        [library, stored, marks]
    );
}
