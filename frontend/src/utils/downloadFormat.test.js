// node:test — `node --test frontend/src/utils/downloadFormat.test.js`
//
// Download-format dropdown + task-card badge (T6 of
// docs/research/implement/inprogress_download-format-setting.md, logic part).

import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
    DOWNLOAD_FORMAT_DEFAULT,
    DOWNLOAD_FORMATS,
    formatBadge,
    isLossyDownloadFormat,
    normalizeDownloadFormat,
} from './downloadFormat.js';

test('six targets, AIFF first and the default', () => {
    assert.deepEqual(
        DOWNLOAD_FORMATS.map((f) => f.value),
        ['aiff', 'alac', 'flac', 'wav', 'mp3', 'original']
    );
    assert.equal(DOWNLOAD_FORMAT_DEFAULT, 'aiff');
});

test('stored values map onto the dropdown like the backend reads them', () => {
    for (const v of ['aiff', 'alac', 'flac', 'wav', 'mp3', 'original']) {
        assert.equal(normalizeDownloadFormat(v), v);
    }
    // "auto" is the pre-dropdown name of original; null is a partial settings save.
    for (const v of ['auto', null, undefined, 'ogg']) {
        assert.equal(normalizeDownloadFormat(v), 'original');
    }
});

test('only MP3 is a lossy target', () => {
    assert.deepEqual(
        DOWNLOAD_FORMATS.filter((f) => isLossyDownloadFormat(f.value)).map((f) => f.value),
        ['mp3']
    );
});

test('badge: converted, kept as served, failed, not yet known', () => {
    assert.deepEqual(
        formatBadge({ format_source: 'AAC', format_target: 'aiff', format_result: 'AIFF' }),
        { text: 'AAC → AIFF', title: 'Download-Format: AIFF', failed: false }
    );
    assert.equal(
        formatBadge({ format_source: 'MP3', format_target: 'mp3', format_result: 'MP3' }).text,
        'MP3'
    );
    const original = formatBadge({
        format_source: 'AAC',
        format_target: 'original',
        format_result: 'AAC',
    });
    assert.equal(original.text, 'AAC');
    assert.equal(original.failed, false);
    const failed = formatBadge({
        format_source: 'AAC',
        format_target: 'flac',
        format_result: 'AAC',
    });
    assert.equal(failed.failed, true);
    assert.match(failed.title, /FLAC fehlgeschlagen/);
    assert.equal(
        formatBadge({ format_source: 'AAC', format_target: 'alac', format_result: 'ALAC' }).failed,
        false
    );
    // An import retry knows only the file, so it claims nothing about SoundCloud.
    assert.deepEqual(formatBadge({ format_result: 'AIFF' }), {
        text: 'AIFF',
        title: 'Dateiformat: AIFF',
        failed: false,
    });
    assert.equal(formatBadge({ status: 'Downloading' }), null);
    assert.equal(formatBadge(undefined), null);
});
