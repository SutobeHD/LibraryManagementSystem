/**
 * node --test frontend/src/hooks/useAnnounceImports.test.js
 *
 * When a finished import makes the Library view re-read its list: once per batch, now and
 * then during a long one, never while nothing completed.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { onLibraryTracksChanged } from '../utils/libraryEvents.js';
import { IMPORT_ANNOUNCE_MAX_WAIT_MS, createImportWatch } from './useAnnounceImports.js';

const setup = () => {
    const state = { calls: 0, time: 1000 };
    state.see = createImportWatch({
        announce: () => {
            state.calls += 1;
        },
        now: () => state.time,
    });
    return state;
};
const done = { status: 'Completed' };
const busy = { status: 'Analyzing' };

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
    w.see({ old: done, a: { status: 'Failed' }, b: { status: 'Skipped' } });
    assert.equal(w.calls, 0);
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

test('by default the event the Library view listens to is sent', (t) => {
    globalThis.window = new EventTarget();
    t.after(() => delete globalThis.window);
    let heard = 0;
    onLibraryTracksChanged(() => {
        heard += 1;
    });
    const see = createImportWatch();
    see({});
    see({ a: done });
    assert.equal(heard, 1);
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
