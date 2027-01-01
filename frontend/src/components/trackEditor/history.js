const LIMIT = 100;

/**
 * Undo / redo of the cue lists, one line per `key` (library and track), kept while the app
 * runs. It holds the lists only: what the server needs to accept one (rev, base token) is
 * always that of now.
 */
export function createHistory(limit = LIMIT) {
    const lines = new Map();
    const lineOf = (key) => lines.get(key) || { past: [], future: [] };

    return {
        /** `items` is the list before an edit. */
        push(key, items) {
            lines.set(key, { past: [...lineOf(key).past, items].slice(-limit), future: [] });
        },
        /** The list before the last edit, or null; `current` becomes the redo step. */
        undo(key, current) {
            const { past, future } = lineOf(key);
            if (!past.length) return null;
            lines.set(key, { past: past.slice(0, -1), future: [current, ...future] });
            return past.at(-1);
        },
        redo(key, current) {
            const { past, future } = lineOf(key);
            if (!future.length) return null;
            lines.set(key, { past: [...past, current], future: future.slice(1) });
            return future[0];
        },
        clear(key) {
            lines.delete(key);
        },
        can(key) {
            const { past, future } = lineOf(key);
            return { undo: past.length > 0, redo: future.length > 0 };
        },
    };
}
