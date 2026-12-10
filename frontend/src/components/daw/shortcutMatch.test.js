/**
 * Tests for the DAW shortcut matcher (shortcutMatch.js).
 *
 * Plain node:test — the module has no imports:
 *
 *   node --test frontend/src/components/daw/shortcutMatch.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { isTypingTarget, matches } from './shortcutMatch.js';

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
