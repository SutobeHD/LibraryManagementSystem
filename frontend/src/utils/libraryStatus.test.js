/**
 * The top-bar track count ends at the backend's final number, not at a partial one.
 * node --test frontend/src/utils/libraryStatus.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { isStatusFinal, nextLibraryStatus } from './libraryStatus.js';

const NONE = { loaded: false, mode: 'live', tracks: 0, playlists: 0 };
const live = (tracks, loading) => ({ loaded: true, loading, mode: 'live', tracks, playlists: 9 });

/** The App's poll: asks until the status is final. */
const poll = (start, ...answers) => {
    let status = start;
    const shown = [];
    for (const answer of answers) {
        if (isStatusFinal(status)) break;
        status = nextLibraryStatus(status, answer);
        shown.push([status.loaded, status.tracks]);
    }
    return { status, shown };
};

test('a partial count with loaded=true does not end the poll', () => {
    const { status, shown } = poll(NONE, live(1453, true), live(5075, false));
    assert.equal(status.tracks, 5075);
    assert.ok(isStatusFinal(status));
    // Not loaded yet: the views would ask for half a library, the counter would show it.
    assert.deepEqual(shown[0], [false, 1453]);
});

test('a library on screen keeps its count while it is read again', () => {
    const during = nextLibraryStatus(live(5075, false), live(834, true));
    assert.equal(during.loaded, true);
    assert.equal(during.tracks, 5075);
    assert.equal(poll(during, live(5077, false)).status.tracks, 5077);
});

test('the numbers of the other library are not kept', () => {
    const xml = { loaded: true, loading: true, mode: 'xml', tracks: 834, playlists: 1 };
    assert.equal(nextLibraryStatus(live(5075, false), xml).loaded, false);
});

test('a failed load is taken as it is', () => {
    const failed = { ...NONE, loading: false };
    assert.deepEqual(nextLibraryStatus(live(5075, false), failed), failed);
    assert.equal(isStatusFinal(failed), false);
});
