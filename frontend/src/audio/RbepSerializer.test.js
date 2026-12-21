/**
 * .rbep round trip: parse -> DAW state -> edit with the real dawReducer -> save -> parse.
 *
 *   node --import ./frontend/src/audio/dawState/dawReducer.test.resolver.mjs \
 *        --test frontend/src/audio/RbepSerializer.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    beatsToSeconds,
    buildTempoMap,
    parseRbep,
    projectFromDawState,
    serializeRbep,
    stateFromRbepTrack,
} from './RbepSerializer.js';
import { createInitialState, cuePointsToState, timelineLength } from './dawState/helpers.js';
import { dawReducer } from './DawState.js';
import { FIXTURE, MS_PER_BEAT } from './RbepSerializer.test.fixture.mjs';

// Same hydration as useDawProject.handleFileSelect (minus audio decode).
function openFixture(xml = FIXTURE) {
    const project = parseRbep(xml);
    const timeline = stateFromRbepTrack(project, project.tracks[0], 30);
    const payload = createInitialState({
        ...timeline,
        trackMeta: { ...project.tracks[0].song, duration: 30 },
    });
    return dawReducer(createInitialState(), { type: 'HYDRATE', payload });
}

const save = (state) => parseRbep(serializeRbep(projectFromDawState(state)));

const sectionBeats = (project) =>
    project.tracks[0].regions.map((r) => [
        r._beatStart,
        r._beatEnd,
        r._songBeatStart,
        r._songBeatEnd,
    ]);

test('an opened project saves back with its sections, grids and volume', () => {
    const original = parseRbep(FIXTURE);
    const again = save(openFixture());

    assert.deepEqual(sectionBeats(again), sectionBeats(original));
    assert.deepEqual(again.tracks[0].songTempoMap, original.tracks[0].songTempoMap);
    assert.deepEqual(again.mastergrid, original.mastergrid);
    assert.deepEqual(again.tracks[0].songGridInfo, original.tracks[0].songGridInfo);
    assert.deepEqual(again.tracks[0].volume, [{ startBeat: 0, endBeat: 72, vol: 0.75 }]);
    assert.equal(again.tracks[0].song.title, 'Test & Wavegroß');
});

test('an opened Rekordbox project saves back byte for byte', () => {
    // <prepared> holds Rekordbox's own hot cue, <palettes>/<settings> its project settings:
    // the DAW does not edit them, so they must come back unchanged.
    const out = serializeRbep(projectFromDawState(openFixture()));
    assert.equal(out, FIXTURE.replace(/\n/g, '\r\n'));
});

test("a library track's song grid length is the song length in ms, as Rekordbox writes it", () => {
    const state = createInitialState({
        bpm: 128,
        tempoMap: buildTempoMap(128, 20, 301930),
        trackMeta: { title: 'T', artist: 'A', album: '', filepath: 'C:/Music/t.aiff', id: '7' },
        sourceBuffer: { duration: 301.930667 },
    });
    assert.equal(projectFromDawState(state).tracks[0].songGridInfo.length, 302000);
});

test('splitting an opened region saves both halves at the split beat', () => {
    let state = openFixture();
    const last = state.regions[2];
    const splitTime = beatsToSeconds(40.25, state.tempoMap);
    state = dawReducer(state, {
        type: 'SPLIT_REGION_AT',
        payload: { regionId: last.id, splitTime },
    });

    assert.deepEqual(sectionBeats(save(state)), [
        [0, 16, 0, 16],
        [16, 24, 8, 16],
        [24, 40.25, 16, 32.25],
        [40.25, 72, 32.25, 64],
    ]);
});

test('a cut on a beat is saved as that beat although song grids hold whole ms', () => {
    // 149.99 BPM: Rekordbox writes the edit grid in fractions of a ms but rounds the song grid.
    // Song beat 19 is rounded up and beat 56 down, so the cut at 37 lies 1 ms beside the beat.
    const msPerBeat = 60000 / 149.99;
    const grid = (position) =>
        Array.from(
            { length: 64 },
            (_, i) => `<beat index="${i}" bpm="149.99" position="${position(i * msPerBeat)}"/>`
        ).join('\n');
    const state = openFixture(
        FIXTURE.replace(
            /(<position>\s*<data>)[\s\S]*?(<\/data>)/,
            '$1<section start="0.0" end="44.0" songstart="19.0" songend="63.0"/>$2'
        )
            .replace(/(<orggrid[^>]*>\s*<data>)[\s\S]*?(<\/data>)/, `$1${grid(Math.round)}$2`)
            .replace(/(<mastergrid[^>]*>\s*<data>)[\s\S]*?(<\/data>)/, `$1${grid(Number)}$2`)
    );
    const cutAt = (beat) => {
        const regionId = state.regions[0].id;
        const splitTime = beatsToSeconds(beat, state.tempoMap);
        const payload = { regionId, splitTime };
        return sectionBeats(save(dawReducer(state, { type: 'SPLIT_REGION_AT', payload })));
    };

    // Whole beats and 1/8, the DAW's finest snap
    for (const beat of [...Array.from({ length: 43 }, (_, i) => i + 1), 10.125, 36.875]) {
        assert.deepEqual(cutAt(beat), [
            [0, beat, 19, 19 + beat],
            [beat, 44, 19 + beat, 63],
        ]);
    }
    // 10 ms after beat 10 is not beat 10
    const songEnd = cutAt(10 + 10 / msPerBeat)[0][3];
    assert.ok(Math.abs(songEnd - (29 + 10 / msPerBeat)) < 0.003, String(songEnd));
});

test('a duplicated region is saved where it was placed, not where it was copied from', () => {
    let state = openFixture();
    state = dawReducer(state, { type: 'SELECT_REGION', payload: state.regions[1].id });
    state = dawReducer(state, { type: 'DUPLICATE_SELECTION' });
    const saved = sectionBeats(save(state));

    assert.equal(saved.length, 4);
    assert.ok(
        saved.some(([s, e, ss, se]) => s === 24 && e === 32 && ss === 8 && se === 16),
        JSON.stringify(saved)
    );
});

test('a ripple delete moves the following sections on the timeline only', () => {
    let state = openFixture();
    state = dawReducer(state, { type: 'RIPPLE_DELETE', payload: state.regions[1].id });

    assert.deepEqual(sectionBeats(save(state)), [
        [0, 16, 0, 16],
        [16, 64, 16, 64],
    ]);
});

test('a grid shift is saved: song grid of a library track, mastergrid of an opened project', () => {
    const tempoMap = buildTempoMap(128, 20, 30000);
    let track = createInitialState({
        bpm: 128,
        tempoMap,
        regions: [{ id: 'r', timelineStart: 0, duration: 30, sourceStart: 0, sourceDuration: 30 }],
        trackMeta: { title: 'T', artist: 'A', album: '', filepath: 'C:/Music/t.mp3', id: '7' },
    });
    track = dawReducer(track, { type: 'SHIFT_GRID', payload: 0.05 });
    const savedTrack = save(track);
    assert.equal(savedTrack.tracks[0].songTempoMap[0].positionMs, 70);
    assert.equal(savedTrack.mastergrid, null);

    let opened = dawReducer(openFixture(), { type: 'SHIFT_GRID', payload: -0.01 });
    const savedOpened = save(opened);
    assert.equal(savedOpened.mastergrid.beats[1].positionMs, MS_PER_BEAT - 10);
    assert.equal(savedOpened.tracks[0].songTempoMap[0].positionMs, 20);
});

test('loading another track drops the opened project grids', () => {
    let state = openFixture();
    const nextGrid = buildTempoMap(140, 0, 10000);
    state = dawReducer(state, { type: 'SET_TEMPO_MAP', payload: nextGrid });
    const project = projectFromDawState(state);

    assert.equal(project.mastergrid, null);
    assert.equal(project.tracks[0].songTempoMap, nextGrid);
});

test('hot cues, memory cues and loops survive save + reopen', () => {
    let state = openFixture();
    const hot = { name: 'A', time: 1.234, red: 40, green: 255, blue: 0 };
    state = dawReducer(state, { type: 'SET_HOT_CUE', payload: { index: 0, cue: hot } });
    state = dawReducer(state, { type: 'ADD_MEMORY_CUE', payload: { name: 'M', time: 7.5 } });
    state = dawReducer(state, {
        type: 'ADD_LOOP',
        payload: { name: 'L', startTime: 3.75, endTime: 5.625, active: false },
    });
    const reopened = cuePointsToState(save(state).tracks[0].cuePoints);

    assert.deepEqual(reopened.hotCues[0], hot);
    assert.equal(reopened.memoryCues.length, 1);
    assert.equal(reopened.memoryCues[0].time, 7.5);
    assert.deepEqual([reopened.loops[0].startTime, reopened.loops[0].endTime], [3.75, 5.625]);
});

test('a 16-bar marker keeps its text through save + reopen', () => {
    // DjEditDaw's Auto-Cue adds { time, label }; the save wrote every memory cue as "Memory".
    let state = openFixture();
    state = dawReducer(state, {
        type: 'ADD_MEMORY_CUE',
        payload: { time: 7.5, label: '16 Bar 1' },
    });
    const reopened = cuePointsToState(save(state).tracks[0].cuePoints);

    assert.equal(reopened.memoryCues[0].name, '16 Bar 1');
});

test('the export length of a cut library track is the edit, not the source', () => {
    // PC: a 5:47 track cut to 5:18 showed 5:47 in the export dialog (state.totalDuration).
    let state = createInitialState({
        totalDuration: 30,
        regions: [{ id: 'r', timelineStart: 0, duration: 30, sourceStart: 0, sourceDuration: 30 }],
    });
    state = dawReducer(state, {
        type: 'SPLIT_REGION_AT',
        payload: { regionId: 'r', splitTime: 10 },
    });
    const right = state.regions.find((r) => r.timelineStart === 10);
    state = dawReducer(state, {
        type: 'SPLIT_REGION_AT',
        payload: { regionId: right.id, splitTime: 20 },
    });
    const middle = state.regions.find((r) => r.timelineStart === 10);
    state = dawReducer(state, { type: 'RIPPLE_DELETE', payload: middle.id });

    assert.equal(state.totalDuration, 30);
    assert.equal(timelineLength(state.regions), 20);
});
