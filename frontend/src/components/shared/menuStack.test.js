// Which open context menu closes on which event. Run: node --test menuStack.test.js

import assert from 'node:assert/strict';
import test from 'node:test';

import { createMenuStack, isInputInMenu, layerZ, menusToClose, readTextFor } from './menuStack.js';

const menu = (name, ...nodes) => ({ name, contains: (node) => nodes.includes(node) });
const track = menu('track', 'track-row', 'search');
const input = menu('input', 'paste');
const both = [track, input];
const closed = (stack, type, props = {}) =>
    menusToClose(stack, { type, ...props }).map((m) => m.name);

test('Escape closes one layer at a time', () => {
    assert.deepEqual(closed(both, 'keydown', { key: 'Escape', target: 'search' }), ['input']);
    assert.deepEqual(closed([track], 'keydown', { key: 'Escape', target: 'search' }), ['track']);
    assert.deepEqual(closed(both, 'keydown', { key: 'a', target: 'search' }), []);
});

test('a click inside the top menu closes nothing, so Paste still finds its field', () => {
    assert.deepEqual(closed(both, 'mousedown', { button: 0, target: 'paste' }), []);
    assert.deepEqual(closed([track], 'mousedown', { button: 0, target: 'search' }), []);
});

test('a click elsewhere closes only the top menu', () => {
    for (const target of ['search', 'track-row', 'view']) {
        assert.deepEqual(closed(both, 'mousedown', { button: 0, target }), ['input'], target);
    }
    assert.deepEqual(closed([track], 'mousedown', { button: 0, target: 'view' }), ['track']);
});

test('a right-click outside every menu closes all, one in the lower menu only the top', () => {
    assert.deepEqual(closed(both, 'mousedown', { button: 2, target: 'view' }), ['input', 'track']);
    assert.deepEqual(closed(both, 'mousedown', { button: 2, target: 'search' }), ['input']);
    assert.deepEqual(closed([track], 'mousedown', { button: 2, target: 'track-row' }), []);
});

test('a scroll closes the menus above the scrolled one', () => {
    assert.deepEqual(closed(both, 'scroll', { target: 'view' }), ['input', 'track']);
    assert.deepEqual(closed(both, 'scroll', { target: 'track-row' }), ['input']);
    assert.deepEqual(closed(both, 'scroll', { target: 'paste' }), []);
    assert.deepEqual(closed([track], 'scroll', { target: 'track-row' }), []);
});

test('losing the window or resizing it closes all', () => {
    assert.deepEqual(closed(both, 'blur'), ['input', 'track']);
    assert.deepEqual(closed(both, 'resize'), ['input', 'track']);
    assert.deepEqual(closed([], 'blur'), []);
    // The target of both is the window, which Node.contains() refuses with a TypeError.
    const strict = {
        name: 'strict',
        contains: () => {
            throw new TypeError('not a Node');
        },
    };
    assert.deepEqual(closed([strict], 'blur'), ['strict']);
    assert.deepEqual(closed([strict], 'resize'), ['strict']);
});

test('only the menu on top gets a z-index of its own, above the flyout at 210', () => {
    assert.equal(layerZ(0), undefined);
    assert.ok(layerZ(1) > 210);
});

test('a text field in a menu is told apart from other fields and menu items', () => {
    const el = (tagName, inMenu) => ({ tagName, closest: () => (inMenu ? {} : null) });
    assert.equal(isInputInMenu(el('INPUT', true)), true);
    assert.equal(isInputInMenu(el('INPUT', false)), false);
    assert.equal(isInputInMenu(el('BUTTON', true)), false);
    assert.equal(isInputInMenu(null), false);
});

test('a paste whose field went away during the clipboard prompt is reported, not written', async () => {
    const field = { isConnected: true };
    assert.equal(await readTextFor(field, async () => 'Techno'), 'Techno');
    assert.equal(await readTextFor(field, async () => ''), '', 'an empty clipboard is no loss');
    const prompt = async () => {
        field.isConnected = false; // blur closed the track menu while the prompt was open
        return 'Techno';
    };
    assert.equal(await readTextFor(field, prompt), null);
    const denied = async () => {
        throw new Error('NotAllowedError');
    };
    await assert.rejects(readTextFor(field, denied), /NotAllowedError/);
});

// A window stand-in on node's own EventTarget; `target` is what the browser would report.
const fakeWindow = () => {
    const win = new EventTarget();
    win.document = new EventTarget();
    win.fire = (type, props) => {
        const event = new Event(type);
        for (const [key, value] of Object.entries(props)) {
            Object.defineProperty(event, key, { value });
        }
        (type === 'scroll' ? win.document : win).dispatchEvent(event);
    };
    return win;
};

test('one Escape never reaches the menu below, even if the top one leaves at once', () => {
    const win = fakeWindow();
    const stack = createMenuStack(() => win);
    const log = [];
    const open = (m) => {
        const remove = stack.push({
            ...m,
            close: () => {
                log.push(m.name);
                remove();
            },
        });
    };
    open(track);
    open(input);
    assert.equal(stack.isCovered('search'), true, 'the flyout stays while it is covered');
    assert.equal(stack.isCovered('paste'), false);

    win.fire('keydown', { key: 'Escape', target: 'search' });
    assert.deepEqual(log, ['input']);
    assert.equal(stack.isCovered('search'), false);

    win.fire('keydown', { key: 'Escape', target: 'search' });
    assert.deepEqual(log, ['input', 'track']);
    assert.equal(stack.depth(), 0);

    win.fire('keydown', { key: 'Escape', target: 'view' });
    assert.equal(log.length, 2, 'no listener is left behind');
});

test('a menu opened after all were closed listens again', () => {
    const win = fakeWindow();
    const stack = createMenuStack(() => win);
    stack.push({ ...track, close: () => {} })();
    let closes = 0;
    stack.push({ ...track, close: () => (closes += 1) });
    win.fire('mousedown', { button: 0, target: 'view' });
    win.fire('scroll', { target: 'view' });
    win.fire('scroll', { target: 'track-row' });
    assert.equal(closes, 2);
});
