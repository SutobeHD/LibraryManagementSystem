import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { fetchStoredCues } from '../../api/trackEdits';
import { log } from '../../utils/log';
import { confirmModal } from '../ConfirmModal';
import { useToast } from '../ToastContext';
import { createEarlierEdits } from './earlierEdits.js';
import { leftBehind } from './editorModel.js';
import { inTurn } from './useLostEdits';

// The toasts of the mounted page.
let toasts = null;

// Outlives the page: "Not now" holds until the next start.
const earlierEdits = createEarlierEdits({
    fetchCues: fetchStoredCues,
    confirm: confirmModal,
    inTurn,
    tell: {
        info: (text) => toasts?.info(text),
        error: (text, err) => {
            log.warn(`[TrackEditor] ${text}`, err ?? '');
            toasts?.error(text);
        },
    },
});

/**
 * Offers the open track the cue edits of an earlier library entry of its file, and returns
 * the rows of `rows` that no track of the library has. `edited` is that of useEditedTracks,
 * `page` is what `offer` of earlierEdits.js reads, without `rows`.
 */
export function useEarlierEdits(page, rows, edited) {
    const toast = useToast();
    const { library, trackId, path, free } = page;
    const pageRef = useRef(null);
    useEffect(() => {
        toasts = toast;
        pageRef.current = { ...page, rows };
    });
    useEffect(
        () => () => {
            pageRef.current = { ...pageRef.current, free: false };
        },
        []
    );

    useEffect(() => {
        if (free) earlierEdits.offer(() => pageRef.current);
    }, [library, trackId, path, free, rows]);

    const taken = useSyncExternalStore(earlierEdits.subscribe, () => earlierEdits.taken(library));
    return useMemo(() => leftBehind(rows, taken, edited), [rows, taken, edited]);
}
