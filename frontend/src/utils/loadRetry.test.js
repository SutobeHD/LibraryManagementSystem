/**
 * Library lists are asked for again when the backend was too busy to answer.
 * node --test frontend/src/utils/loadRetry.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { LIBRARY_LIST_ATTEMPTS, LIBRARY_LIST_TIMEOUT_MS } from '../config/constants.js';
import { loadListWithRetry, loadWithRetry } from './loadRetry.js';

const sleep = async () => {};
const timeout = () => Object.assign(new Error('timeout exceeded'), { code: 'ECONNABORTED' });
const answered = (status) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

/** Plays the steps in order: an Error is thrown, anything else is the answer. */
const backend = (...steps) => {
    const calls = [];
    const load = async (config) => {
        calls.push(config);
        const step = steps[Math.min(calls.length, steps.length) - 1];
        if (step instanceof Error) throw step;
        return step;
    };
    return { load, calls };
};

test('a timeout is followed by another request, and its rows arrive', async () => {
    const { load, calls } = backend(timeout(), answered(503), { data: [1, 2, 3] });
    assert.deepEqual(await loadListWithRetry(load, { sleep }), [1, 2, 3]);
    assert.equal(calls.length, 3);
    assert.equal(calls[0].timeout, LIBRARY_LIST_TIMEOUT_MS);
});

test('the last error is thrown once every attempt failed, so the view can report it', async () => {
    const { load, calls } = backend(timeout());
    await assert.rejects(loadWithRetry(load, { sleep }), /timeout exceeded/);
    assert.equal(calls.length, LIBRARY_LIST_ATTEMPTS);
});

test('a refusal and a cancelled request are not repeated', async () => {
    for (const err of [
        answered(404),
        Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' }),
    ]) {
        const { load, calls } = backend(err);
        await assert.rejects(loadWithRetry(load, { sleep }), err);
        assert.equal(calls.length, 1);
    }
});

test('nothing is delivered or repeated once the view does not wait any more', async () => {
    const failing = backend(timeout());
    assert.equal(await loadWithRetry(failing.load, { sleep, isCurrent: () => false }), null);
    assert.equal(failing.calls.length, 1);

    const late = backend({ data: [1] });
    assert.equal(await loadListWithRetry(late.load, { sleep, isCurrent: () => false }), null);

    let current = true;
    const closedWhileWaiting = backend(timeout(), { data: [1] });
    const res = await loadWithRetry(closedWhileWaiting.load, {
        isCurrent: () => current,
        sleep: async () => {
            current = false;
        },
    });
    assert.equal(res, null);
    assert.equal(closedWhileWaiting.calls.length, 1);
});

test('an answer that is no list counts as a failure', async () => {
    const { load } = backend({ data: { status: 'error' } });
    await assert.rejects(loadListWithRetry(load, { sleep }), /unexpected answer/);
});
