/**
 * USB Settings: which stick is preselected, and what an unregistered one says.
 * node --test frontend/src/utils/usbSettingsStick.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { defaultStickId, stickReadError } from './usbSettingsStick.js';

const NEW = { device_id: 'NEW' };
const KNOWN = { device_id: 'KNOWN' };
const AWAY = { device_id: 'AWAY' };

test('a registered connected stick is preselected before an unregistered one', () => {
    assert.equal(defaultStickId([NEW, KNOWN], [AWAY, KNOWN]), 'KNOWN');
});

test('without one: the first connected stick, then the first stored one, then none', () => {
    assert.equal(defaultStickId([NEW], [AWAY]), 'NEW');
    assert.equal(defaultStickId([], [AWAY]), 'AWAY');
    assert.equal(defaultStickId([], []), '');
});

test('an unregistered stick says so, other failures keep the reason of the backend', () => {
    const failed = (status, detail) => ({ response: { status, data: { detail } } });
    assert.match(stickReadError(failed(404, 'Profile not found')), /not registered yet/);
    assert.equal(stickReadError(failed(409, 'Stick is not connected')), 'Stick is not connected');
    assert.equal(stickReadError(new Error('x')), 'Failed to read settings from stick');
});
