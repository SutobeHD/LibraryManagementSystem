import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { HOT_CUE_COLORS } from '../../audio/dawState/helpers.js';
import { announceSoundStart, onOtherSoundStart } from '../../utils/soundEvents.js';
import { withOverride } from '../../utils/rowOverrides.js';
import computeBeats from '../waveform/computeBeats.js';
import { buildMarkers, cueColor, namesThatFit } from './cueMarkers.js';
import { editorKeyAction, focusIsElsewhere, stepTime } from './editorKeys.js';
import {
    canEditCues,
    cueNotice,
    earlierEdit,
    editStatus,
    failedRead,
    editedTracks,
    flattenPlaylists,
    followLibrary,
    formatBeats,
    formatClock,
    gridEntries,
    gridNotice,
    isBaseChanged,
    isSettled,
    leftBehind,
    libraryKeyOf,
    libraryStep,
    needsPoll,
    neighbourIndex,
    openIndex,
    openStep,
    refreshRows,
    sourceLabel,
    withLocalCues,
} from './editorModel.js';
import { makeDraggable } from './markerDrag.js';
import { anchorScroll, wheelNotch, zoomStep } from './wheelZoom.js';
import { isEditorList, onOpenTrackEditor, openTrackEditor } from './openTrackEditor.js';

const key = (over) => ({ key: '', code: '', ...over });

test('keys: letters by key, digits by code, modifiers are left alone', () => {
    assert.deepEqual(editorKeyAction(key({ code: 'Space', key: ' ' })), { type: 'toggle' });
    assert.deepEqual(editorKeyAction(key({ code: 'Space', key: ' ', repeat: true })), {
        type: 'none',
    });
    assert.deepEqual(editorKeyAction(key({ key: 'ArrowLeft', code: 'ArrowLeft' })), {
        type: 'step',
        dir: -1,
        unit: 'beat',
    });
    assert.deepEqual(editorKeyAction(key({ key: 'ArrowRight', shiftKey: true })), {
        type: 'step',
        dir: 1,
        unit: 'bar',
    });
    assert.deepEqual(editorKeyAction(key({ key: '1', code: 'Digit1' })), { type: 'pad', slot: 0 });
    assert.deepEqual(editorKeyAction(key({ key: '8', code: 'Digit8' })), { type: 'pad', slot: 7 });
    assert.equal(editorKeyAction(key({ key: '9', code: 'Digit9' })), null);
    // Shift+1 on a German keyboard types "!".
    assert.deepEqual(editorKeyAction(key({ key: '!', code: 'Digit1', shiftKey: true })), {
        type: 'clear',
        slot: 0,
    });
    assert.equal(editorKeyAction(key({ key: '1', code: 'Digit1', ctrlKey: true })), null);
    assert.deepEqual(editorKeyAction(key({ key: 'Q', code: 'KeyQ' })), { type: 'quantize' });
    assert.deepEqual(editorKeyAction(key({ key: 'PageUp' })), { type: 'track', dir: -1 });
    // "+" sits on BracketRight there, "-" on Slash.
    assert.deepEqual(editorKeyAction(key({ key: '+', code: 'BracketRight' })), {
        type: 'zoom',
        dir: 1,
    });
    assert.deepEqual(editorKeyAction(key({ key: '-', code: 'Slash' })), { type: 'zoom', dir: -1 });
    assert.equal(editorKeyAction(key({ key: 'q', ctrlKey: true })), null);
    assert.equal(editorKeyAction(key({ key: 'z', code: 'KeyY' })), null);
});

test('keys: cues, loops, undo and redo; a held key does its thing once', () => {
    const single = {
        m: 'memory',
        i: 'loopIn',
        O: 'loopOut',
        l: 'loop',
        Delete: 'remove',
        F2: 'rename',
    };
    for (const [name, type] of Object.entries(single)) {
        assert.deepEqual(editorKeyAction(key({ key: name })), { type });
        assert.deepEqual(editorKeyAction(key({ key: name, repeat: true })), { type: 'none' });
        assert.equal(editorKeyAction(key({ key: name, ctrlKey: true })), null);
    }
    assert.deepEqual(editorKeyAction(key({ key: '3', code: 'Digit3', repeat: true })), {
        type: 'none',
    });
    // By letter: a German keyboard has Z where an English one has Y.
    const ctrl = (over) => editorKeyAction(key({ ctrlKey: true, ...over }));
    assert.deepEqual(ctrl({ key: 'z', code: 'KeyY' }), { type: 'undo' });
    assert.deepEqual(ctrl({ key: 'y', code: 'KeyZ' }), { type: 'redo' });
    assert.deepEqual(ctrl({ key: 'Z', shiftKey: true }), { type: 'redo' });
    assert.deepEqual(ctrl({ key: 'z', repeat: true }), { type: 'undo' });
    assert.deepEqual(editorKeyAction(key({ key: 'z', metaKey: true })), { type: 'undo' });
    // AltGr arrives as Ctrl+Alt.
    assert.equal(ctrl({ key: 'z', altKey: true }), null);
    assert.equal(ctrl({ key: 'Y', shiftKey: true }), null);
});

test('keys: a text field, menu or dialog keeps them, the page and the nav do not', () => {
    const body = { tagName: 'BODY' };
    const inPage = { tagName: 'BUTTON' };
    const root = { contains: (el) => el === inPage };
    const outside = (hit) => ({ tagName: 'BUTTON', closest: () => (hit ? {} : null) });
    assert.equal(focusIsElsewhere(null, root, body), false);
    assert.equal(focusIsElsewhere(body, root, body), false);
    assert.equal(focusIsElsewhere(inPage, root, body), false);
    assert.equal(focusIsElsewhere(outside(false), root, body), false);
    assert.equal(focusIsElsewhere(outside(true), root, body), true);
    for (const tagName of ['INPUT', 'TEXTAREA', 'SELECT']) {
        assert.equal(focusIsElsewhere({ tagName }, root, body), true);
    }
});

test('steps: next / previous beat and bar, fixed steps without a grid', () => {
    const grid = Array.from({ length: 16 }, (_, i) => ({
        time: 0.1 + i * 0.5,
        bpm: 120,
        beat: (i % 4) + 1,
    }));
    const beats = computeBeats(grid, 120, 8);
    const step = (time, dir, unit, playing) =>
        Number(stepTime({ time, dir, unit, beats, duration: 8, playing }).toFixed(3));
    assert.equal(step(0.1, 1, 'beat'), 0.6);
    assert.equal(step(0.6, -1, 'beat'), 0.1);
    assert.equal(step(0.6, 1, 'bar'), 2.1);
    assert.equal(step(2.6, -1, 'bar'), 2.1);
    assert.equal(step(2.1, -1, 'bar'), 0.1);
    assert.equal(step(0.1, -1, 'beat'), 0);
    // Parked just after a beat goes back to it; while playing to the one before.
    assert.equal(step(1.15, -1, 'beat'), 1.1);
    assert.equal(step(1.15, -1, 'beat', true), 0.6);

    const free = (time, dir, unit) =>
        Number(stepTime({ time, dir, unit, beats: [], duration: 8 }).toFixed(3));
    assert.equal(free(1, 1, 'beat'), 1.01);
    assert.equal(free(1, -1, 'bar'), 0);
    assert.equal(free(7.8, 1, 'bar'), 8);
});

const CUES = [
    { id: 3, slot: -1, in_ms: 9000, out_ms: 11000, name: '', rgb: null },
    { id: 2, slot: 1, in_ms: 4000, out_ms: null, name: 'Drop', rgb: null },
    { id: 1, slot: 0, in_ms: 1000, out_ms: 3000, name: ' Intro ', rgb: [1, 2, 3] },
];

test('markers: kinds, seconds, order and colours', () => {
    const markers = buildMarkers(CUES);
    assert.deepEqual(
        markers.map((m) => [m.id, m.kind, m.letter, m.name, m.start, m.end]),
        [
            ['1', 'hot', 'A', 'Intro', 1, 3],
            ['2', 'hot', 'B', 'Drop', 4, null],
            ['3', 'memory', '', '', 9, 11],
        ]
    );
    assert.equal(markers[0].color, 'rgb(1, 2, 3)');
    const b = HOT_CUE_COLORS[1];
    assert.equal(markers[1].color, `rgb(${b.red}, ${b.green}, ${b.blue})`);
    assert.equal(cueColor({ slot: -1, rgb: null }), 'rgb(255, 255, 255)');
    assert.deepEqual(buildMarkers(null), []);
});

test('markers: overlapping flags keep the letter only', () => {
    const markers = buildMarkers(CUES);
    assert.deepEqual([...namesThatFit(markers, 100)], ['1', '2']);
    // 3 s apart at 10 px/s = 30 px: "Intro" no longer fits, the last flag always does.
    assert.deepEqual([...namesThatFit(markers, 10)], ['2']);
});

test('previous / next follow the shown order', () => {
    const list = [{ id: 'a' }, { ID: 'b' }, { id: 'a' }, { id: 'c' }];
    assert.equal(neighbourIndex(list, 'b', 1), 2);
    assert.equal(neighbourIndex(list, 'b', -1), 0);
    assert.equal(neighbourIndex(list, 'a', -1), -1);
    assert.equal(neighbourIndex(list, 'c', 1), -1);
    // The second "a" of a playlist goes on to "c", not back to "b".
    assert.equal(neighbourIndex(list, 'a', 1, { item: list[2], index: 2 }), 3);
    assert.equal(neighbourIndex(list, 'a', 1, { item: list[1], index: 1 }), 1);
    assert.equal(neighbourIndex([], 'a', 1), -1);
    assert.equal(neighbourIndex(list, '', 1), -1);
});

test('an open track outside the list leads into it', () => {
    const list = [{ id: 'b1' }, { id: 'b2' }, { id: 'b3' }];
    const openRow = { item: { id: 'a7' }, index: 1 };
    assert.equal(openIndex(list, 'a7', openRow), -1);
    assert.equal(neighbourIndex(list, 'a7', 1, openRow), 0);
    assert.equal(neighbourIndex(list, 'a7', -1, openRow), 2);
});

test('the open row of a track listed twice is the one that was opened', () => {
    const list = [{ id: 'a' }, { id: 'b' }, { id: 'a' }, { id: 'c' }];
    const { openRow } = openStep('', list[2], { list });
    assert.equal(openIndex(list, 'a', openRow), 2);
    assert.equal(openIndex(list, 'a'), 0);
    // Previous from "c".
    const back = neighbourIndex(list, 'c', -1, { item: list[3], index: 3 });
    assert.equal(openIndex(list, 'a', openStep('c', list[back], { list }).openRow), 2);
    // Sorted or searched: the same object at another place.
    assert.equal(openIndex([list[0], list[2]], 'a', openRow), 1);
    // Read again: new objects at the same places.
    const fresh = list.map((t) => ({ ...t }));
    assert.equal(openIndex(fresh, 'a', openRow), 2);
    // Edited in place (e.g. BPM): the table hands over a copy.
    const { merged } = withOverride(new Map(), list[2], { BPM: 128 }).get('a');
    assert.equal(openIndex(list, 'a', openStep('', merged, { list }).openRow), 2);
});

test('opening the open track again keeps its wave and only moves the row', () => {
    const list = [{ id: 'a' }, { ID: 'b' }, { id: 'a' }];
    const rowAt = (index) => ({ item: list[index], index });
    assert.deepEqual(openStep('a', list[0], { list }), { load: false, openRow: rowAt(0) });
    // The second "a" of a playlist, not the first one.
    assert.deepEqual(openStep('a', list[2], { list, play: true }), {
        load: false,
        openRow: rowAt(2),
    });
    assert.deepEqual(openStep('a', list[1], { list, play: true }), {
        load: true,
        openRow: rowAt(1),
        autoplay: true,
    });
    assert.deepEqual(openStep('', { id: 'a' }), {
        load: true,
        openRow: { item: { id: 'a' }, index: -1 },
        autoplay: false,
    });
});

test('another library replaces what was read, the same one only refreshes it', () => {
    const live = libraryKeyOf({ loaded: true, mode: 'live', path: '/db/master.db' });
    const xml = libraryKeyOf({ loaded: true, mode: 'xml', path: '/a.xml' });
    const otherXml = libraryKeyOf({ loaded: true, mode: 'xml', path: '/b.xml' });
    assert.equal(libraryKeyOf({ loaded: false, mode: 'live' }), '');
    assert.equal(libraryStep({ last: '', now: '' }, live), 'refresh');
    assert.equal(libraryStep({ last: live, now: live }, ''), '');
    assert.equal(libraryStep({ last: live, now: '' }, live), 'refresh');
    assert.equal(libraryStep({ last: live, now: '' }, xml), 'replace');
    assert.equal(libraryStep({ last: xml, now: xml }, otherXml), 'replace');
    assert.equal(libraryStep({ last: xml, now: xml }, xml), '');
});

test('an import into the same XML file is another library', () => {
    const status = { loaded: true, mode: 'xml', path: 'rekordbox.xml', tracks: 1 };
    const first = libraryKeyOf({ ...status, replaced: 1 });
    const second = libraryKeyOf({ ...status, replaced: 2 });
    assert.equal(libraryStep({ last: first, now: first }, second), 'replace');
    // Unload, then import.
    assert.equal(libraryStep({ last: first, now: '' }, second), 'replace');
    // An edit changes the counts, not the library.
    assert.equal(libraryKeyOf({ ...status, replaced: 1, tracks: 2 }), first);
});

test('hidden library views start over with another library only', () => {
    const status = { loaded: true, mode: 'xml', path: 'rekordbox.xml', tracks: 4 };
    const xmlA = libraryKeyOf({ ...status, replaced: 0 });
    const xmlB = libraryKeyOf({ ...status, replaced: 1 });
    let seen = { last: '', now: '', serial: 0 };
    const serialAfter = (libraryKey) => (seen = followLibrary(seen, libraryKey)).serial;
    assert.equal(serialAfter(xmlA), 0, 'the first library keeps the views');
    assert.equal(serialAfter(''), 0);
    assert.equal(serialAfter(xmlA), 0, 'so does the same one after a backend restart');
    assert.equal(serialAfter(xmlB), 1, 'an XML import does not');
    serialAfter('');
    assert.equal(serialAfter(xmlA), 2);

    const main = readFileSync(new URL('../../main.jsx', import.meta.url), 'utf8');
    for (const view of ['library', 'artist-hub', 'ranking'])
        assert.ok(main.includes('key={`eb-' + view + '-${shownLibrary.serial}`}'), view);
});

test('a refresh asks again after a settled answer', () => {
    const edits = { cues: { state: 'ok' }, grid: { state: 'none' } };
    assert.equal(isSettled({ status: 'ready', edits, attempt: 0 }, 0), true);
    assert.equal(isSettled({ status: 'ready', edits, attempt: 0 }, 1), false);
    assert.equal(isSettled({ status: 'error', edits: null, attempt: 1 }, 1), true);
    const loading = { ...edits, grid: { state: 'loading' } };
    assert.equal(isSettled({ status: 'ready', edits: loading, attempt: 1 }, 1), false);
});

test('an opened list takes over renamed files and keeps its order', () => {
    const rows = [
        { id: 'b', path: '/old.mp3', PlayedAt: 1 },
        { id: 'gone', path: '/g.mp3' },
    ];
    const library = [{ id: 'a' }, { id: 'b', path: '/new.mp3' }];
    assert.deepEqual(refreshRows(rows, library), [
        { id: 'b', path: '/new.mp3', PlayedAt: 1 },
        { id: 'gone', path: '/g.mp3' },
    ]);
});

test('playlist picker keeps folders as headings', () => {
    const tree = [
        { ID: 1, Name: 'Folder', Type: '0', Children: [{ ID: 2, Name: 'In', Type: '1' }] },
        { ID: 3, Name: 'Smart', Type: '4', Children: [] },
    ];
    assert.deepEqual(flattenPlaylists(tree), [
        { id: '1', name: 'Folder', depth: 0, folder: true },
        { id: '2', name: 'In', depth: 1, folder: false },
        { id: '3', name: 'Smart', depth: 0, folder: false },
    ]);
});

test('a grid is only drawn when one was read', () => {
    const ok = { state: 'ok', items: [{ time_ms: 500, bpm_x100: 12800, beat: 1 }] };
    assert.deepEqual(gridEntries(ok), [{ time: 0.5, bpm: 128, beat: 1 }]);
    for (const state of ['none', 'loading', 'error']) {
        assert.deepEqual(gridEntries({ ...ok, state }), []);
    }
    assert.equal(gridNotice(ok), '');
    assert.equal(gridNotice({ state: 'ok', items: [] }), 'No beatgrid');
    assert.equal(gridNotice({ state: 'none' }), 'No beatgrid');
    assert.equal(gridNotice({ state: 'loading' }), 'Beatgrid loading...');
    assert.equal(gridNotice({ state: 'error' }), 'Beatgrid could not be read');
});

test('status texts', () => {
    assert.equal(formatClock(28.171), '00:28.171');
    assert.equal(formatClock(347.82), '05:47.820');
    assert.equal(formatClock(59.9999), '01:00.000');
    assert.equal(formatClock(undefined), '00:00.000');
    assert.deepEqual([0.5, 1, 16].map(formatBeats), ['1/2 beat', '1 beat', '16 beats']);
    const edits = { cues: { state: 'ok', source: 'rekordbox', cue_source: 'mirror' } };
    assert.equal(sourceLabel(edits, 'live'), 'From Rekordbox');
    assert.equal(sourceLabel(edits, 'xml'), 'From Rekordbox XML');
    assert.equal(
        sourceLabel({ cues: { source: 'app' } }, 'live'),
        'Saved in this app - not in Rekordbox or on USB yet'
    );
    assert.equal(cueNotice({ state: 'error' }, 'No cues'), 'Cues could not be read');
    assert.equal(cueNotice({ state: 'ok' }, 'No cues'), 'No cues');
    assert.equal(needsPoll({ cues: { state: 'ok' }, grid: { state: 'loading' } }), true);
    assert.equal(needsPoll(edits), false);
});

const APP_CUES = {
    state: 'ok',
    source: 'app',
    cue_source: 'mirror',
    base_cue_source: 'mirror',
    base_token: 't',
    current_token: 't',
    base_changed: false,
    items: [{ id: 'a' }],
};

test('header: tells saving, saved, not saved and changed in Rekordbox apart', () => {
    const edits = { cues: APP_CUES };
    const text = (over) => {
        const { text: line, tone, action } = editStatus({ edits, libraryMode: 'live', ...over });
        return [line, tone, action];
    };
    const saved = ['Saved in this app - not in Rekordbox or on USB yet', 'app', ''];
    assert.deepEqual(text({ entry: null }), saved);
    assert.deepEqual(text({ entry: { dirty: false, status: 'idle' } }), saved);
    for (const status of ['idle', 'waiting', 'saving'])
        assert.deepEqual(text({ entry: { dirty: true, status } }), ['Saving...', '', '']);
    for (const status of ['failed', 'stuck'])
        assert.deepEqual(text({ entry: { dirty: true, status } }), ['Not saved', 'bad', 'retry']);
    assert.deepEqual(text({ entry: { dirty: true, status: 'conflict' } }), [
        'Not saved',
        'bad',
        'choose',
    ]);
    // Nothing is being sent while no library is open.
    assert.deepEqual(text({ entry: { dirty: true, status: 'waiting' }, isOpen: false }), [
        'Not saved',
        'bad',
        '',
    ]);
    assert.deepEqual(text({ edits: { cues: { ...APP_CUES, base_changed: true } } }), [
        'Changed in Rekordbox since your edit',
        'warn',
        'choose',
    ]);
    assert.deepEqual(text({ edits: { cues: { ...APP_CUES, source: 'rekordbox' } } }), [
        'From Rekordbox',
        '',
        '',
    ]);
    assert.equal(text({ edits: null })[0], '');
});

test('header: another cue source counts as changed only with another state', () => {
    assert.equal(isBaseChanged(APP_CUES), false);
    assert.equal(isBaseChanged({ ...APP_CUES, base_changed: true }), true);
    const other = { ...APP_CUES, base_cue_source: 'db' };
    assert.equal(isBaseChanged(other), false);
    assert.equal(isBaseChanged({ ...other, current_token: 'u' }), true);
    assert.equal(isBaseChanged({ ...other, current_token: null }), false);
    assert.equal(isBaseChanged({ ...other, current_token: 'u', source: 'rekordbox' }), false);
});

test('an answer of GET shows the cues made here, once they were read', () => {
    const mine = [{ id: 'b' }];
    const edits = { track: 1, cues: { ...APP_CUES, source: 'rekordbox' }, grid: 2 };
    assert.equal(withLocalCues(edits, null), edits);
    const shown = withLocalCues(edits, { items: mine, part: edits.cues });
    assert.equal(shown.cues.items, mine);
    assert.equal(shown.grid, 2);
    const none = { cues: { state: 'none', items: [] } };
    assert.equal(withLocalCues(none, { items: mine, part: none.cues }).cues.state, 'ok');
    assert.equal(withLocalCues(none, { items: [], part: none.cues }).cues.state, 'none');
    for (const state of ['loading', 'error']) {
        const unread = { cues: { state, items: [] } };
        assert.equal(withLocalCues(unread, { items: mine, part: null }), unread);
        assert.equal(canEditCues(unread.cues), false);
    }
});

test('list: a dot for stored cue edits, the save queue knows the newest', () => {
    const row = (content_id, name, rev) => ({ content_id, parts: [{ part: name, rev }] });
    const rows = [row('1', 'cues', 3), row('2', 'grid', 1), row(4, 'cues', 5)];
    assert.deepEqual(
        [...editedTracks(rows, new Map())],
        [
            ['1', { rev: 3, unsaved: false }],
            ['4', { rev: 5, unsaved: false }],
        ]
    );
    const marks = new Map([
        ['1', 'none'],
        ['4', 'unsaved'],
        ['9', 'edited'],
    ]);
    assert.deepEqual(
        [...editedTracks(rows, marks)],
        [
            ['4', { rev: 5, unsaved: true }],
            ['9', { rev: null, unsaved: false }],
        ]
    );
});

/** A handle at 10 s on a wave of 10 px a second, and what a drag of it reports. */
async function dragged(run) {
    const before = globalThis.window;
    globalThis.window = new EventTarget();
    try {
        const seen = [];
        const handle = new EventTarget();
        handle.setPointerCapture = () => {};
        const cancel = makeDraggable(handle, {
            start: 10,
            timeAt: (x) => x / 10,
            snap: (time, free) => (free ? time : Math.round(time)),
            show: (time) => seen.push(`show ${time}`),
            onStart: () => seen.push('start'),
            onEnd: () => seen.push('end'),
            onDrop: (time) => seen.push(`drop ${time}`),
            onClick: () => seen.push('click'),
        });
        const fire = (type, over) =>
            handle.dispatchEvent(Object.assign(new Event(type), { button: 0, ...over }));
        const press = (name) =>
            window.dispatchEvent(
                Object.assign(new Event('keydown', { cancelable: true }), { key: name })
            );
        run({ fire, press, cancel });
        // The guard against the click after a drag goes with a timer.
        await new Promise((done) => setTimeout(done, 1));
        return seen;
    } finally {
        globalThis.window = before;
    }
}

test('drag: snaps while it moves, reports the release only', async () => {
    // Grabbed 0.2 s beside the cue: that distance stays.
    const seen = await dragged(({ fire }) => {
        fire('pointerdown', { clientX: 102 });
        fire('pointermove', { clientX: 104 });
        fire('pointermove', { clientX: 125 });
        fire('pointermove', { clientX: 125, altKey: true });
        fire('pointerup');
    });
    assert.deepEqual(seen, ['start', 'show 12', 'show 12.3', 'show 10', 'end', 'drop 12.3']);
});

test('drag: a press without a move is a click, Escape and a redraw put the cue back', async () => {
    const click = await dragged(({ fire }) => {
        fire('pointerdown', { clientX: 100 });
        fire('pointermove', { clientX: 103 });
        fire('pointerup');
        fire('click');
    });
    assert.deepEqual(click, ['click']);
    const back = ['start', 'show 20', 'show 10', 'end'];
    for (const end of [({ press }) => press('Escape'), ({ cancel }) => cancel()]) {
        const seen = await dragged((h) => {
            h.fire('pointerdown', { clientX: 100 });
            h.fire('pointermove', { clientX: 200 });
            end(h);
            h.fire('pointermove', { clientX: 300 });
            h.fire('pointerup');
        });
        assert.deepEqual(seen, back);
    }
    const right = await dragged(({ fire }) => {
        fire('pointerdown', { clientX: 100, button: 2 });
        fire('pointermove', { clientX: 200, button: 2 });
        fire('pointerup', { button: 2 });
    });
    assert.deepEqual(right, []);
});

test('window events: open a track with its list; other views pause', () => {
    const before = globalThis.window;
    globalThis.window = new EventTarget();
    try {
        const seen = [];
        const stop = onOpenTrackEditor((d) => seen.push(d));
        const tracks = [{ id: 'a' }];
        openTrackEditor(tracks[0], { tracks, playlistId: '7' });
        openTrackEditor(null);
        stop();
        openTrackEditor(tracks[0]);
        assert.deepEqual(seen, [{ track: tracks[0], tracks, playlistId: '7' }]);
        assert.equal(isEditorList('track-editor:collection'), true);
        assert.equal(isEditorList(7), false);
        assert.equal(isEditorList(null), false);

        const paused = [];
        const stops = ['ranking', 'studio'].map((o) => onOtherSoundStart(o, () => paused.push(o)));
        announceSoundStart('track-editor');
        announceSoundStart('ranking');
        stops.forEach((s) => s());
        announceSoundStart('track-editor');
        assert.deepEqual(paused, ['ranking', 'studio', 'studio']);
    } finally {
        globalThis.window = before;
    }
});

test('page: a backend that goes away leaves the loaded track and its cues on screen', () => {
    const answered = (status, detail) =>
        Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
    const loaded = { id: '1', attempt: 0, status: 'ready', edits: { cues: {} }, message: '' };
    const none = { id: null, attempt: 0, status: 'loading', edits: null, message: '' };
    // No answer, the bare 500 of the dev proxy, starting up, an old session.
    const away = [new Error('Network Error'), answered(500), answered(503, 'x'), answered(401)];
    for (const err of away) assert.equal(failedRead(loaded, '1', 1, err), loaded);

    const gone = failedRead(loaded, '1', 1, answered(404, 'track not found'));
    assert.deepEqual(
        [gone.status, gone.edits, gone.attempt, gone.message],
        ['error', null, 1, 'Track could not be read: track not found']
    );
    assert.equal(failedRead(loaded, '1', 1, answered(500, 'edit damaged')).status, 'error');
    // Nothing of this track on screen yet.
    assert.equal(failedRead(loaded, '2', 1, answered(500)).status, 'error');
    assert.equal(failedRead(none, '1', 0, answered(503, 'library is loading')).status, 'loading');
    assert.equal(failedRead(none, '1', 0, answered(503, 'no library is loaded')).status, 'error');
});

test('Ctrl+wheel: a notch is one step, small touchpad moves add up', () => {
    const run = (...deltas) => {
        let sum = 0;
        return deltas.map((deltaY) => {
            const res = wheelNotch(sum, { deltaY });
            sum = res.sum;
            return res.dir;
        });
    };
    assert.deepEqual(run(-100, -100, 100), [1, 1, -1]);
    assert.deepEqual(run(-12, -12, -12, -12), [0, 0, 1, 0]);
    assert.deepEqual(run(-20, 20, 20), [0, 0, -1], 'another direction starts again');
    assert.equal(wheelNotch(0, { deltaY: 3, deltaMode: 1 }).dir, -1);
    assert.equal(wheelNotch(0, { deltaY: 0, deltaMode: 1 }).dir, 0);
    const steps = [10, 25, 50];
    assert.deepEqual(
        [zoomStep(steps, 25, 1), zoomStep(steps, 50, 1), zoomStep(steps, 10, -1)],
        [50, 50, 10]
    );
});

test('Ctrl+wheel: the time under the pointer stays there', () => {
    // 100 s at 50 px/s.
    assert.equal(anchorScroll({ time: 40, x: 300 }, 100, 5000), 1700);
    assert.equal(anchorScroll({ time: 1, x: 300 }, 100, 5000), 0);
    assert.equal(anchorScroll({ time: 100, x: 800 }, 100, 5000), 4200);
    // A short track fills the view: it is wider than its zoom says.
    assert.equal(anchorScroll({ time: 2, x: 400 }, 4, 800), 0);
    assert.equal(anchorScroll({ time: 0, x: 0 }, 0, 800), 0);
});

const stored = (content_id, path, over) => ({
    content_id,
    parts: [{ part: 'cues', rev: 1, updated_at: over?.at || '2026-01-01T00:00:00Z' }],
    path,
    in_library: false,
    ...over,
});

test('earlier entry: same file under another id, the newest edit of several', () => {
    const rows = [
        stored('1', 'C:\\Tracks\\a.mp3'),
        stored('2', 'c:/tracks/A.mp3', { at: '2026-03-01T00:00:00Z' }),
        stored('3', 'C:/tracks/a.mp3', { at: '2026-09-01T00:00:00Z', in_library: true }),
        stored('4', 'C:/tracks/b.mp3', { parts: [{ part: 'grid', rev: 1 }] }),
        stored('5', ''),
        stored('6', 'soundcloud:tracks:1'),
    ];
    assert.equal(earlierEdit(rows, 'C:/Tracks/a.mp3')?.content_id, '2');
    assert.equal(earlierEdit(rows.slice(0, 1), 'C:/Tracks/a.mp3')?.content_id, '1');
    for (const path of ['C:/tracks/b.mp3', '', undefined, 'soundcloud:tracks:1', 'C:/x.mp3'])
        assert.equal(earlierEdit(rows, path), null);
});

test('footer: edits without a track, not those taken over', () => {
    const rows = [
        stored('1', 'C:/a.mp3'),
        stored('2', 'C:/b.mp3'),
        stored('3', 'c:/B.mp3', { in_library: true }),
        stored('4', ''),
        stored(5, 'C:/c.mp3'),
    ];
    const ids = (taken, edited) =>
        leftBehind(rows, new Map(taken), new Map(edited.map((id) => [id, {}]))).map(
            (r) => r.content_id
        );
    assert.deepEqual(ids([], ['3']), ['1', '4', 5]);
    assert.deepEqual(ids([['5', ['7', '8']]], ['3', '8']), ['1', '4']);
    // Undone or discarded since: the old edit has no track again.
    assert.deepEqual(ids([['5', ['7', '8']]], []), ['1', '2', '4', 5]);
});
