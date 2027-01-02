import { shiftGrid } from './gridModel.js';

/**
 * A held shift button or key: every step shows at once, and only letting go is an edit,
 * so one save and one undo step. `onPreview({ key, items })` gets the grid to show, null
 * when it is over.
 */
export function createGridHold(onPreview) {
    let held = null;

    const release = () => {
        if (!held) return;
        const { start, items, change } = held;
        held = null;
        // Somebody else changed the grid meanwhile: nothing to build on.
        if (items !== start) change((now) => ({ items: now === start ? items : now }));
        onPreview(null);
    };

    return {
        /** One step of `ms` on the grid `items` of `key`; `change(edit)` does the edit later. */
        step({ key, items, ms, endMs, change }) {
            if (held && held.key !== key) release();
            held ??= { key, start: items, items, ms: 0, change };
            held.ms += ms;
            // From the start, not from the last step: what it pushed out comes back.
            held.items = held.ms ? shiftGrid(held.start, held.ms, endMs).items : held.start;
            onPreview({ key, items: held.items });
        },
        release,
    };
}
