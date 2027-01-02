import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import { fetchEditedTracks } from '../../api/trackEdits';
import { editedTracks } from './editorModel.js';
import { gridQueue, saveQueue } from './editorStore';

const NO_ROWS = [];
const NONE = { edited: new Map(), editedGrids: new Map(), rows: NO_ROWS };

/**
 * `edited`: tracks of the open library with a cue edit in this app, a Map of track id to
 * `{ rev, unsaved }`, the same Map until one is added or removed. `editedGrids`: the same
 * for the beatgrid edits. `rows`: all stored edits
 * as they were when the library was opened (fetchEditedTracks). `library` is the key of the
 * edits; `libraryKey` is '' while none is open and changes with every import.
 */
export function useEditedTracks(library, libraryKey) {
    const [stored, setStored] = useState({ library: '', rows: NO_ROWS });
    useEffect(() => {
        if (!library || !libraryKey) return undefined;
        const controller = new AbortController();
        fetchEditedTracks({ signal: controller.signal })
            .then((rows) => setStored({ library, rows: Array.isArray(rows) ? rows : NO_ROWS }))
            .catch((err) => {
                if (!controller.signal.aborted)
                    console.error('[TrackEditor] list of edited tracks not loaded', err);
            });
        return () => controller.abort();
    }, [library, libraryKey]);

    const marks = useSyncExternalStore(saveQueue.subscribe, () => saveQueue.marks(library));
    const gridMarks = useSyncExternalStore(gridQueue.subscribe, () => gridQueue.marks(library));
    return useMemo(() => {
        if (!library) return NONE;
        const rows = stored.library === library ? stored.rows : NO_ROWS;
        return {
            edited: editedTracks(rows, marks),
            editedGrids: editedTracks(rows, gridMarks, 'grid'),
            rows,
        };
    }, [library, stored, marks, gridMarks]);
}
