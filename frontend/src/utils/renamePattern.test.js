import { test } from 'node:test';
import assert from 'node:assert/strict';

import { buildRenameName } from './renamePattern.js';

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
        'ACDC - Bad  chars [140]',
    ],
    [{ Artist: '', Title: '' }, '%Title%', ''],
    [{ Title: 'Trailing. ' }, '%Title%', 'Trailing'],
    [{ Artist: 'CON' }, '%Artist%', '_CON'],
    [
        { Artist: null, Title: null, BPM: null, Key: null },
        '%Artist% - %Title% %Key% %BPM%',
        '-   0',
    ],
    [{ Title: 'Tab\there\x07bell', BPM: '127.49' }, '%Title% %BPM%', 'Tabherebell 127'],
    [{ Title: 'x', BPM: 127.5, Key: '8A' }, '%Title% (%Key%) %BPM%', 'x (8A) 128'],
];

test('preview names match the backend rename', () => {
    for (const [track, pattern, expected] of CASES) {
        assert.equal(buildRenameName(track, pattern), expected, JSON.stringify(track));
    }
});
