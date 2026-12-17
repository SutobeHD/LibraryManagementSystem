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
