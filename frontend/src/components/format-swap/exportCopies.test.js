// node:test — `node --test frontend/src/components/format-swap/exportCopies.test.js`
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { exportBlocker, exportPreviewText, failureRows } from './exportCopies.js';

const DRY = {
    tracks: [{ content_id: '1' }, { content_id: '2' }, { content_id: '3' }],
    copy_only_tracks: 1,
    estimated_target_mb: 30,
    drive_free_mb: 1000,
    drive_check_pass: true,
    encoder_available: true,
    error: null,
};

test('the preview names converted and plain copies', () => {
    assert.equal(
        exportPreviewText(DRY),
        '3 copies · 2 converted, 1 already in this format · ~30 MB, 1000 MB free'
    );
    assert.equal(
        exportPreviewText({ ...DRY, tracks: [DRY.tracks[0]], copy_only_tracks: 0 }),
        '1 copy · ~30 MB, 1000 MB free'
    );
    assert.equal(exportPreviewText({ tracks: [] }), 'Nothing to export in this scope.');
});

test('export needs a preview, tracks, an encoder and space', () => {
    assert.equal(exportBlocker(DRY), null);
    assert.equal(exportBlocker(null), 'Run the preview first.');
    assert.equal(exportBlocker({ ...DRY, tracks: [] }), 'Nothing to export in this scope.');
    assert.equal(exportBlocker({ ...DRY, error: 'bad scope' }), 'bad scope');
    assert.equal(
        exportBlocker({ ...DRY, drive_check_pass: false }),
        'Not enough space on the target drive.'
    );
    const noEncoder = { ...DRY, encoder_available: false, encoder_reason: 'no libmp3lame' };
    assert.equal(exportBlocker(noEncoder), 'no libmp3lame');
    // plain copies need no encoder
    assert.equal(exportBlocker({ ...noEncoder, copy_only_tracks: 3 }), null);
});

test('failed tracks are listed by file name', () => {
    assert.deepEqual(
        failureRows([{ id: '7', name: 'a.m4a', error: 'output check failed' }, { id: '8' }]),
        [
            { key: '7-0', name: 'a.m4a', error: 'output check failed' },
            { key: '8-1', name: 'Track 8', error: 'unknown error' },
        ]
    );
    assert.deepEqual(failureRows(undefined), []);
});
