/**
 * playlistEntries: the visible row of a sorted or searched playlist -> its stored entry.
 * node --test frontend/src/utils/playlistEntries.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { planMove, positionAfterRemovals, storedPosition } from './playlistEntries.js';
import { withOverride } from './rowOverrides.js';
import { filterTracks } from './trackSearch.js';
import { sortTracks } from './trackSort.js';

const row = (id, Title, BPM) => ({ id, Title, BPM });
// Track "a" is in the playlist three times.
const playlist = () => [
    row('b', 'Beta', 150),
    row('a', 'Alpha', 140),
    row('c', 'Gamma', 130),
    row('a', 'Alpha', 140),
    row('d', 'Delta', 120),
    row('a', 'Alpha', 140),
];
const positions = (stored, visible) => visible.map((r) => storedPosition(stored, r));

test('rows clicked one after the other in the same list each hit their own entry', () => {
    for (const clicks of [
        [0, 3],
        [3, 0],
        [1, 3, 5],
        [5, 3, 1],
        [4, 0, 2, 5, 1, 3],
    ]) {
        const stored = playlist();
        const server = [...stored];
        const gone = [];
        for (const position of clicks) {
            const [removed] = server.splice(positionAfterRemovals(position, gone), 1);
            assert.equal(removed, stored[position]);
            gone.push(position);
        }
    }
});

test('in the own order every row is its own position, doubles included', () => {
    const stored = playlist();
    assert.deepEqual(positions(stored, stored), [0, 1, 2, 3, 4, 5]);
    assert.deepEqual(positions([stored[0]], [stored[0]]), [0]);
});

test('sorted: each row leads to its own entry, in both directions', () => {
    const stored = playlist();
    const up = sortTracks(stored, { key: 'BPM', direction: 'asc' });
    assert.deepEqual(positions(stored, up), [4, 2, 1, 3, 5, 0]);
    const down = sortTracks(stored, { key: 'BPM', direction: 'desc' });
    assert.deepEqual(positions(stored, down), [0, 1, 3, 5, 2, 4]);
});

test('searched, and searched plus sorted', () => {
    const stored = playlist();
    const found = filterTracks(stored, 'alpha');
    assert.deepEqual(positions(stored, found), [1, 3, 5]);
    const both = sortTracks(filterTracks(stored, 'bpm:>=130'), { key: 'Title' });
    assert.deepEqual(positions(stored, both), [1, 3, 5, 0, 2]);
});

test('a row with a pending rating is found through its original', () => {
    const stored = playlist();
    const { merged } = withOverride(new Map(), stored[3], { Rating: 4 }).get('a');
    assert.notEqual(merged, stored[3]);
    assert.equal(storedPosition(stored, merged), 3);
});

test('a row of an older load is not taken for the entry of the same track', () => {
    assert.equal(storedPosition(playlist(), playlist()[1]), -1);
});

test('a drop moves only in the own order', () => {
    const stored = playlist();
    const move = { from_index: 3, target_index: 1 }; // one double onto the other
    assert.deepEqual(planMove(stored, stored, 3, 1), move);
    assert.deepEqual(planMove(stored, sortTracks(stored, { key: null }), 3, 1), move);
    assert.deepEqual(planMove(stored, filterTracks(stored, ' '), 3, 1), move);
    assert.equal(planMove(stored, sortTracks(stored, { key: 'BPM' }), 3, 1), null);
    assert.equal(planMove(stored, filterTracks(stored, 'a'), 3, 1), null);
});
