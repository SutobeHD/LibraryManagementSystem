// node:test — `node --test frontend/src/components/format-swap/rollbackCopy.test.js`
// PR #127 review: a mixed rollback result raised two toasts in one tick (same Date.now()
// id, the error toast vanished with the success one), and `aborted` was never shown.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { rollbackToast } from './rollbackCopy.js';

const ALL_DONE = {
    tracks_in_manifest: 2,
    tracks_done: 2,
    rows_restored: 2,
    audio_restored: 2,
    target_deleted: 2,
    skipped: [],
    aborted: false,
};

test('a clean rollback is one success toast with the counts', () => {
    assert.deepEqual(rollbackToast(ALL_DONE), {
        kind: 'success',
        message: 'Rolled back: 2 tracks, 2 originals restored, 2 converted files removed.',
    });
});

test('a mixed result is ONE error toast carrying the counts and the reasons', () => {
    const got = rollbackToast({
        ...ALL_DONE,
        rows_restored: 1,
        audio_restored: 1,
        target_deleted: 1,
        skipped: [{ id: '8', reason: 'b.m4a exists next to its backup' }],
    });
    assert.equal(got.kind, 'error');
    assert.equal(
        got.message,
        'Rolled back: 1 tracks, 1 originals restored, 1 converted files removed. ' +
            '1 track(s) not rolled back: b.m4a exists next to its backup.'
    );
});

test('an all-skipped result names no counts', () => {
    const got = rollbackToast({
        ...ALL_DONE,
        rows_restored: 0,
        audio_restored: 0,
        target_deleted: 0,
        skipped: [{ id: '7', reason: 'a.aiff changed since the batch' }],
    });
    assert.deepEqual(got, {
        kind: 'error',
        message: '1 track(s) not rolled back: a.aiff changed since the batch.',
    });
});

test('a converted file that was edited and kept is said, the track itself is back', () => {
    const kept = [{ id: '7', reason: 'a.aiff changed since the batch' }];
    const got = rollbackToast({ ...ALL_DONE, target_deleted: 0, kept });
    assert.equal(got.kind, 'info');
    assert.match(got.message, /^Rolled back: \d+ tracks, \d+ originals restored, 0 converted/);
    assert.match(got.message, / 1 converted file\(s\) kept: a\.aiff changed since the batch\.$/);
});

test('a kept file and a skipped track share the one error toast', () => {
    const got = rollbackToast({
        ...ALL_DONE,
        kept: [{ id: '7', reason: 'a.aiff changed since the batch' }],
        skipped: [{ id: '8', reason: 'row now points at b.wav' }],
    });
    assert.equal(got.kind, 'error');
    assert.match(got.message, /1 converted file\(s\) kept: a\.aiff changed since the batch\. 1 /);
    assert.match(got.message, /1 track\(s\) not rolled back: row now points at b\.wav\.$/);
});

test('more than three reasons are cut with a count', () => {
    const skipped = ['a', 'b', 'c', 'd', 'e'].map((n) => ({ id: n, reason: `${n} gone` }));
    const got = rollbackToast({
        ...ALL_DONE,
        rows_restored: 0,
        audio_restored: 0,
        target_deleted: 0,
        skipped,
    });
    assert.match(
        got.message,
        /^5 track\(s\) not rolled back: a gone; b gone; c gone \(\+2 more\)\.$/
    );
});

test('Rekordbox starting mid-rollback says how many tracks were not touched', () => {
    const got = rollbackToast({
        tracks_in_manifest: 5,
        tracks_done: 1,
        rows_restored: 0,
        audio_restored: 1,
        target_deleted: 0,
        skipped: [{ id: '1', reason: 'row not reset: Rekordbox is running' }],
        aborted: true,
    });
    assert.equal(got.kind, 'error');
    assert.match(got.message, /^Rolled back: 0 tracks, 1 originals restored/);
    assert.match(got.message, /Rollback stopped: Rekordbox is running, 4 track\(s\) untouched\./);
    assert.match(got.message, /Close it and run the rollback again\.$/);
});

test('an older backend without tracks_done counts nothing as untouched', () => {
    const got = rollbackToast({ ...ALL_DONE, tracks_done: undefined, aborted: true });
    assert.equal(got.kind, 'error');
    assert.match(got.message, /0 track\(s\) untouched/);
});
