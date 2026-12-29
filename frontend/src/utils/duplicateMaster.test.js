// Default master of a duplicate group: the scan's reference beats the library bitrate.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    autoMasterPath,
    defaultRemovePaths,
    keptMasterPath,
    liveMergeConfirmText,
    mergeConfirmText,
    mergesOfGroup,
    mergeSummary,
    playsByPath,
    scanEndNote,
} from './duplicateMaster.js';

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

// ── live library: nothing removed, undo possible ─────────────────────────────

const songGroup = {
    master: 'C:/m/Song.aiff',
    duplicates: [
        { path: 'C:/m/Song.aiff', match_class: 'reference', duration_s: 300 },
        { path: 'C:/m/Song.mp3', match_class: 'encode', confidence: 0.98, duration_s: 300 },
        { path: 'C:/m/Song (Edit).mp3', match_class: 'partial', confidence: 0.6, duration_s: 200 },
    ],
};

test('live confirm text says what moves, what stays and that it can be undone', () => {
    const { title, message } = liveMergeConfirmText(
        songGroup,
        'C:/m/Song.aiff',
        ['C:/m/Song.mp3'],
        {
            entries_moved: 9,
            entries_dropped: 1,
            plays_added: 2,
            unread: ['hot_cue_banks'],
            duplicates: [
                {
                    path: 'C:/m/Song.mp3',
                    stays: {
                        my_tags: ['A', 'B', 'C', 'D', 'E'],
                        rating: 5,
                        color: 'Vocal',
                        hot_cues: 1,
                        memory_cues: 0,
                        smart_playlists: ['Groove'],
                        history: 3,
                        playlist_folders: 2,
                    },
                },
            ],
        }
    );
    assert.equal(title, 'Merge 1 track into the kept one?');
    assert.equal(
        message,
        [
            'Keep: Song.aiff',
            '',
            'Merge into it:',
            '• Song.mp3 — other encode 98%, 5:00',
            '',
            '9 playlist entries move to the kept track. 1 more just goes: the kept track is in that playlist already. 2 plays are added to it.',
            'The duplicate stays in the library, marked [Duplicate] in its comment. Delete it yourself in Rekordbox.',
            'No file is changed. You can undo the merge here.',
            '',
            'Does not move, stays on the duplicate:',
            '• Song.mp3: My Tags A, B, C +2, rating 5, colour Vocal, 1 hot cue, smart playlists Groove, 3 history entries, 2 entries on playlist folders',
            '',
            'Could not be checked: hot cue banks.',
        ].join('\n')
    );
    assert.doesNotMatch(message, /Remove/);
});

test('keptMasterPath skips a kept track that was merged into another one later', () => {
    const [a, b, k] = ['C:/m/a.mp3', 'C:/m/b.mp3', 'C:/m/k.mp3'].map((path) => ({ path }));
    const group = { duplicates: [k, a, b] };
    const first = { kept: k, merged: [a] };
    assert.equal(keptMasterPath(group, []), undefined);
    assert.equal(keptMasterPath(group, [first]), k.path);
    assert.equal(keptMasterPath(group, [{ kept: b, merged: [k] }, first]), b.path);
});

test('live confirm text warns about a possible match and leaves empty parts out', () => {
    const { message } = liveMergeConfirmText(
        songGroup,
        'C:/m/Song.aiff',
        ['C:/m/Song (Edit).mp3'],
        { entries_moved: 0, duplicates: [{ path: 'C:/m/Song (Edit).mp3', stays: {} }] }
    );
    assert.match(message, /1 of them is only a possible match/);
    assert.match(message, /\n0 playlist entries move to the kept track\.\n/);
    assert.doesNotMatch(message, /Does not move|Could not be checked|added|just goes/);
});

test('mergesOfGroup finds a group by its merged tracks, whatever the path spelling', () => {
    const merge = {
        run_id: 'r1',
        kept: { path: 'C:\\m\\Song.aiff' },
        merged: [{ path: 'c:\\M\\song.mp3' }],
        entries_moved: 1,
        plays_added: 1,
    };
    assert.deepEqual(mergesOfGroup(songGroup, [merge]), [merge]);
    assert.deepEqual(mergesOfGroup({ duplicates: [{ path: 'C:/m/Other.mp3' }] }, [merge]), []);
    // only the kept track is in this group: nothing of it was merged away
    assert.deepEqual(mergesOfGroup({ duplicates: [{ path: 'C:/m/Song.aiff' }] }, [merge]), []);
    assert.deepEqual(mergesOfGroup(songGroup, null), []);
    assert.equal(mergeSummary(merge), '1 playlist entry moved, 1 play added');
});

test('playsByPath maps every track of every group to its play count', () => {
    const groups = [
        {
            duplicates: [
                { path: 'C:/m/a.mp3', play_count: 3 },
                { path: 'C:/m/a.flac', play_count: 1 },
            ],
        },
        { duplicates: [{ path: 'C:/m/b.mp3' }] },
    ];
    assert.deepEqual(playsByPath(groups), { 'C:/m/a.mp3': 3, 'C:/m/a.flac': 1, 'C:/m/b.mp3': 0 });
    assert.deepEqual(playsByPath(undefined), {});
});

test('scanEndNote names the earlier result that is on screen again', () => {
    const last = { status: 'done', finished_time: 1766500000 };
    const when = new Date(1766500000 * 1000).toLocaleString();
    const cancelled = { status: 'cancelled', done: 40, total: 5075 };
    const cached = 'Finished fingerprints are cached, so the next scan continues from there.';
    assert.equal(
        scanEndNote(cancelled, last),
        `Scan cancelled after 40 of 5075 files, showing the result of ${when}. ${cached}`
    );
    assert.equal(scanEndNote(cancelled, null), `Scan cancelled after 40 of 5075 files. ${cached}`);
    assert.equal(scanEndNote({ status: 'error' }, last), `Showing the result of ${when}.`);
    assert.equal(scanEndNote({ status: 'error' }, null), null);
});
