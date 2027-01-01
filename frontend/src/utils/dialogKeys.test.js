import test from 'node:test';
import assert from 'node:assert/strict';

import { dialogKeyAction, tabTarget } from './dialogKeys.js';

const button = (name) => {
    const el = { name };
    el.closest = (selector) => (selector === 'button' ? el : null);
    return el;
};
const close = button('close');
const cancel = button('cancel');
const confirm = button('confirm');
const outside = button('outside');
const text = { closest: () => null };
const items = [close, cancel, confirm];
const dialog = {
    contains: (el) => el === text || items.includes(el),
    querySelectorAll: () => items,
};
const press = (key, target, repeat = false) => dialogKeyAction({ key, target, repeat }, dialog);

test('Enter on a button of the dialog is left to that button', () => {
    for (const el of items) assert.equal(press('Enter', el), null);
});

test('Enter anywhere else confirms, Escape cancels, other keys do nothing', () => {
    assert.equal(press('Enter', text), 'confirm');
    assert.equal(press('Enter', outside), 'confirm');
    assert.equal(press('Enter', {}), 'confirm');
    assert.equal(press('Escape', cancel), 'cancel');
    assert.equal(press(' ', confirm), null);
});

test('with Cancel as the default button, Enter outside the buttons cancels', () => {
    const enter = (target) => dialogKeyAction({ key: 'Enter', target }, dialog, 'cancel');
    assert.equal(enter(text), 'cancel');
    assert.equal(enter(outside), 'cancel');
    assert.equal(enter(confirm), null);
});

test('a held Enter never confirms and never clicks', () => {
    for (const el of [...items, text, outside]) assert.equal(press('Enter', el, true), 'block');
});

test('Tab stays inside the dialog', () => {
    assert.equal(tabTarget(dialog, confirm, false), close);
    assert.equal(tabTarget(dialog, close, true), confirm);
    assert.equal(tabTarget(dialog, cancel, false), null);
    assert.equal(tabTarget(dialog, cancel, true), null);
    assert.equal(tabTarget(dialog, outside, false), close);
    assert.equal(tabTarget(dialog, outside, true), confirm);
    assert.equal(tabTarget(null, outside, false), null);
});
