/**
 * Library cues -> DAW state, and the markers of Auto-Cue.
 *
 * Plain suite (CI runs it without a resolver), so the import chain carries `.js`:
 *   node --test frontend/src/audio/trackCues.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { autoCueMarkers, loadTrackCues, trackCuesToState } from './trackCues.js';

const cue = (Num, InMsec, extra) => ({
    ID: 'x',
    Kind: 1, // Rekordbox's own numbering, never used
    Num,
    Type: 0,
    InMsec,
    OutMsec: -1,
    Comment: '',
    ...extra,
});
const places = (list) => list.map((c) => c && [c.name, c.time]);

test('Num -1 is a memory cue, 0 and 7 are pads A and H, milliseconds become seconds', () => {
    const { hotCues, memoryCues, loops } = trackCuesToState([
        cue(7, 90500),
        cue(-1, 61250, { Comment: 'Drop' }),
        cue(0, 31),
        cue(-1, 1000),
    ]);
    assert.equal(hotCues.length, 16);
    assert.deepEqual(places([hotCues[0], hotCues[7]]), [
        ['A', 0.031],
        ['H', 90.5],
    ]);
    assert.equal(hotCues.filter(Boolean).length, 2);
    assert.deepEqual(places(memoryCues), [
        ['Memory', 1],
        ['Drop', 61.25],
    ]);
    assert.deepEqual(loops, []);
});

test('a loop shows as a cue at its start and keeps its pad', () => {
    const loop = { Type: 4, OutMsec: 12000, ActiveLoop: 0 };
    const { hotCues, memoryCues, loops } = trackCuesToState([
        cue(2, 8000, { ...loop, Comment: 'Roll' }),
        cue(-1, 10000, loop),
    ]);
    assert.deepEqual(places([hotCues[2]]), [['Roll', 8]]);
    assert.deepEqual(places(memoryCues), [['Memory', 10]]);
    assert.deepEqual(loops, []);
});

test('the list saved by the waveform editor counts pads from 1, in seconds', () => {
    const { hotCues, memoryCues } = trackCuesToState([
        { ID: 1, HotCueNum: 1, InPoint: 0.5, Name: '', Color: 'rgb(1,2,3)' },
        { ID: 2, HotCueNum: 8, InPoint: 64, Name: 'Out', Color: 'rgb(1,2,3)' },
    ]);
    assert.deepEqual(places([hotCues[0], hotCues[7]]), [
        ['A', 0.5],
        ['Out', 64],
    ]);
    assert.deepEqual(memoryCues, []);
});

test('entries without a usable position are left out', () => {
    const { hotCues, memoryCues } = trackCuesToState([null, {}, cue(0, null), cue(0, -5), cue(1)]);
    // null / 1000 is 0 in JS: a cue without a position must not land at the start.
    assert.deepEqual(hotCues.filter(Boolean), []);
    assert.deepEqual(memoryCues, []);
});

test('loadTrackCues never rejects and asks nothing for a file outside the library', async () => {
    const urls = [];
    const http = (answer) => ({
        async get(url) {
            urls.push(url);
            if (answer instanceof Error) throw answer;
            return { data: answer };
        },
    });
    const ok = await loadTrackCues(http([cue(0, 1000)]), 'a/b 1');
    assert.equal(ok.failed, false);
    assert.equal(ok.cues.hotCues[0].time, 1);
    for (const bad of [new Error('500'), { detail: 'no list' }]) {
        const { cues, failed } = await loadTrackCues(http(bad), '2');
        assert.equal(failed, true);
        assert.deepEqual(cues.memoryCues, []);
    }
    assert.equal((await loadTrackCues(http([]), '')).failed, false);
    assert.deepEqual(urls, ['/api/track/a%2Fb%201/cues', '/api/track/2/cues', '/api/track/2/cues']);
});

const daw = (over) => ({
    tempoMap: [],
    bpm: 120,
    gridOffsetSec: 0,
    regions: [],
    totalDuration: 100,
    memoryCues: [],
    ...over,
});
const at = ({ missing }) => missing.map((c) => Math.round(c.time * 1000) / 1000);

test('Auto-Cue starts on the first downbeat, not on the first beat', () => {
    // 120 BPM: a bar is 2 s, 16 bars 32 s. The file starts on beat 3.
    const tempoMap = [
        { positionMs: 100, bpm: 120, beat: 3 },
        { positionMs: 600, bpm: 120, beat: 4 },
        { positionMs: 1100, bpm: 120, beat: 1 },
        { positionMs: 1600, bpm: 120, beat: 2 },
    ];
    const markers = autoCueMarkers(daw({ tempoMap }));
    assert.deepEqual(at(markers), [1.1, 33.1, 65.1, 97.1]);
    assert.deepEqual(
        markers.missing.map((c) => c.name),
        ['Bar 1', 'Bar 17', 'Bar 33', 'Bar 49']
    );
    assert.deepEqual(
        at(autoCueMarkers(daw({ tempoMap, gridOffsetSec: 0.05 }))),
        [1.15, 33.15, 65.15, 97.15]
    );
});

test('Auto-Cue counts bars across a tempo change', () => {
    // 8 bars at 120 (16 s), then 60 BPM with 4 s bars: bar 17 is 8 slow bars further on.
    const tempoMap = [
        { positionMs: 0, bpm: 120, beat: 1 },
        { positionMs: 16000, bpm: 60, beat: 1 },
    ];
    assert.deepEqual(at(autoCueMarkers(daw({ tempoMap, totalDuration: 130 }))), [0, 48, 112]);
});

test('Auto-Cue without a grid sets even bars at the BPM, up to the end of the edit', () => {
    assert.deepEqual(at(autoCueMarkers(daw())), [0, 32, 64, 96]);
    const regions = [{ timelineStart: 0, duration: 40 }];
    assert.deepEqual(at(autoCueMarkers(daw({ regions }))), [0, 32]);
});

test('a second Auto-Cue has nothing to add; a deleted marker comes back alone', () => {
    const { missing } = autoCueMarkers(daw());
    const again = autoCueMarkers(daw({ memoryCues: missing }));
    assert.equal(again.total, 4);
    assert.deepEqual(again.missing, []);
    const gap = autoCueMarkers(daw({ memoryCues: missing.filter((_, i) => i !== 1) }));
    assert.deepEqual(at(gap), [32]);
});
