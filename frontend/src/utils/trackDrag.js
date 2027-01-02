import { FOLDER_OPEN_HOLD_MS } from '../config/constants.js';

// What a track row dragged onto the playlist tree may do. During `dragover` the browser
// hides the dragged data, only its types can be read: a track is known by its own type.
export const TRACK_DRAG_TYPE = 'application/x-lms-track';

/** Is a track row being dragged (not a playlist, a folder or a file from outside)? */
export const isTrackDrag = (dataTransfer) =>
    Array.from(dataTransfer?.types ?? []).includes(TRACK_DRAG_TYPE);

/** Marks the drag as a track that can be moved in its own list or copied to a playlist. */
export const offerTrack = (dataTransfer, trackId) => {
    dataTransfer.setData(TRACK_DRAG_TYPE, String(trackId));
    dataTransfer.effectAllowed = 'copyMove';
};

// Not a folder (an entry added there cannot be removed again in the app) and not a smart
// list (its rules fill it).
const takesTracks = (node) => node.Type === '1';

/** `dragover` of a track on a tree node; returns the node's mark: 'center' (ring) or null. */
export const trackOverNode = (e, node) => {
    e.stopPropagation();
    if (!takesTracks(node)) {
        e.dataTransfer.dropEffect = 'none';
        return null;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
    return 'center';
};

/** Id of the track dropped on a tree node, null where no track may go. */
export const trackDroppedOn = (dataTransfer, node) =>
    (takesTracks(node) && dataTransfer.getData(TRACK_DRAG_TYPE)) || null;

/**
 * Opens a closed folder while a track is held over it. `start` may be called on every
 * `dragover`, the first one counts; `stop` or the end of the drag cancels the wait.
 */
export const folderHold = (openFolder) => {
    let timer = null;
    const stop = () => {
        if (timer === null) return;
        clearTimeout(timer);
        timer = null;
        document.removeEventListener('dragend', stop, true);
    };
    const start = () => {
        if (timer !== null) return;
        document.addEventListener('dragend', stop, true);
        timer = setTimeout(() => {
            stop();
            openFolder();
        }, FOLDER_OPEN_HOLD_MS);
    };
    return { start, stop };
};
