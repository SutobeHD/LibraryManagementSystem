// Default master of a duplicate group: the scan's reference beats the library bitrate.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { autoMasterPath, defaultRemovePaths, mergeConfirmText } from './duplicateMaster.js';

test('autoMasterPath keeps the scan reference over a higher library bitrate', () => {
    // Library case: the FLAC row has no bitrate, the AAC .m4a row reports 1536 kbps.
    const group = {
        master: 'a/Your Eyes.flac',
        duplicates: [
            { path: 'a/Your Eyes.flac', bitrate: 0, match_class: 'reference' },
            { path: 'a/Your Eyes.m4a', bitrate: 1536, match_class: 'encode' },
        ],
    };
    assert.equal(autoMasterPath(group), 'a/Your Eyes.flac');
});

test('autoMasterPath keeps the reference when it is not the first member', () => {
    const group = {
        master: 'b/Track.mp3',
        duplicates: [
            { path: 'b/Track.m4a', bitrate: 1536, match_class: 'encode' },
            { path: 'b/Track.mp3', bitrate: 320, match_class: 'reference' },
        ],
    };
    assert.equal(autoMasterPath(group), 'b/Track.mp3');
});

test('autoMasterPath falls back to the highest bitrate without match classes', () => {
    const group = {
        master: 'x.mp3',
        duplicates: [
            { path: 'x.mp3', bitrate: 128 },
            { path: 'y.mp3', bitrate: 320 },
            { path: 'z.mp3' },
        ],
    };
    assert.equal(autoMasterPath(group), 'y.mp3');
});

test('autoMasterPath falls back to the group master, then null', () => {
    assert.equal(autoMasterPath({ master: 'm.aiff', duplicates: [] }), 'm.aiff');
    assert.equal(autoMasterPath({}), null);
    assert.equal(autoMasterPath(null), null);
});

// ── what a merge removes ─────────────────────────────────────────────────────

// Library group #319 shape: a DJ recording holding part of a song, plus its copies.
const recordingGroup = {
    master: 'rec/01 REC-2026-02-22.wav',
    match_class: 'partial',
    duplicates: [
        { path: 'rec/01 REC-2026-02-22.wav', match_class: 'reference', duration_s: 343.4 },
        {
            path: 'dl/Artist - Track (Original Mix).mp3',
            match_class: 'partial',
            confidence: 0.456,
            offset_s: -9.87,
            duration_s: 184.5,
        },
        {
            path: 'rec/01 REC-2026-02-22 copy.wav',
            match_class: 'exact',
            confidence: 1,
            offset_s: 0,
            duration_s: 343.4,
        },
        {
            path: 'rec/01 REC-2026-02-22.mp3',
            match_class: 'encode',
            confidence: 0.9,
            offset_s: 0.02,
            duration_s: 343.5,
        },
    ],
};

test('defaultRemovePaths never pre-selects a possible match', () => {
    // Only the reference and a partial member: nothing to remove until ticked.
    const partialOnly = { duplicates: recordingGroup.duplicates.slice(0, 2) };
    assert.deepEqual(defaultRemovePaths(partialOnly, autoMasterPath(partialOnly)), []);
    // Copies of the reference are pre-selected, the possible match stays.
    assert.deepEqual(defaultRemovePaths(recordingGroup, autoMasterPath(recordingGroup)), [
        'rec/01 REC-2026-02-22 copy.wav',
        'rec/01 REC-2026-02-22.mp3',
    ]);
});

test('defaultRemovePaths follows the kept track', () => {
    // Keeping a copy pre-selects the other copies, the reference included.
    assert.deepEqual(defaultRemovePaths(recordingGroup, 'rec/01 REC-2026-02-22.mp3'), [
        'rec/01 REC-2026-02-22.wav',
        'rec/01 REC-2026-02-22 copy.wav',
    ]);
    // Keeping the possible match: its relation to the others is unknown.
    assert.deepEqual(
        defaultRemovePaths(recordingGroup, 'dl/Artist - Track (Original Mix).mp3'),
        []
    );
    // No match classes, unknown path, no group: nothing.
    assert.deepEqual(defaultRemovePaths({ duplicates: [{ path: 'x' }, { path: 'y' }] }, 'x'), []);
    assert.deepEqual(defaultRemovePaths(recordingGroup, 'nope'), []);
    assert.deepEqual(defaultRemovePaths(null, 'x'), []);
});

test('mergeConfirmText lists every removed track with class, length and offset', () => {
    const keep = 'rec/01 REC-2026-02-22.wav';
    const remove = ['dl/Artist - Track (Original Mix).mp3', 'rec/01 REC-2026-02-22.mp3'];
    const { title, message } = mergeConfirmText(recordingGroup, keep, remove);
    assert.equal(title, 'Remove 2 tracks from the library?');
    const lines = message.split('\n');
    assert.equal(lines[0], 'Keep: 01 REC-2026-02-22.wav');
    assert.ok(
        lines.includes(
            '• Artist - Track (Original Mix).mp3 — POSSIBLE MATCH 46%, 3:05, offset -9.9 s'
        )
    );
    assert.ok(lines.includes('• 01 REC-2026-02-22.mp3 — other encode 90%, 5:44'));
    assert.ok(!message.includes('copy.wav'), 'an unticked track is not listed');
    assert.match(message, /1 of them is only a possible match/);
    assert.match(message, /files stay on disk/);
});

test('mergeConfirmText caps the list and warns only about possible matches', () => {
    const many = {
        duplicates: Array.from({ length: 6 }, (_, i) => ({
            path: `c/${i}.mp3`,
            match_class: i === 0 ? 'reference' : 'encode',
            confidence: 0.9,
            duration_s: 300,
        })),
    };
    const remove = many.duplicates.slice(1).map((t) => t.path);
    const { title, message } = mergeConfirmText(many, 'c/0.mp3', remove, { maxRows: 3 });
    assert.equal(title, 'Remove 5 tracks from the library?');
    assert.equal(message.split('\n').filter((l) => l.startsWith('• ')).length, 3);
    assert.match(message, /…and 2 more/);
    assert.doesNotMatch(message, /possible match/);
    // The kept track is never listed, even when it is passed in.
    assert.equal(
        mergeConfirmText(many, 'c/0.mp3', ['c/0.mp3']).title,
        'Remove 0 tracks from the library?'
    );
});
