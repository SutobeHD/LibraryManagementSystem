import { test } from 'node:test';
import assert from 'node:assert/strict';

import { labelPlaylistsSummary } from './labelPlaylists.js';

// Answer shapes of POST /api/library/smart-playlists (app/services.py).
const answer = (over) => ({
    status: 'success',
    ok: true,
    labels_created: 0,
    labels_updated: 0,
    labels_unchanged: 0,
    tracks_added: 0,
    labels_failed: [],
    legacy_by_artist: null,
    ...over,
});

test('first run: new playlists are counted', () => {
    const s = labelPlaylistsSummary(answer({ labels_created: 3 }), 3);
    assert.equal(s.ok, true);
    assert.equal(s.text, 'Label playlists: 3 new, 0 updated (+0 tracks), 0 unchanged, 0 failed');
});

test('re-run: everything unchanged is still a success', () => {
    const s = labelPlaylistsSummary(answer({ labels_unchanged: 4 }), 3);
    assert.equal(s.ok, true);
    assert.match(s.text, /0 new, 0 updated \(\+0 tracks\), 4 unchanged, 0 failed$/);
});

test('updated playlists carry the added tracks', () => {
    const s = labelPlaylistsSummary(answer({ labels_updated: 2, tracks_added: 5 }), 3);
    assert.match(s.text, /2 updated \(\+5 tracks\)/);
});

test('failed labels make an error toast and are named (first three)', () => {
    const s = labelPlaylistsSummary(
        answer({ ok: false, status: 'error', labels_failed: ['A', 'B', 'C', 'D'] }),
        3
    );
    assert.equal(s.ok, false);
    assert.match(s.text, /4 failed \(A, B, C, …\)$/);
});

test('no label reaches the threshold: says so', () => {
    const s = labelPlaylistsSummary(answer({}), 3);
    assert.equal(s.ok, true);
    assert.match(s.text, /no label has 3\+ tracks$/);
});

test('folder not creatable: ok false without labels_failed', () => {
    const s = labelPlaylistsSummary(
        { status: 'error', ok: false, labels_created: 0, legacy_by_artist: null },
        3
    );
    assert.equal(s.ok, false);
    assert.equal(
        s.text,
        'Label playlists failed: the "Auto Playlists" folder could not be created.'
    );
});

test('old By Artist folder: noted in the same toast', () => {
    const s = labelPlaylistsSummary(
        answer({ labels_unchanged: 1, legacy_by_artist: { id: '9', playlists: 12 } }),
        3
    );
    assert.match(s.text, /1 unchanged, 0 failed\. An old "By Artist" folder with 12 playlist/);
});

test('missing body does not throw', () => {
    assert.equal(labelPlaylistsSummary(undefined, 3).ok, true);
});
