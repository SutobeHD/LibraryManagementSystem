/**
 * node:test for `useToast()`'s object: every call lands in react-hot-toast.
 *
 *   node --test frontend/src/utils/appToast.test.js
 */
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { renderToString } from 'react-dom/server';
import { createElement } from 'react';
import toast, { useToasterStore } from 'react-hot-toast';
import { appToast } from './appToast.js';
import { durationFor, levelOf } from './toastRules.js';
import { TOAST_NO_DURATION_MS } from '../config/constants.js';

const stored = () => {
    let toasts;
    const Probe = () => {
        ({ toasts } = useToasterStore({ duration: TOAST_NO_DURATION_MS }));
        return null;
    };
    renderToString(createElement(Probe));
    return toasts;
};

afterEach(() => toast.remove());

test('addToast forwards text, level and time', () => {
    for (const type of ['success', 'error', 'info', 'warning']) {
        appToast.addToast(`text ${type}`, type, 1234);
        const [box] = stored();
        assert.equal(box.message, `text ${type}`);
        assert.equal(levelOf(box), type);
        assert.equal(durationFor(box), 1234);
    }
});

test('the short names use the time of their level; warning exists', () => {
    const times = { success: 3000, info: 5000, warning: 8000, error: 8000 };
    for (const [level, ms] of Object.entries(times)) {
        appToast[level]('text');
        const [box] = stored();
        assert.equal(levelOf(box), level);
        assert.equal(durationFor(box), ms);
    }
});

test('addToast without a type is an info', () => {
    appToast.addToast('text');
    assert.equal(levelOf(stored()[0]), 'info');
});
