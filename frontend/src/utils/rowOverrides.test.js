/**
 * rowOverrides: an edit made in the table survives a batch rename / comment of the same
 * row, a reload of the list still drops it.
 * node --test frontend/src/utils/rowOverrides.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { baseOf, keepOverrides, rollBackOverride, withOverride } from './rowOverrides.js';
import { refreshTracks } from './trackRefresh.js';

const rows = () => [
    { id: '1', Rating: 0, path: 'C:/1.mp3' },
    { id: '2', Rating: 2, path: 'C:/2.mp3' },
];
const RENAME = [{ id: '1', path: 'C:/A.mp3' }];

test('a rating given before a batch rename is still shown after it, with the new path', () => {
    const held = rows();
    const edited = withOverride(new Map(), held[0], { Rating: 4 });
    const next = refreshTracks(held, RENAME);
    const kept = keepOverrides(edited, next);
    assert.deepEqual(kept.get('1').merged, { id: '1', Rating: 4, path: 'C:/A.mp3' });
    assert.equal(kept.get('1').base, next[0]);
    assert.equal(baseOf(kept.get('1').merged), next[0]);
});

test('a reloaded list or a row that left it drops the edit', () => {
    const held = rows();
    const edited = withOverride(new Map(), held[0], { Rating: 4 });
    assert.equal(keepOverrides(edited, held), edited);
    assert.equal(keepOverrides(edited, rows()).size, 0);
    assert.equal(keepOverrides(edited, [held[1]]).size, 0);
});

test('a refused save is taken back, also when the row was renamed meanwhile', () => {
    const held = rows();
    const edited = withOverride(new Map(), held[0], { Rating: 4 });
    const kept = keepOverrides(edited, refreshTracks(held, RENAME));
    assert.equal(rollBackOverride(kept, held[0], { Rating: 4 }, { Rating: 0 }).size, 0);
    const newer = withOverride(kept, kept.get('1').base, { Rating: 5 });
    assert.equal(rollBackOverride(newer, held[0], { Rating: 4 }, { Rating: 0 }), newer);
    assert.equal(rollBackOverride(edited, rows()[0], { Rating: 4 }, { Rating: 0 }), edited);
});
