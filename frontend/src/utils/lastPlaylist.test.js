/**
 * Smart Rename starts with the playlist that was open last, not with the whole library.
 * node --test frontend/src/utils/lastPlaylist.test.js
 */
import { beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';

// The module listens for the library switch as soon as it is loaded.
globalThis.window ??= new EventTarget();
const { lastPlaylistId, rememberPlaylist, startScope } = await import('./lastPlaylist.js');
const { announceLibrarySwitched, announceLibraryTracksChanged } =
    await import('./libraryEvents.js');

const LIB = 'LIB';
const playlists = [{ id: '11' }, { id: '12' }];
const scopeFor = (state) =>
    startScope({
        chosen: null,
        lastId: null,
        playlists,
        loaded: true,
        wholeLibrary: LIB,
        ...state,
    });

beforeEach(() => rememberPlaylist(null));

test('the playlist opened last is kept, as text', () => {
    assert.equal(lastPlaylistId(), null);
    rememberPlaylist('11');
    rememberPlaylist(12);
    assert.equal(lastPlaylistId(), '12');
});

test('the Collection or a deleted playlist leaves none', () => {
    rememberPlaylist('11');
    rememberPlaylist(undefined);
    assert.equal(lastPlaylistId(), null);
});

test('another library forgets it, changed tracks do not', () => {
    rememberPlaylist('11');
    announceLibraryTracksChanged([{ id: '1' }]);
    assert.equal(lastPlaylistId(), '11');
    announceLibrarySwitched('xml');
    assert.equal(lastPlaylistId(), null);
});

test('a playlist the tool offers is the start', () => {
    assert.equal(scopeFor({ lastId: '12' }), '12');
});

test('no playlist, or one the tool does not offer (folder, smart list, deleted): whole library', () => {
    assert.equal(scopeFor({}), LIB);
    assert.equal(scopeFor({ lastId: '99' }), LIB);
});

test('the start waits for the list, but only when it needs it', () => {
    const waiting = { playlists: [], loaded: false };
    assert.equal(scopeFor({ ...waiting, lastId: '12' }), '');
    assert.equal(scopeFor(waiting), LIB);
});

test('a list that failed to load ends the wait', () => {
    assert.equal(scopeFor({ lastId: '12', playlists: [], loaded: true }), LIB);
});

test('a choice stays, before and after the list arrives', () => {
    for (const loaded of [false, true]) {
        assert.equal(scopeFor({ chosen: '11', lastId: '12', loaded }), '11');
        assert.equal(scopeFor({ chosen: LIB, lastId: '12', loaded }), LIB);
    }
});
