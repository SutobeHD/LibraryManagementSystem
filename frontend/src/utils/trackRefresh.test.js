/**
 * trackRefresh: rows a view holds take the new path / comment after a batch, keep their
 * order, and a refreshed row can be told from a new selection.
 * node --test frontend/src/utils/trackRefresh.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { isSameListRow, isSameSelection, refreshTrack, refreshTracks } from './trackRefresh.js';

const queue = () => [
    { ID: '1', Title: 'A', Comment: 'a', path: 'C:/m/1.mp3' },
    { ID: '2', Title: 'B', Comment: 'b', path: 'C:/m/2.mp3' },
    { ID: '3', Title: 'C', Comment: 'c', path: 'C:/m/3.mp3' },
];

test('a rename moves the path of the matching rows, order and other rows stay', () => {
    const rows = queue();
    const next = refreshTracks(rows, [
        { id: '3', path: 'C:/m/C.mp3' },
        { id: '1', path: 'C:/m/A.mp3' },
        { id: '99', path: 'C:/m/else.mp3' },
    ]);
    assert.deepEqual(
        next.map((t) => [t.ID, t.path, t.Comment]),
        [
            ['1', 'C:/m/A.mp3', 'a'],
            ['2', 'C:/m/2.mp3', 'b'],
            ['3', 'C:/m/C.mp3', 'c'],
        ]
    );
    assert.equal(next[1], rows[1], 'an untouched row stays the same object');
    assert.deepEqual(rows, queue(), 'the held rows are not written to');
    assert.ok(!('id' in next[0]), 'the change id is not copied into the row');
});

test('nothing to do returns the same list and track', () => {
    const rows = queue();
    assert.equal(refreshTracks(rows, []), rows);
    assert.equal(refreshTracks(rows, undefined), rows);
    assert.equal(refreshTracks(rows, [{ id: '9', path: 'x' }]), rows);
    assert.equal(refreshTracks(rows, [{ id: '1', path: 'C:/m/1.mp3' }]), rows);
    assert.equal(refreshTrack(rows[0], [{ id: '2', Comment: 'x' }]), rows[0]);
    assert.equal(refreshTrack(null, [{ id: '2', Comment: 'x' }]), null);
});

test('ids match across number and text, and under each name a row carries it', () => {
    const change = [{ id: '7', Comment: 'new' }];
    for (const row of [{ ID: '7' }, { id: 7 }, { TrackID: '7' }]) {
        assert.equal(refreshTrack(row, change).Comment, 'new');
    }
});

test('older path names a row carries follow, none is added', () => {
    const change = [{ id: '7', path: 'C:/new.mp3' }];
    const held = refreshTrack({ id: '7', filepath: 'C:/old.mp3', Location: 'C:/old.mp3' }, change);
    assert.deepEqual(held, {
        id: '7',
        path: 'C:/new.mp3',
        filepath: 'C:/new.mp3',
        Location: 'C:/new.mp3',
    });
});

test('an emptied comment is a change', () => {
    assert.equal(refreshTrack(queue()[0], [{ id: '1', Comment: '' }]).Comment, '');
});

test('the way back (rename back, comment back) restores every value', () => {
    const rows = queue();
    const there = refreshTracks(rows, [{ id: '2', path: 'C:/m/B.mp3', Comment: 'b [x]' }]);
    const back = refreshTracks(there, [{ id: '2', path: 'C:/m/2.mp3', Comment: 'b' }]);
    assert.notDeepEqual(there, rows);
    assert.deepEqual(back, rows);
});

test('a refreshed row is the same selection, the same track from a list is not', () => {
    const rename = [{ id: '1', path: 'C:/m/A.mp3' }];
    const rows = queue();
    const picked = rows[0]; // a click hands over the list's own object
    const once = refreshTrack(picked, rename);
    const twice = refreshTrack(once, [{ id: '1', Comment: 'x' }]);
    assert.ok(isSameSelection(picked, picked));
    assert.ok(isSameSelection(twice, picked));
    assert.ok(!isSameSelection(picked, once), 'an older row is not a refresh');
    const listRow = refreshTracks(rows, rename)[0];
    // The player still holds `picked`: the click on the refreshed row must start it again.
    assert.ok(!isSameSelection(listRow, picked), 'a click on the list row is a new selection');
    assert.ok(!isSameSelection(listRow, once));
    assert.ok(isSameSelection(refreshTrack(listRow, [{ id: '1', Comment: 'x' }]), listRow));
    assert.ok(!isSameSelection(null, picked));
    assert.ok(!isSameSelection(picked, null));
});

test('a refreshed list row still belongs to the row it was made from', () => {
    const rows = queue();
    const there = refreshTracks(rows, [{ id: '1', path: 'C:/m/A.mp3' }]);
    const back = refreshTracks(there, [{ id: '1', path: 'C:/m/1.mp3' }]);
    assert.ok(isSameListRow(back[0], rows[0]));
    assert.ok(!isSameListRow(rows[0], there[0]));
    assert.ok(!isSameListRow({ ...rows[0] }, rows[0]), 'a reloaded row is not');
});
