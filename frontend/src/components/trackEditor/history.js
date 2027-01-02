const LIMIT = 100;

/**
 * Undo / redo, one line per `key` (library and track), kept while the app runs. A step is
 * the state before an edit; the page uses `{ part, items }`, one line for cues and grid in
 * the order they were edited. It holds no more than that: what the server needs to accept one (rev, base token) is
 * always that of now.
 */
export function createHistory(limit = LIMIT) {
    const lines = new Map();
    const lineOf = (key) => lines.get(key) || { past: [], future: [] };

    return {
        push(key, step) {
            lines.set(key, { past: [...lineOf(key).past, step].slice(-limit), future: [] });
        },
        /** The step before the last edit, or null; `current` becomes the redo step. */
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
        /** All steps, or those of one `part`. */
        clear(key, part = null) {
            if (part === null) {
                lines.delete(key);
                return;
            }
            const others = (steps) => steps.filter((s) => s.part !== part);
            const { past, future } = lineOf(key);
            lines.set(key, { past: others(past), future: others(future) });
        },
        /** What undo and redo would answer. */
        next(key) {
            const { past, future } = lineOf(key);
            return { undo: past.at(-1) ?? null, redo: future[0] ?? null };
        },
        can(key) {
            const { past, future } = lineOf(key);
            return { undo: past.length > 0, redo: future.length > 0 };
        },
    };
}
