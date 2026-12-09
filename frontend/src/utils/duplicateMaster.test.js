// Default master of a duplicate group: the scan's reference beats the library bitrate.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { autoMasterPath } from './duplicateMaster.js';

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
