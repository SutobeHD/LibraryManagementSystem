import { useEffect, useState } from 'react';
import { createGridHold } from './gridHold.js';

const KEYS = new Set(['Alt', 'ArrowLeft', 'ArrowRight']);

/**
 * `hold` of gridHold.js and the grid it shows right now (`{ key, items }` or null). Letting
 * go of a key ends it, and so does everything that takes the keyboard away: another track
 * (`key`), another tab of the app (`active`), another window.
 */
export function useGridHold(key, active) {
    const [preview, setPreview] = useState(null);
    const [hold] = useState(() => createGridHold(setPreview));
    useEffect(() => {
        const onKeyUp = (e) => {
            if (KEYS.has(e.key)) hold.release();
        };
        window.addEventListener('keyup', onKeyUp);
        window.addEventListener('blur', hold.release);
        document.addEventListener('visibilitychange', hold.release);
        return () => {
            window.removeEventListener('keyup', onKeyUp);
            window.removeEventListener('blur', hold.release);
            document.removeEventListener('visibilitychange', hold.release);
            hold.release();
        };
    }, [hold, key, active]);
    return [hold, preview];
}
