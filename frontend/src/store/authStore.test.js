/**
 * Stale-token check of the 401 handler in api/api.js: a request sent before a
 * backend restart swapped the session token is resent, not latched as dead.
 * node --test frontend/src/store/authStore.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { isStaleAuthHeader, setSessionToken } from './authStore.js';

test('without a token nothing counts as stale', () => {
    setSessionToken('');
    for (const header of [undefined, '', 'Bearer old']) {
        assert.equal(isStaleAuthHeader(header), false);
    }
});

test('a header with the replaced token is stale, the current one is not', () => {
    setSessionToken('old');
    assert.equal(isStaleAuthHeader('Bearer old'), false);

    setSessionToken('new');
    assert.equal(isStaleAuthHeader('Bearer old'), true);
    assert.equal(isStaleAuthHeader('Bearer new'), false);
});

test('a request that went out without a token is stale once one exists', () => {
    setSessionToken('new');
    assert.equal(isStaleAuthHeader(undefined), true);
});
