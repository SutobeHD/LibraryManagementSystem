// Pure helpers of the app-wide context-menu system (no React, no DOM globals at import),
// so node:test can cover them. ContextMenu.jsx renders, GlobalContextMenu.jsx falls back.

export const SEPARATOR = Object.freeze({ separator: true });

const NON_TEXT_INPUT_TYPES = ['checkbox', 'radio', 'range', 'color', 'file', 'button', 'submit'];

/** A field the app-wide input menu (cut / copy / paste) serves. */
export const isTextInput = (el) =>
    !!el &&
    ((el.tagName === 'INPUT' &&
        !NON_TEXT_INPUT_TYPES.includes((el.type || 'text').toLowerCase())) ||
        el.tagName === 'TEXTAREA');

/** Right-clicks here keep the input menu: component menus step aside. */
export const isEditableTarget = (el) => isTextInput(el) || !!el?.isContentEditable;

/**
 * Drop falsy entries, separators at the start or end and runs of separators, so a
 * builder can write `cond && item` and `cond && SEPARATOR` without tidying up.
 */
export function normalizeItems(items) {
    const out = [];
    for (const item of items || []) {
        if (!item) continue;
        if (item.separator) {
            if (out.length && !out[out.length - 1].separator) out.push(item);
            continue;
        }
        out.push(item);
    }
    while (out.length && out[out.length - 1].separator) out.pop();
    return out;
}

/** Submenu entries whose label contains `query` (case-insensitive); separators drop out. */
export function filterSubmenu(children, query) {
    const q = String(query || '')
        .trim()
        .toLowerCase();
    const items = normalizeItems(children);
    if (!q) return items;
    return items.filter(
        (item) =>
            !item.separator &&
            String(item.label ?? '')
                .toLowerCase()
                .includes(q)
    );
}

/** The text a right-click on `target` should offer to copy: only a selection it lies in. */
export function selectionAt(selection, target) {
    const text = String(selection || '').trim();
    if (!text || !target || typeof selection?.containsNode !== 'function') return '';
    return selection.containsNode(target, true) ? String(selection) : '';
}

/** `copyItem(selection)` above the surface's own items when the click hit selected text. */
export const withSelectionItem = (items, selection, copyItem) =>
    selection ? [copyItem(selection), SEPARATOR, ...items] : items;

const MODAL = '[aria-modal="true"]';

/**
 * A dialog covers `surface`: it is rendered inside it, or the click bubbled out of a portal.
 * React hands a right-click inside a modal on to the view that renders the modal, so the
 * view's page menu ("Update all") would open on top of e.g. the USB format wizard.
 */
export function isCoveredByDialog(target, surface) {
    if (surface?.querySelector?.(MODAL)) return true;
    const dialog = target?.closest?.(MODAL);
    return !!dialog && !dialog.contains(surface);
}

/**
 * Whether `surface` opens its menu for a right-click on `target`. False = step aside and
 * leave the event alone: text fields keep the app-wide input menu, a dialog blocks what it
 * covers, and an empty item list leaves the click to an outer surface. `itemsOrPayload`
 * that is no array is the payload of a render-time builder.
 */
export function shouldOpen(target, surface, itemsOrPayload) {
    if (isEditableTarget(target) || isCoveredByDialog(target, surface)) return false;
    return !Array.isArray(itemsOrPayload) || normalizeItems(itemsOrPayload).length > 0;
}

/**
 * The side a flyout opens on: right of and down from its row, unless it would leave the
 * window there and the other side has more room. `anchor` = the row's bounding rect.
 */
export function flyoutSide(anchor, size, viewport, margin = 0) {
    const roomRight = viewport.width - anchor.right;
    const roomDown = viewport.height - anchor.top;
    return {
        right: roomRight >= size.width + margin || roomRight >= anchor.left,
        down: roomDown >= size.height + margin || roomDown >= anchor.bottom,
    };
}
