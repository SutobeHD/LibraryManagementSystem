/**
 * The Library view and the Artist Hub re-read their lists after Smart Rename / Batch
 * Comment (PR #135 review: renamed rows kept the old path, Play said "Cannot play").
 * node --test frontend/src/utils/libraryEvents.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    LIBRARY_SWITCHED_EVENT,
    LIBRARY_TRACKS_CHANGED_EVENT,
    announceLibrarySwitched,
    announceLibraryTracksChanged,
    onLibrarySwitched,
    onLibraryTracksChanged,
    reloadOnLibraryTracksChanged,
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

test('a subscriber gets the changed rows, or an empty list when they are not known', () => {
    const heard = [];
    const stop = onLibraryTracksChanged((changes) => heard.push(changes));
    announceLibraryTracksChanged([{ id: '1', path: 'C:/new.mp3' }]);
    announceLibraryTracksChanged();
    window.dispatchEvent(new Event(LIBRARY_TRACKS_CHANGED_EVENT));
    stop();

    assert.deepEqual(heard, [[{ id: '1', path: 'C:/new.mp3' }], [], []]);
});

test('the announcement is the window event the name says', () => {
    const types = [];
    const record = (e) => types.push(e.type);
    window.addEventListener(LIBRARY_TRACKS_CHANGED_EVENT, record);
    announceLibraryTracksChanged();
    window.removeEventListener(LIBRARY_TRACKS_CHANGED_EVENT, record);

    assert.deepEqual(types, ['lms:library-tracks-changed']);
});

test('the open item is re-read on every announcement until it stops listening', () => {
    const artist = { collection_id: 'art_1', name: 'Fixer' };
    const reloaded = [];
    const stop = reloadOnLibraryTracksChanged(artist, (row) => reloaded.push(row));

    announceLibraryTracksChanged();
    announceLibraryTracksChanged();
    stop();
    announceLibraryTracksChanged();

    assert.deepEqual(reloaded, [artist, artist]);
});

test('nothing is re-read while no item is open', () => {
    const reloaded = [];
    const stopNull = reloadOnLibraryTracksChanged(null, (row) => reloaded.push(row));
    const stopUndefined = reloadOnLibraryTracksChanged(undefined, (row) => reloaded.push(row));

    announceLibraryTracksChanged();
    stopNull();
    stopUndefined();

    assert.deepEqual(reloaded, []);
});

test('a library switch is heard with its mode, and not as changed tracks', () => {
    const heard = [];
    const stopSwitch = onLibrarySwitched((mode) => heard.push(mode));
    const stopTracks = onLibraryTracksChanged(() => heard.push('tracks'));
    announceLibrarySwitched('xml');
    announceLibrarySwitched('live');
    stopSwitch();
    announceLibrarySwitched('xml');
    stopTracks();

    assert.deepEqual(heard, ['xml', 'live']);
    assert.equal(LIBRARY_SWITCHED_EVENT, 'lms:library-switched');
});
