const FOCUSABLE = 'button:not([disabled]), input:not([disabled])';

/**
 * What a keydown means while a confirm dialog is open.
 *
 * Enter on a button of the dialog is left to that button's own click, so
 * "Cancel" cancels. Anywhere else it takes the default button. A held Enter does
 * nothing: it may still come from the button that opened the dialog.
 *
 * @param {KeyboardEvent} e
 * @param {Element|null} dialog
 * @param {'cancel'|'confirm'} defaultButton
 * @returns {'cancel'|'confirm'|'block'|null} 'block' = only preventDefault
 */
export const dialogKeyAction = (e, dialog, defaultButton = 'confirm') => {
    if (e.key === 'Escape') return 'cancel';
    if (e.key !== 'Enter') return null;
    if (e.repeat) return 'block';
    const button = e.target?.closest?.('button');
    return button && dialog?.contains(button) ? null : defaultButton;
};

/**
 * Where Tab has to go so that the focus stays in the dialog.
 *
 * @param {Element|null} dialog
 * @param {Element|null} active - the focused element
 * @param {boolean} backwards - Shift+Tab
 * @returns {Element|null} null = the browser's own next element is right
 */
export const tabTarget = (dialog, active, backwards) => {
    const items = [...(dialog?.querySelectorAll(FOCUSABLE) ?? [])];
    if (!items.length) return null;
    const first = items[0];
    const last = items[items.length - 1];
    if (!dialog.contains(active)) return backwards ? last : first;
    if (backwards) return active === first ? last : null;
    return active === last ? first : null;
};
