import { useEffect, useRef } from 'react';

import { dialogKeyAction, tabTarget } from './dialogKeys.js';

// Open dialogs, bottom to top: [{ opener }].
let open = [];
// The last dialog has closed and the focus is about to go back: { opener, timer }.
let returning = null;

const focused = () => {
    const el = globalThis.document?.activeElement;
    return el && el !== document.body ? el : null;
};

/**
 * Enter still held from the dialog would press the button that just got the focus back,
 * and reach its own key handler, so its repeats go nowhere until the key is released.
 */
const ignoreHeldEnter = () => {
    const onKey = (e) => {
        if (e.type === 'keydown' && e.key === 'Enter' && e.repeat) {
            e.preventDefault();
            e.stopPropagation();
            return;
        }
        window.removeEventListener('keydown', onKey, true);
        window.removeEventListener('keyup', onKey, true);
    };
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('keyup', onKey, true);
};

const giveBack = (opener) => {
    // Gone, or the focus already has a new place.
    if (!opener?.isConnected || focused()) return;
    ignoreHeldEnter();
    opener.focus({ preventScroll: true });
};

/** Call when a dialog opens, before it takes the focus. */
const openDialog = () => {
    const dialog = { opener: returning ? returning.opener : focused() };
    clearTimeout(returning?.timer);
    returning = null;
    open.push(dialog);
    return dialog;
};

const closeDialog = (dialog) => {
    const above = open[open.indexOf(dialog) + 1];
    open = open.filter((d) => d !== dialog);
    if (above) {
        above.opener = dialog.opener;
        return;
    }
    // Not at once: the next dialog of a queue opens right after this one, and a click beside
    // the dialog takes the focus away after its mousedown.
    const { opener } = dialog;
    const timer = setTimeout(() => {
        returning = null;
        giveBack(opener);
    }, 0);
    returning = { opener, timer };
};

/**
 * Keyboard and focus of a modal dialog, for as long as the calling component is mounted:
 * Tab stays inside, Enter and Escape work wherever the focus is, and after closing the
 * focus returns to the element that had it before.
 *
 * Call it before the effect that focuses something in the dialog, and do not use
 * `autoFocus`: that moves the focus before the opener is remembered.
 *
 * @param {{current: Element|null}} dialogRef
 * @param {{onConfirm: () => void, onCancel: () => void, defaultButton?: 'cancel'|'confirm'}} actions
 */
export const useDialogFocus = (dialogRef, { onConfirm, onCancel, defaultButton }) => {
    const self = useRef(null);

    useEffect(() => {
        const dialog = openDialog();
        self.current = dialog;
        return () => closeDialog(dialog);
    }, []);

    useEffect(() => {
        const onKey = (e) => {
            if (open[open.length - 1] !== self.current) return;
            if (e.key === 'Tab') {
                const next = tabTarget(dialogRef.current, document.activeElement, e.shiftKey);
                if (next) {
                    e.preventDefault();
                    next.focus();
                }
                return;
            }
            const action = dialogKeyAction(e, dialogRef.current, defaultButton);
            if (!action) return;
            e.stopPropagation();
            // Also for Enter that confirms: its click would go to the opener.
            e.preventDefault();
            if (action === 'cancel') onCancel();
            else if (action === 'confirm') onConfirm();
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [dialogRef, defaultButton, onConfirm, onCancel]);
};
