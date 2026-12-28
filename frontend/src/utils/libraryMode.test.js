/**
 * node:test: a library that did not open is a failure, whatever the HTTP status says.
 *
 *   node --test frontend/src/utils/libraryMode.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { openLibraryMode } from './libraryMode.js';

const answer = (data) => async () => ({ data });

test('an open library: the answer comes back, with minutes to load it', async () => {
    const calls = [];
    const post = async (...args) => {
        calls.push(args);
        return { data: { status: 'success', mode: 'live', loaded: true } };
    };
    assert.equal((await openLibraryMode(post, 'live')).mode, 'live');
    const [[url, body, { timeout }]] = calls;
    assert.deepEqual([url, body], ['/api/library/mode', { mode: 'live' }]);
    assert.ok(timeout >= 60_000);
});

test('200 with loaded: false or status: error throws', async () => {
    const unread = answer({ status: 'success', mode: 'live', loaded: false });
    await assert.rejects(openLibraryMode(unread, 'live'), /cannot be read/);
    const refused = answer({ status: 'error', mode: 'xml', loaded: true });
    await assert.rejects(openLibraryMode(refused, 'live'), /not available/);
});

test('a failed request keeps its own error', async () => {
    const down = new Error('Network Error');
    const post = async () => {
        throw down;
    };
    await assert.rejects(openLibraryMode(post, 'live'), (err) => err === down);
});
