// Open context menus, bottom to top (no React, no DOM globals at import, so node:test can
// cover it). More than one is open only when a right-click hits a text field inside a menu:
// the input menu then lies on the menu that owns the field, and that one has to stay, or
// the field is gone before "Einfügen" runs.

import { isTextInput } from './contextMenuModel.js';

export const MENU_SELECTOR = '[data-context-menu="true"]';

const BASE_Z = 200;
const LAYER_Z = 20; // clears the flyout (z 210) of the menu below

/** z-index for a menu opened above `depth` others; undefined = the class value stands. */
export const layerZ = (depth) => (depth > 0 ? BASE_Z + depth * LAYER_Z : undefined);

/** A text field that lives in a context menu (the search of a flyout). */
export const isInputInMenu = (el) => isTextInput(el) && !!el.closest?.(MENU_SELECTOR);

/**
 * Clipboard text for the field `el`, or null if the field is gone by the time it arrives:
 * a permission prompt can take the focus from the window, which closes the menu `el` is in.
 */
export async function readTextFor(el, readText) {
    const text = await readText();
    return el.isConnected ? text : null;
}

/**
 * The menus `event` closes, top first. `stack` = [{ contains(node) }], bottom to top.
 * Escape and a click outside the top menu take one layer. A right-click outside every menu
 * takes all: it opens another menu there. A scroll takes the menus above the scrolled one,
 * because their anchor moves; losing the window or resizing it takes all.
 */
export function menusToClose(stack, event) {
    if (!stack.length) return [];
    const topFirst = [...stack].reverse();
    // Not for blur and resize: their target is the window, and Node.contains() throws on it.
    const hitLayer = () => topFirst.findIndex((menu) => menu.contains(event.target));
    switch (event.type) {
        case 'keydown':
            return event.key === 'Escape' ? topFirst.slice(0, 1) : [];
        case 'mousedown': {
            const hit = hitLayer();
            if (hit === 0) return [];
            return event.button === 2 && hit === -1 ? topFirst : topFirst.slice(0, 1);
        }
        case 'scroll': {
            const hit = hitLayer();
            return hit === -1 ? topFirst : topFirst.slice(0, hit);
        }
        case 'blur':
        case 'resize':
            return topFirst;
        default:
            return [];
    }
}

/**
 * One set of listeners for all open menus: with one set per menu, closing the top one
 * would let the same Escape reach the menu below as the new top one.
 */
export function createMenuStack(getWindow = () => window) {
    let stack = [];
    let unlisten = null;

    const onEvent = (event) => menusToClose(stack, event).forEach((menu) => menu.close());

    const listen = () => {
        const win = getWindow();
        const doc = win.document;
        const bindings = [
            [win, 'keydown', false],
            [win, 'mousedown', true],
            [win, 'blur', false],
            [win, 'resize', false],
            [doc, 'scroll', true],
        ];
        bindings.forEach(([t, type, capture]) => t.addEventListener(type, onEvent, capture));
        return () =>
            bindings.forEach(([t, type, capture]) => t.removeEventListener(type, onEvent, capture));
    };

    return {
        depth: () => stack.length,

        /** Put `menu` ({ contains(node), close() }) on top; returns the function that removes it. */
        push(menu) {
            stack = [...stack, menu];
            if (!unlisten) unlisten = listen();
            return () => {
                stack = stack.filter((m) => m !== menu);
                if (!stack.length && unlisten) {
                    unlisten();
                    unlisten = null;
                }
            };
        },

        /** Another menu lies above the one that holds `node`. */
        isCovered(node) {
            const top = stack[stack.length - 1];
            return !!top && !top.contains(node);
        },
    };
}

export const menuStack = createMenuStack();
