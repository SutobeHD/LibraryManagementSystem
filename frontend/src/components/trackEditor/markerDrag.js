// Dragging a cue on the wave with the pointer.

const THRESHOLD_PX = 3;

// The click that ends a drag comes right after the release, in the same task. The handle
// may be gone by then, and the wave below would take it as a jump.
function swallowClick() {
    const stop = (e) => e.stopPropagation();
    window.addEventListener('click', stop, true);
    setTimeout(() => window.removeEventListener('click', stop, true), 0);
}

/**
 * Lets `handle` (a flag or triangle) drag its cue at `start` (s). A press that does not
 * move stays a click. Escape puts the cue back; nothing is reported before the release.
 *
 * `timeAt(clientX)` pointer -> time; `snap(time, free)` time -> allowed time, `free` with
 * Alt held; `show(time)` draws the cue there; `onStart` / `onEnd` frame a real drag;
 * `onDrop(time)` is the release; `onClick` a click. Returns a function that ends a running
 * drag without a result.
 */
export function makeDraggable(
    handle,
    { start, timeAt, snap, show, onStart, onEnd, onDrop, onClick }
) {
    let drag = null;
    let moved = false;

    const onKey = (e) => {
        // The page's keys rest during a drag; Alt alone would open the window menu.
        if (e.type === 'keydown') e.stopImmediatePropagation();
        if (e.key === 'Alt' || e.key === 'Escape') e.preventDefault();
        if (e.type === 'keydown' && e.key === 'Escape') cancel();
    };

    function release() {
        if (!drag) return null;
        const { at } = drag;
        drag = null;
        if (at === null) return null;
        window.removeEventListener('keydown', onKey, true);
        window.removeEventListener('keyup', onKey, true);
        show(start);
        onEnd();
        return at;
    }

    // The capture stays until the button is up: the click that follows then lands on the
    // handle, not on the wave below it.
    function cancel() {
        release();
    }

    handle.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        e.stopPropagation();
        moved = false;
        handle.setPointerCapture(e.pointerId);
        drag = { x: e.clientX, grab: timeAt(e.clientX) - start, at: null };
    });
    handle.addEventListener('pointermove', (e) => {
        if (!drag) return;
        if (drag.at === null) {
            if (Math.abs(e.clientX - drag.x) <= THRESHOLD_PX) return;
            moved = true;
            window.addEventListener('keydown', onKey, true);
            window.addEventListener('keyup', onKey, true);
            onStart();
        }
        drag.at = snap(timeAt(e.clientX) - drag.grab, e.altKey);
        show(drag.at);
    });
    handle.addEventListener('pointerup', () => {
        if (moved) swallowClick();
        const at = release();
        if (at !== null && at !== start) onDrop(at);
    });
    handle.addEventListener('pointercancel', cancel);
    handle.addEventListener('click', (e) => {
        // A click on the wave below would seek to the pointer instead of the cue.
        e.stopPropagation();
        onClick();
    });
    return cancel;
}
