import { useRef } from 'react';

/**
 * Click handlers of the pads and rows: `clicks(id, onClick)`, `id` null for an empty pad.
 * The first click of a double click can put another cue, or none, under the pointer (it
 * sets, clears or removes one); the second one must not act on that.
 */
export function useCueClicks(onRename) {
    const first = useRef(null);
    return (id, onClick) => ({
        onClick: (e) => {
            // 0: a key pressed the button.
            if (e.detail <= 1) first.current = id;
            else if (id === null || first.current !== id) return;
            onClick(e);
        },
        onDoubleClick: (e) => {
            if (id !== null && first.current === id && !e.shiftKey) onRename(id);
        },
    });
}
