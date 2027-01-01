/**
 * node --test frontend/src/api/sessionRecovery.test.js
 *
 * A backend restarted from outside the page must not leave the page on the old token:
 * a refused request is resent once with the new one, all requests share one switch,
 * and nothing is resent when there is no newer token or the library did not come back.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
    SESSION_REJECTED_DETAIL,
    createSessionRecovery,
    isSessionRejection,
} from './sessionRecovery.js';

const rejection = (status, detail) => ({ response: { status, data: { detail } } });

function setup({ page = 'old', backend = 'new', onAdopt = async () => {} } = {}) {
    const state = { page, backend, reads: 0, adopted: [] };
    state.recover = createSessionRecovery({
        readToken: async () => {
            state.reads++;
            return state.backend;
        },
        getToken: () => state.page,
        adopt: async (token) => {
            state.page = token;
            state.adopted.push(token);
            await onAdopt(state);
        },
    });
    return state;
}

test('only the 401 of require_session counts as a refused session', () => {
    assert.equal(isSessionRejection(rejection(401, 'Unauthorized')), true);
    assert.equal(isSessionRejection(rejection(401, 'auth_expired')), false);
    assert.equal(isSessionRejection(rejection(403, 'Unauthorized')), false);
    assert.equal(isSessionRejection(new Error('Network Error')), false);
    assert.equal(isSessionRejection(undefined), false);
});

test('app/auth.py still answers with that detail', () => {
    const source = readFileSync(new URL('../../../app/auth.py', import.meta.url), 'utf8');
    const details = [...source.matchAll(/status_code=401, detail="([^"]*)"/g)].map((m) => m[1]);
    assert.ok(details.length > 0);
    assert.deepEqual([...new Set(details)], [SESSION_REJECTED_DETAIL]);
});

test('a restarted backend: takes the new token and asks for a resend', async () => {
    const s = setup();
    assert.equal(await s.recover('Bearer old'), true);
    assert.deepEqual(s.adopted, ['new']);
});

test('works again after a second restart, and after a failed first token fetch', async () => {
    const s = setup({ page: '' });
    assert.equal(await s.recover(undefined), true);
    s.backend = 'newer';
    assert.equal(await s.recover('Bearer new'), true);
    assert.deepEqual(s.adopted, ['new', 'newer']);
});

test('no newer token: no switch, no resend', async () => {
    for (const backend of ['old', '']) {
        const s = setup({ backend });
        assert.equal(await s.recover('Bearer old'), false);
        assert.deepEqual(s.adopted, []);
    }
});

test('requests refused together share one switch and wait for its end', async () => {
    let release;
    const s = setup({ onAdopt: () => new Promise((resolve) => (release = resolve)) });
    let settled = 0;
    const first = s.recover('Bearer old').finally(() => settled++);
    const second = s.recover('Bearer old').finally(() => settled++);
    await new Promise((resolve) => setImmediate(resolve));
    const third = s.recover('Bearer old').finally(() => settled++);
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(settled, 0);
    release();
    assert.deepEqual(await Promise.all([first, second, third]), [true, true, true]);
    assert.equal(s.reads, 1);
    assert.deepEqual(s.adopted, ['new']);
    // Refused before, answered after the switch: resent without another read.
    assert.equal(await s.recover('Bearer old'), true);
    assert.equal(s.reads, 1);
});

test('a refused request of the switch itself does not wait for the switch', async () => {
    const s = setup({
        onAdopt: async (state) => assert.equal(await state.recover('Bearer new'), false),
    });
    assert.equal(await s.recover('Bearer old'), true);
});

test('library not restored: rejects, so nothing is resent; the next call is free', async () => {
    const s = setup({
        onAdopt: async () => {
            throw new Error('library');
        },
    });
    await assert.rejects(s.recover('Bearer old'), /library/);
    assert.equal(await s.recover('Bearer new'), false);
});
