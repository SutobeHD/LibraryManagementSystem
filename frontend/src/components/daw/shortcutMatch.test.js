/**
 * Tests for the DAW shortcut key handling (shortcutMatch.js).
 *
 * Plain node:test — the module has no imports:
 *
 *   node --test frontend/src/components/daw/shortcutMatch.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    DEFAULT_SHORTCUTS,
    dawKeyDown,
    dawKeyUp,
    isTypingTarget,
    matches,
    mergeShortcuts,
} from './shortcutMatch.js';

const key = (k, code, mods = {}) => ({
    key: k,
    code,
    ctrlKey: false,
    shiftKey: false,
    altKey: false,
    ...mods,
});

test('Ctrl+letter defaults fire: e.key is lower-case, the combo upper-case', () => {
    // Was dead: 'z' !== 'Z' and 'KeyZ' !== 'Z'.
    assert.equal(matches(key('z', 'KeyZ', { ctrlKey: true }), 'Ctrl+Z'), true);
    for (const [k, combo] of [
        ['e', 'Ctrl+E'],
        ['c', 'Ctrl+C'],
        ['v', 'Ctrl+V'],
        ['d', 'Ctrl+D'],
        ['s', 'Ctrl+S'],
        ['o', 'Ctrl+O'],
    ]) {
        assert.equal(
            matches(key(k, `Key${k.toUpperCase()}`, { ctrlKey: true }), combo),
            true,
            combo
        );
    }
});

test('a QWERTZ layout matches by the printed letter (e.key), not the key position', () => {
    assert.equal(matches(key('z', 'KeyY', { ctrlKey: true }), 'Ctrl+Z'), true);
});

test('modifiers must match exactly: redo is not undo, a bare letter is neither', () => {
    const redo = key('Z', 'KeyZ', { ctrlKey: true, shiftKey: true });
    assert.equal(matches(redo, 'Ctrl+Shift+Z'), true);
    assert.equal(matches(redo, 'Ctrl+Z'), false);
    assert.equal(matches(key('z', 'KeyZ'), 'Ctrl+Z'), false);
    assert.equal(matches(key('z', 'KeyZ', { ctrlKey: true, altKey: true }), 'Ctrl+Z'), false);
});

test('named keys and the space bar', () => {
    assert.equal(matches(key(' ', 'Space'), 'Space'), true);
    assert.equal(matches(key('ArrowLeft', 'ArrowLeft'), 'ArrowLeft'), true);
    assert.equal(matches(key('Delete', 'Delete'), 'Delete'), true);
    assert.equal(matches(key('Home', 'Home'), 'End'), false);
    assert.equal(matches(key('d', 'KeyD'), 'Delete'), false);
    assert.equal(matches(key('x', 'KeyX'), ''), false);
});

test('typing targets: form fields and contenteditable, not the page', () => {
    const field = (hit) => ({ closest: () => (hit ? {} : null), isContentEditable: false });
    assert.equal(isTypingTarget(field(true)), true);
    assert.equal(isTypingTarget(field(false)), false);
    assert.equal(isTypingTarget({ closest: () => null, isContentEditable: true }), true);
    assert.equal(isTypingTarget(null), false);
    assert.equal(isTypingTarget({}), false);
});

// A keydown on the page body (not a form field), as the window listener sees it.
const page = { closest: () => null, isContentEditable: false };
const down = (k, code, mods = {}) => ({ ...key(k, code, mods), target: page });

test('inactive view: no key reaches the hidden DAW, Ctrl+C stays a real copy', () => {
    // The DAW stays mounted after its first visit and listens on window.
    const keys = [
        down('c', 'KeyC', { ctrlKey: true }),
        down('s', 'KeyS', { ctrlKey: true }),
        down('o', 'KeyO', { ctrlKey: true }),
        down('z', 'KeyZ', { ctrlKey: true }),
        down('v', 'KeyV', { ctrlKey: true }),
        down('e', 'KeyE', { ctrlKey: true }),
        down('d', 'KeyD', { ctrlKey: true }),
        down(' ', 'Space'),
        down('Delete', 'Delete'),
        down('ArrowLeft', 'ArrowLeft'),
        down('1', 'Digit1'),
        down('Shift', 'ShiftLeft', { shiftKey: true }),
    ];
    for (const e of keys) {
        assert.equal(dawKeyDown(e, DEFAULT_SHORTCUTS, false), null, `${e.code} inactive`);
    }
    assert.deepEqual(dawKeyDown(keys[0], DEFAULT_SHORTCUTS, true), { action: 'copy' });
});

test('active view: every default binding fires its action', () => {
    const cases = [
        [down(' ', 'Space'), 'play_pause'],
        [down('Home', 'Home'), 'jump_start'],
        [down('End', 'End'), 'jump_end'],
        [down('ArrowLeft', 'ArrowLeft'), 'scrub_back'],
        [down('ArrowRight', 'ArrowRight'), 'scrub_fwd'],
        [down('e', 'KeyE', { ctrlKey: true }), 'split'],
        [down('Delete', 'Delete'), 'delete'],
        [down('z', 'KeyZ', { ctrlKey: true }), 'undo'],
        [down('Z', 'KeyZ', { ctrlKey: true, shiftKey: true }), 'redo'],
        [down('c', 'KeyC', { ctrlKey: true }), 'copy'],
        [down('v', 'KeyV', { ctrlKey: true }), 'paste'],
        [down('d', 'KeyD', { ctrlKey: true }), 'duplicate'],
        [down('s', 'KeyS', { ctrlKey: true }), 'save'],
        [down('o', 'KeyO', { ctrlKey: true }), 'open'],
    ];
    assert.equal(cases.length, Object.keys(DEFAULT_SHORTCUTS).length);
    for (const [e, action] of cases) {
        assert.deepEqual(dawKeyDown(e, DEFAULT_SHORTCUTS, true), { action }, action);
    }
});

test('active view: a form field keeps its keys', () => {
    const field = { closest: () => ({}), isContentEditable: false };
    for (const e of [
        key(' ', 'Space'),
        key('c', 'KeyC', { ctrlKey: true }),
        key('1', 'Digit1'),
        key('Shift', 'ShiftLeft', { shiftKey: true }),
    ]) {
        assert.equal(dawKeyDown({ ...e, target: field }, DEFAULT_SHORTCUTS, true), null);
    }
});

test('active view: Shift turns on slip mode, 1-8 jump to hot cues, the rest passes', () => {
    const sc = DEFAULT_SHORTCUTS;
    assert.deepEqual(dawKeyDown(down('Shift', 'ShiftLeft', { shiftKey: true }), sc, true), {
        slip: true,
    });
    assert.deepEqual(dawKeyDown(down('1', 'Digit1'), sc, true), { hotcue: 1 });
    assert.deepEqual(dawKeyDown(down('8', 'Digit8'), sc, true), { hotcue: 8 });
    assert.equal(dawKeyDown(down('9', 'Digit9'), sc, true), null);
    assert.equal(dawKeyDown(down('1', 'Digit1', { ctrlKey: true }), sc, true), null);
    assert.equal(dawKeyDown(down('x', 'KeyX'), sc, true), null);
});

test('a Ctrl+Arrow binding never scrubs; a custom binding replaces the default', () => {
    const sc = { ...DEFAULT_SHORTCUTS, scrub_back: 'Ctrl+ArrowLeft', split: 'Ctrl+K' };
    assert.equal(dawKeyDown(down('ArrowLeft', 'ArrowLeft', { ctrlKey: true }), sc, true), null);
    assert.deepEqual(dawKeyDown(down('k', 'KeyK', { ctrlKey: true }), sc, true), {
        action: 'split',
    });
    assert.equal(dawKeyDown(down('e', 'KeyE', { ctrlKey: true }), sc, true), null);
});

test('keyup: releasing the Shift that started slip mode ends it, in any view', () => {
    const shiftUp = key('Shift', 'ShiftLeft');
    assert.deepEqual(dawKeyUp(shiftUp, true), { slip: false });
    // Shift pressed outside the editor never started slip mode: nothing to end.
    assert.equal(dawKeyUp(shiftUp, false), null);
    assert.equal(dawKeyUp(key('a', 'KeyA'), true), null);
});

test('saved bindings merge onto the defaults; anything else is ignored', () => {
    const merged = mergeShortcuts({ split: 'Ctrl+K' });
    assert.equal(merged.split, 'Ctrl+K');
    assert.equal(merged.undo, 'Ctrl+Z');
    assert.equal(DEFAULT_SHORTCUTS.split, 'Ctrl+E');
    for (const bad of [undefined, null, '', 'Ctrl+K', 42, ['Ctrl+K']]) {
        assert.equal(mergeShortcuts(bad), null, String(bad));
    }
});
