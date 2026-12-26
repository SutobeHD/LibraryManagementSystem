// node:test — `node --test frontend/src/components/format-swap/batchList.test.js`
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { batchLabel, canRollBack, snapshotTotal } from './batchList.js';

const batch = (more) => ({
    timestamp: '20261226-010203',
    target: 'aiff',
    tracks: 3,
    scope_kind: 'playlist',
    status: 'open',
    tracks_open: 3,
    tracks_rolled_back: 0,
    originals_missing: 0,
    snapshot_bytes: 5 * 1024 * 1024,
    ...more,
});

test('the label names state and snapshot size', () => {
    assert.equal(
        batchLabel(batch()),
        '20261226-010203 · aiff · 3 tracks · playlist · open · snapshot 5.0 MB'
    );
    const partly = batch({ status: 'partly_rolled_back', tracks_open: 1, tracks_rolled_back: 2 });
    assert.match(batchLabel(partly), /· partly rolled back, 1 open ·/);
    const done = batch({ status: 'rolled_back', tracks_open: 0, tracks_rolled_back: 3 });
    assert.match(batchLabel(done), /· rolled back ·/);
    const empty = batch({ status: 'rolled_back', tracks_open: 0, tracks: 0 });
    assert.match(batchLabel(empty), /· nothing to roll back ·/);
});

test('originals that are gone and a missing snapshot are said', () => {
    assert.match(batchLabel(batch({ originals_missing: 1 })), /open \(1 original not found\)/);
    assert.match(batchLabel(batch({ snapshot_bytes: 0 })), /snapshot missing$/);
});

test('only a finished batch is not offered', () => {
    assert.equal(canRollBack(batch()), true);
    assert.equal(canRollBack(batch({ status: 'partly_rolled_back' })), true);
    assert.equal(canRollBack(batch({ status: 'rolled_back' })), false);
});

test('the total adds the snapshots up', () => {
    assert.match(snapshotTotal([batch(), batch()]), /take 10.0 MB;/);
    assert.equal(snapshotTotal([]), '');
});
