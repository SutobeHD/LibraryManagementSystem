// node:test — `node --test frontend/src/utils/syncResults.test.js`

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { capRows, soundcloudLink, syncResultRow, trackCountLabel } from './syncResults.js';

test('soundcloudLink accepts https soundcloud.com pages only', () => {
    assert.equal(soundcloudLink('https://soundcloud.com/a/b'), 'https://soundcloud.com/a/b');
    assert.equal(soundcloudLink('https://m.soundcloud.com/a'), 'https://m.soundcloud.com/a');
    for (const bad of [
        'http://soundcloud.com/a/b',
        'https://soundcloud.com.evil.example/a',
        'https://evilsoundcloud.com/a',
        'https://soundcloud.com@evil.example/a',
        'javascript:alert(1)',
        '',
        null,
        undefined,
    ]) {
        assert.equal(soundcloudLink(bad), null, String(bad));
    }
});

test('trackCountLabel marks a truncated list', () => {
    assert.equal(trackCountLabel({ track_count: 500, truncated: true }), '500+');
    assert.equal(trackCountLabel({ track_count: 500, truncated: false }), '500');
    assert.equal(trackCountLabel({ track_count: 12 }), '12');
    assert.equal(trackCountLabel(null), '0');
});

test('capRows cuts only what is over the limit', () => {
    assert.deepEqual(capRows([1, 2, 3], 2), { shown: [1, 2], hiddenCount: 1 });
    assert.deepEqual(capRows([1, 2], 2), { shown: [1, 2], hiddenCount: 0 });
});

test('syncResultRow keeps the order and counts what it cut', () => {
    const missing = ['c', 'a', 'b'].map((title) => ({ title }));
    const row = syncResultRow({ missing, errors: [] }, 2);
    assert.deepEqual(
        row.missing.map((m) => m.title),
        ['c', 'a']
    );
    assert.deepEqual([row.hiddenCount, row.failed, row.expandable], [1, false, true]);
});

test('syncResultRow: an error alone opens the row, a clean result does not', () => {
    const failed = syncResultRow({ missing: [], errors: ['rate limit'] }, 5);
    assert.deepEqual([failed.failed, failed.expandable], [true, true]);
    const clean = syncResultRow({ missing: [], errors: [] }, 5);
    assert.deepEqual([clean.failed, clean.expandable, clean.hiddenCount], [false, false, 0]);
    // A result of an older backend has neither list.
    assert.equal(syncResultRow({}, 5).expandable, false);
});
