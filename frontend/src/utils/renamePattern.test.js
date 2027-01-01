import { test } from 'node:test';
import assert from 'node:assert/strict';

import { buildRenameName, renamePreviewRow } from './renamePattern.js';

// Same cases as tests/test_smart_rename.py: the preview must name files like the backend.
const CASES = [
    [
        { Artist: 'Ärzte Øystein', Title: 'Straße 日本 Mix', BPM: 128.5 },
        '%Artist% - %Title% [%BPM%]',
        'Ärzte Øystein - Straße 日本 Mix [129]',
    ],
    [
        { Artist: 'AC/DC', Title: 'Bad <>:"/\\|?* chars', BPM: 140 },
        '%Artist% - %Title% [%BPM%]',
        'AC-DC - Bad  chars [140]',
    ],
    [{ Artist: '', Title: '' }, '%Title%', ''],
    [{ Title: 'Trailing. ' }, '%Title%', 'Trailing'],
    [{ Artist: 'CON' }, '%Artist%', '_CON'],
    [{ Artist: null, Title: null, BPM: null, Key: null }, '%Artist% - %Title% %Key% %BPM%', ''],
    [{ Artist: '', Title: 'Arkade Free DL' }, '%Artist% - %Title%', ''],
    [{ Artist: 'A', Title: ' ' }, '%Artist% - %Title%', ''],
    [{ Artist: '', Title: 'x' }, '%Title% [%Key%]', 'x []'],
    [{ Title: 'Tab\there\x07bell', BPM: '127.49' }, '%Title% %BPM%', 'Tabherebell 127'],
    [{ Title: 'x', BPM: 127.5, Key: '8A' }, '%Title% (%Key%) %BPM%', 'x (8A) 128'],
    [
        { Artist: 'Volker Rosin/Noiseflow', Title: 'Slash Test' },
        '%Title% - %Artist%',
        'Slash Test - Volker Rosin-Noiseflow',
    ],
    [{ Artist: 'A / B', Title: 'x' }, '%Artist% - %Title%', 'A - B - x'],
    [
        { Artist: 'A', Title: 'Left/Right', Key: '8A/9A' },
        '%Artist%/%Title% %Key%',
        'ALeftRight 8A9A',
    ],
    [{ Artist: 'A$$AP', Title: '$& $1' }, '%Artist% - %Title%', 'A$$AP - $& $1'],
    // A slash at the edge of the artist joins nothing: dropped with the spaces around it.
    [
        { Artist: 'Nicolas Julian /', Title: 'Bad Girls' },
        '%Artist% - %Title%',
        'Nicolas Julian - Bad Girls',
    ],
    [{ Artist: 'X /', Title: 'x' }, '[%Artist%] %Title%', '[X] x'],
    [{ Artist: 'X/', Title: 'x' }, '[%Artist%] %Title%', '[X] x'],
    [{ Artist: '/ X', Title: 'x' }, '[%Artist%] %Title%', '[X] x'],
    [{ Artist: '/ X // ', Title: 'x' }, '[%Artist%] %Title%', '[X] x'],
    [{ Artist: 'A/B', Title: 'x' }, '[%Artist%] %Title%', '[A-B] x'],
    [{ Artist: 'A / B', Title: 'x' }, '[%Artist%] %Title%', '[A - B] x'],
    [{ Artist: 'A/B/', Title: 'x' }, '[%Artist%] %Title%', '[A-B] x'],
    [{ Artist: ' A ', Title: 'x' }, '[%Artist%] %Title%', '[ A ] x'],
    [{ Artist: '/', Title: 'x' }, '[%Artist%] %Title%', ''],
    [{ Artist: ' / ', Title: 'x' }, '[%Artist%] %Title%', ''],
];

test('preview names match the backend rename', () => {
    for (const [track, pattern, expected] of CASES) {
        assert.equal(buildRenameName(track, pattern), expected, JSON.stringify(track));
    }
});

const PATTERN = '%Artist% - %Title%';

test('preview row: a changed name keeps the extension (Windows and POSIX paths)', () => {
    const win = { ID: 7, Artist: 'A', Title: 'B', path: 'C:\\Music\\old name.mp3' };
    assert.deepEqual(renamePreviewRow(win, PATTERN), {
        id: '7',
        from: 'old name.mp3',
        to: 'A - B.mp3',
        status: 'rename',
    });
    const posix = { id: 'x1', Artist: 'A', Title: 'B', path: '/music/sub/track.v2.aiff' };
    assert.equal(renamePreviewRow(posix, PATTERN).to, 'A - B.aiff');
});

test('preview row: a name that would not change is kept, a case change is a rename', () => {
    const same = { id: 1, Artist: 'A', Title: 'B', path: 'C:/m/A - B.flac' };
    assert.equal(renamePreviewRow(same, PATTERN).status, 'keep');
    const upper = { id: 1, Artist: 'A', Title: 'B', path: 'C:/m/a - b.flac' };
    assert.equal(renamePreviewRow(upper, PATTERN).status, 'rename');
});

test('preview row: empty names and streaming rows are skipped, not renamed', () => {
    const empty = { id: 2, Artist: '', Title: 'B', path: 'C:/m/x.mp3' };
    const skipped = { id: '2', from: 'x.mp3', to: '' };
    // Not "empty name": the user can add the missing artist.
    assert.deepEqual(renamePreviewRow(empty, PATTERN), { ...skipped, status: 'no_tag' });
    assert.deepEqual(renamePreviewRow(empty, '%Key%'), { ...skipped, status: 'empty' });
    for (const path of ['soundcloud:tracks:408977091', 'Spotify:track:1', '']) {
        const row = renamePreviewRow({ id: 3, Artist: 'A', Title: 'B', path }, PATTERN);
        assert.equal(row.status, 'stream', path);
        assert.equal(row.to, '', path);
    }
});

test('preview row: a name or path the backend refuses as too long is skipped', () => {
    const row = (title, path) => renamePreviewRow({ id: 5, Title: title, path }, '%Title%');
    // Names: 255 characters pass, 256 are refused (smart_rename.MAX_NAME_CHARS).
    assert.equal(row('n'.repeat(251), '/old.mp3').status, 'rename');
    assert.equal(row('n'.repeat(252), '/old.mp3').status, 'too_long');
    // Full paths: 259 characters pass, 260 are refused (MAX_PATH_CHARS).
    const dir = `C:/${'d'.repeat(241)}/`; // 245 characters
    assert.equal(row('p'.repeat(10), `${dir}old.mp3`).status, 'rename');
    assert.equal(row('p'.repeat(11), `${dir}old.mp3`).status, 'too_long');
    // Python's len() counts code points: an astral character is one, not two.
    assert.equal(row('\u{1D11E}'.repeat(251), '/old.mp3').status, 'rename');
    // The backend skips an unchanged name before it checks the length.
    assert.equal(row('k'.repeat(20), `${dir}${'k'.repeat(20)}.mp3`).status, 'keep');
});

test('preview row: suffix rule follows Python Path.suffix', () => {
    const cases = [
        ['C:/m/noext', 'A - B'],
        ['C:/m/.hidden', 'A - B'],
        ['C:/m/trailing.', 'A - B'],
        ['C:/m/two.dots.wav', 'A - B.wav'],
    ];
    for (const [path, to] of cases) {
        assert.equal(renamePreviewRow({ id: 4, Artist: 'A', Title: 'B', path }, PATTERN).to, to);
    }
});
