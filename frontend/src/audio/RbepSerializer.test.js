/**
 * .rbep round trip: parse -> DAW state -> edit with the real dawReducer -> save -> parse.
 *
 *   node --import ./frontend/src/audio/dawState/dawReducer.test.resolver.mjs \
 *        --test frontend/src/audio/RbepSerializer.test.js
 *
 * The fixture has the layout Rekordbox writes (songgrid/orggrid, mastergrid, one-decimal
 * beats, prepared stubs) with made-up metadata.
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

// Node has no DOMParser: enough of one for the selectors parseRbep uses ("a", "a > b").
class El {
    constructor(name, attrs, parent) {
        this.name = name;
        this.attrs = attrs;
        this.parent = parent;
        this.children = [];
        this.text = '';
    }
    getAttribute(k) {
        return k in this.attrs ? this.attrs[k] : null;
    }
    hasAttribute(k) {
        return k in this.attrs;
    }
    get textContent() {
        return this.text + this.children.map((c) => c.textContent).join('');
    }
    *walk() {
        for (const c of this.children) {
            yield c;
            yield* c.walk();
        }
    }
    querySelectorAll(sel) {
        const parts = sel.split('>').map((s) => s.trim());
        const name = parts[parts.length - 1];
        const parentName = parts.length > 1 ? parts[parts.length - 2] : null;
        return [...this.walk()].filter(
            (e) => e.name === name && (!parentName || e.parent?.name === parentName)
        );
    }
    querySelector(sel) {
        return this.querySelectorAll(sel)[0] || null;
    }
}
const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" };
const unescape = (s) =>
    s.replace(/&(amp|lt|gt|quot|apos|#\d+);/g, (_, e) =>
        e[0] === '#' ? String.fromCodePoint(Number(e.slice(1))) : ENTITIES[e]
    );
globalThis.DOMParser = class {
    parseFromString(xml) {
        const root = new El('#document', {}, null);
        let cur = root;
        const re =
            /<\?[^>]*\?>|<\/([\w:-]+)\s*>|<([\w:-]+)((?:\s+[\w:-]+="[^"]*")*)\s*(\/?)>|([^<]+)/g;
        let m;
        while ((m = re.exec(xml))) {
            if (m[1]) cur = cur.parent;
            else if (m[2]) {
                const attrs = {};
                for (const a of m[3].matchAll(/([\w:-]+)="([^"]*)"/g)) attrs[a[1]] = unescape(a[2]);
                const el = new El(m[2], attrs, cur);
                cur.children.push(el);
                if (!m[4]) cur = el;
            } else if (m[5] && cur !== root) cur.text += unescape(m[5]);
        }
        return root;
    }
};

const MS_PER_BEAT = 60000 / 128;
// Rekordbox's number format: "20.0", "488.75".
const rb = (v) => (Number.isInteger(v) ? v.toFixed(1) : String(v));
const beats = (n, firstMs, indent) =>
    Array.from(
        { length: n },
        (_, i) =>
            `${indent}<beat index="${i}" bpm="128.0" position="${rb(firstMs + i * MS_PER_BEAT)}"/>`
    ).join('\n');

// 64-beat song (first beat 20 ms); edit: beats 0-16, 8-16 again, then 16-64 -> 72 beats.
// Layout, number format, entities, <prepared> cue and trailing elements as Rekordbox writes them.
const FIXTURE = `<?xml version="1.0" encoding="UTF-8"?>

<project>
  <info>
    <app>rekordbox</app>
    <version>1</version>
  </info>
  <tracks>
    <track trackid="1">
      <song id="1001" uuid="00000000-0000-4000-8000-000000000001">
        <title>Test &amp; Wavegro&#223;</title>
        <artist>Test Artist</artist>
        <album>Test Album</album>
        <filepath>C:/Music/test.flac</filepath>
      </song>
      <edit>
        <position>
          <data>
            <section start="0.0" end="16.0" songstart="0.0" songend="16.0"/>
            <section start="16.0" end="24.0" songstart="8.0" songend="16.0"/>
            <section start="24.0" end="72.0" songstart="16.0" songend="64.0"/>
          </data>
        </position>
        <volume>
          <data>
            <section start="0.0" end="72.0" vol="0.75"/>
          </data>
        </volume>
        <bpm>
          <data>
            <section start="0.0" end="72.0" bpm="128.0"/>
          </data>
        </bpm>
        <prepared>
          <hotcue>
            <data>
              <element cueid="0" loop="0" in="33.0" out="-1.797693134862316e308">
                <appended cueid="-1037917393" status="1" color="-1" looplennumer="0" looplendenom="0"
                          colortable="0">
                  <comment></comment>
                </appended>
              </element>
            </data>
          </hotcue>
          <memorycue>
            <data/>
          </memorycue>
          <activecensor>
            <data/>
          </activecensor>
        </prepared>
      </edit>
      <songgrid length="30000" bpm="128.0" indexoffset="1">
        <orggrid indexoffset="3">
          <data>
${beats(64, 20, '            ')}
          </data>
        </orggrid>
      </songgrid>
    </track>
  </tracks>
  <mastergrid indexoffset="2">
    <data>
${beats(72, 0, '      ')}
    </data>
  </mastergrid>
  <palettes/>
  <settings quantizebeat="0"/>
</project>
`;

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
