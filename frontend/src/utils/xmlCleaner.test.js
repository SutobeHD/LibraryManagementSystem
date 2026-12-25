import assert from 'node:assert/strict';
import test from 'node:test';
import {
    checkRows,
    copyLine,
    initialPicks,
    isPicked,
    keepTwin,
    KIND_TEXT,
    showBlanks,
    toFixes,
    toggleKind,
    toggleRow,
} from './xmlCleaner.js';

const kind = (name, over = {}) => ({
    kind: name,
    count: 3,
    fixable: 3,
    selectable: true,
    preselected: true,
    ...over,
});
const KINDS = [
    kind('duplicate_id'),
    kind('twin_audio', { preselected: false }),
    kind('blank_title', { fixable: 0 }),
    kind('no_artist', { selectable: false, preselected: false }),
];

test('only fixable kinds can be picked, with the backend suggestion ticked', () => {
    const picks = initialPicks(KINDS);
    assert.deepEqual(Object.keys(picks), ['duplicate_id', 'twin_audio']);
    assert.deepEqual(toFixes(picks), { duplicate_id: { exclude: [], keep: {} } });
});

test('rows and kinds toggle without changing the old picks', () => {
    const start = initialPicks(KINDS);
    const one = toggleRow(toggleRow(start, 'duplicate_id', 10), 'duplicate_id', 2);
    assert.deepEqual(toFixes(one).duplicate_id.exclude, [2, 10]);
    assert.equal(isPicked(one, 'duplicate_id', 2), false);
    assert.equal(isPicked(toggleRow(one, 'duplicate_id', 2), 'duplicate_id', 2), true);
    assert.deepEqual(toFixes(toggleKind(one, 'duplicate_id')), {});
    assert.equal(start.duplicate_id.exclude.size, 0);
    // A kind that is off has no rows to leave out; an unknown one changes nothing.
    assert.equal(toggleRow(start, 'twin_audio', 1), start);
    assert.equal(toggleKind(start, 'no_artist'), start);
});

test('the twin to keep goes into the request', () => {
    const picks = keepTwin(toggleKind(initialPicks(KINDS), 'twin_audio'), 'twin_audio', 4, 77);
    assert.deepEqual(toFixes(picks).twin_audio, { exclude: [], keep: { 4: 77 } });
});

test('blanks become visible only where a browser hides them', () => {
    assert.equal(showBlanks(' Title  (Remix) '), '·Title··(Remix)·');
    assert.equal(showBlanks('a b'), 'a b');
    assert.equal(showBlanks(null), '');
});

test('the line about the copy names only what changes', () => {
    const n = {
        tracks_before: 4930,
        tracks_after: 4910,
        playlists_before: 2,
        playlists_after: 2,
        entries_before: 30,
        entries_after: 28,
        tracks_changed: 265,
    };
    assert.equal(
        copyLine(n),
        '4,930 → 4,910 tracks · 2 playlists · 30 → 28 playlist entries · 265 tracks changed'
    );
    assert.equal(copyLine(null), '');
    assert.equal(
        copyLine({
            tracks_before: 2,
            tracks_after: 1,
            playlists_before: 1,
            playlists_after: 1,
            entries_before: 1,
            entries_after: 1,
            tracks_changed: 1,
        }),
        '2 → 1 track · 1 playlist · 1 playlist entry · 1 track changed'
    );
});

test('the result table tells a chosen rest from one nobody can fix', () => {
    const rows = checkRows({
        missing_file: { before: 2, after: 1, after_fixable: 1, left_out: 1 },
        blank_title: { before: 6, after: 5, after_fixable: 0, left_out: 0 },
        bad_path: { before: 0, after: 0, after_fixable: 0, left_out: 0 },
        padded_text: { before: 9, after: 0, after_fixable: 0, left_out: 0 },
        bad_number: { before: 3, after: 1, after_fixable: 0, left_out: 0 },
    });
    assert.deepEqual(
        rows.map((r) => [r.kind, r.after, r.clean, r.why]),
        [
            ['missing_file', 1, true, 'left as you chose'],
            ['blank_title', 5, true, 'nothing to take a value from'],
            ['padded_text', 0, true, ''],
            [
                'bad_number',
                1,
                false,
                'value not clear, left as it is; while it is there, the file may not load as a library',
            ],
        ]
    );
});

test('a broken number in the copy is never an all-clear, whoever left it', () => {
    const row = (v) => checkRows({ bad_number: { before: 3, left_out: 0, ...v } })[0];
    const warning = 'while it is there, the file may not load as a library';
    const chosen = row({ after: 1, after_fixable: 1, left_out: 1 });
    assert.deepEqual([chosen.clean, chosen.why], [false, `left as you chose; ${warning}`]);
    const both = row({ after: 2, after_fixable: 1, left_out: 1 });
    assert.equal(both.why, `value not clear, left as it is; left as you chose; ${warning}`);
    const none = row({ after: 0, after_fixable: 0 });
    assert.deepEqual([none.clean, none.why], [true, '']);
});

test('no text promises artist or label folders', () => {
    const all = JSON.stringify(KIND_TEXT).toLowerCase();
    assert.equal(/folder/.test(all), false);
});
