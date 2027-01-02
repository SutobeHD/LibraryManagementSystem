/**
 * node --test frontend/src/hooks/useAnnounceImports.test.js
 *
 * When a finished import makes the Library view re-read its list: once per batch, now and
 * then during a long one, never while nothing completed. The playlists are announced with
 * it, and alone when every file was known already.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { onLibraryTracksChanged, onPlaylistsChanged } from '../utils/libraryEvents.js';
import { IMPORT_ANNOUNCE_MAX_WAIT_MS, createImportWatch } from './useAnnounceImports.js';

const setup = () => {
    const state = { calls: 0, playlists: 0, time: 1000 };
    state.see = createImportWatch({
        announce: () => {
            state.calls += 1;
        },
        announcePlaylists: () => {
            state.playlists += 1;
        },
        now: () => state.time,
    });
    return state;
};
const done = { status: 'Completed' };
const busy = { status: 'Analyzing' };
const skipped = { status: 'Skipped' };

test('a batch is announced once, after its last task', () => {
    const w = setup();
    w.see({});
    w.see({ a: busy, b: busy });
    w.see({ a: done, b: busy });
    assert.equal(w.calls, 0);
    w.see({ a: done, b: done });
    assert.equal(w.calls, 1);
    w.see({ a: done, b: done });
    w.see({});
    assert.equal(w.calls, 1);
    assert.equal(w.playlists, 1);
});

test('an import that ends between two polls is announced, the next one too', () => {
    const w = setup();
    w.see({});
    w.see({ a: done });
    assert.equal(w.calls, 1);
    w.see({ a: done, b: done });
    assert.equal(w.calls, 2);
});

test('nothing completed, nothing announced', () => {
    const w = setup();
    w.see(undefined);
    w.see({ old: done }); // finished before the app asked for the first time
    w.see({ old: done, a: busy });
    w.see({ old: done, a: { status: 'Failed' } });
    assert.equal(w.calls, 0);
    assert.equal(w.playlists, 0);
});

test('a batch of known files announces the playlists once, and no new tracks', () => {
    for (const status of ['Skipped', 'Linked']) {
        const w = setup();
        w.see({ old: skipped }); // the baseline
        w.see({ old: skipped, a: { status }, b: busy });
        assert.equal(w.playlists, 0, 'the batch still runs');
        w.see({ old: skipped, a: { status }, b: { status } });
        w.see({ old: skipped, a: { status }, b: { status } });
        assert.deepEqual([w.calls, w.playlists], [0, 1], status);
    }
});

test('a mixed batch announces both, the next one of known files only the playlists', () => {
    const w = setup();
    w.see({});
    w.see({ a: skipped, b: busy });
    w.see({ a: skipped, b: done });
    assert.deepEqual([w.calls, w.playlists], [1, 1]);
    w.see({ a: skipped, b: done, c: skipped });
    assert.deepEqual([w.calls, w.playlists], [1, 2]);
});

test('a failed last task does not swallow the completed ones', () => {
    const w = setup();
    w.see({});
    w.see({ a: done, b: busy });
    w.see({ a: done, b: { status: 'Failed' } });
    assert.equal(w.calls, 1);
});

test('a long batch is announced every IMPORT_ANNOUNCE_MAX_WAIT_MS', () => {
    const w = setup();
    w.see({});
    w.see({ a: done, z: busy });
    w.time += IMPORT_ANNOUNCE_MAX_WAIT_MS - 1;
    w.see({ a: done, b: done, z: busy });
    assert.equal(w.calls, 0);
    w.time += 1;
    w.see({ a: done, b: done, z: busy });
    assert.equal(w.calls, 1);
    w.time += IMPORT_ANNOUNCE_MAX_WAIT_MS;
    w.see({ a: done, b: done, z: busy });
    assert.equal(w.calls, 1, 'nothing new since');
});

test('by default the events the Library view listens to are sent', (t) => {
    globalThis.window = new EventTarget();
    t.after(() => delete globalThis.window);
    let heard = 0;
    onLibraryTracksChanged(() => {
        heard += 1;
    });
    let playlists = 0;
    onPlaylistsChanged(() => {
        playlists += 1;
    });
    const see = createImportWatch();
    see({});
    see({ a: done });
    assert.deepEqual([heard, playlists], [1, 1]);
});

test('the always mounted banner watches both task lists', () => {
    const banner = readFileSync(
        new URL('../components/ImportProgressBanner.jsx', import.meta.url),
        'utf8'
    );
    assert.match(banner, /useAnnounceImports\(importTasks\)/);
    assert.match(banner, /useAnnounceImports\(scTasks\)/);
});

test('the App reads the library status again, so the sidebar count follows an import', () => {
    const lifecycle = readFileSync(new URL('./useBackendLifecycle.jsx', import.meta.url), 'utf8');
    assert.match(lifecycle, /onLibraryTracksChanged\(\(\) => checkLibraryStatus\(\)\)/);
});
