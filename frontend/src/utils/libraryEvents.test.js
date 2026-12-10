/**
 * The Library view re-reads its lists after Smart Rename / Batch Comment (PR #135
 * review: renamed rows kept the old path, Play said "Cannot play").
 * node --test frontend/src/utils/libraryEvents.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    LIBRARY_TRACKS_CHANGED_EVENT,
    announceLibraryTracksChanged,
    onLibraryTracksChanged,
} from './libraryEvents.js';

globalThis.window ??= new EventTarget();

test('every subscriber hears an announcement until it stops listening', () => {
    const heard = [];
    const stopA = onLibraryTracksChanged(() => heard.push('a'));
    const stopB = onLibraryTracksChanged(() => heard.push('b'));

    announceLibraryTracksChanged();
    stopA();
    announceLibraryTracksChanged();
    stopB();
    announceLibraryTracksChanged();

    assert.deepEqual(heard, ['a', 'b', 'b']);
});

test('the announcement is the window event the name says', () => {
    const types = [];
    const record = (e) => types.push(e.type);
    window.addEventListener(LIBRARY_TRACKS_CHANGED_EVENT, record);
    announceLibraryTracksChanged();
    window.removeEventListener(LIBRARY_TRACKS_CHANGED_EVENT, record);

    assert.deepEqual(types, ['lms:library-tracks-changed']);
});
