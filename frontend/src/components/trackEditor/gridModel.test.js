import assert from 'node:assert/strict';
import test from 'node:test';

import { expandBeatGrid } from '../../audio/beatGrid.js';
import { editStatus, editedTracks, gridEntries, gridNotice, withLocalGrid } from './editorModel.js';
import { editorKeyAction } from './editorKeys.js';
import { createGridHold } from './gridHold.js';
import {
    SEVERAL_TEMPOS,
    bpmAt,
    firstBeatAt,
    formatBpm,
    gridEnd,
    gridToPosition,
    newGrid,
    packGrid,
    parseBpm,
    sameGrid,
    scaleGridBpm,
    setGridBpm,
    shiftGrid,
    tempoOf,
    unpackGrid,
} from './gridModel.js';
import { createHistory } from './history.js';
import { createSaveQueue } from './saveQueue.js';

const END = 600_000;
const even = (bpm, first, count, beat = 1) =>
    Array.from({ length: count }, (_, i) => ({
        time_ms: Math.round(first + (i * 60_000) / bpm),
        bpm_x100: Math.round(bpm * 100),
        beat: ((beat - 1 + i) % 4) + 1,
    }));
const times = (beats) => beats.map((b) => b.time_ms);
const counts = (beats) => beats.map((b) => b.beat).join('');

const GRID = even(120, 5, 16);
// 120 BPM, then 100 BPM from 4005 ms on.
const TWO = [...even(120, 5, 8), ...even(100, 4005, 8)];

test('grid: BPM texts with point and comma', () => {
    assert.equal(parseBpm('128,5'), 12850);
    assert.equal(parseBpm(' 128.03 '), 12803);
    assert.equal(parseBpm('128.'), 12800);
    assert.equal(parseBpm('1.005'), 101);
    for (const bad of ['', 'abc', '-5', '1e3', '12.3.4', '1234', null])
        assert.equal(parseBpm(bad), null);
    assert.equal(formatBpm(12850), '128.50');
});

test('grid: a shift moves every beat and nothing else', () => {
    const { items } = shiftGrid(GRID, 10, END);
    assert.deepEqual(
        times(items),
        times(GRID).map((t) => t + 10)
    );
    assert.equal(counts(items), counts(GRID));
    assert.equal(times(GRID)[0], 5);
    assert.equal(shiftGrid(GRID, 0, END).items, GRID);
    assert.deepEqual(
        times(shiftGrid(TWO, -3, END).items),
        times(TWO).map((t) => t - 3)
    );
});

test('grid: a shift below 0 keeps the count, and the way back restores the start', () => {
    let now = GRID;
    for (let i = 0; i < 60; i++) now = shiftGrid(now, -10, END).items;
    // 600 ms to the left: the beats of 5 and 505 ms are out, the 3 comes first.
    assert.equal(now.length, 14);
    assert.deepEqual(now[0], { time_ms: 405, bpm_x100: 12000, beat: 3 });
    for (let i = 0; i < 60; i++) now = shiftGrid(now, 10, END).items;
    assert.equal(now, GRID);
    // The other end.
    const long = shiftGrid(GRID, 1000, 7600).items;
    assert.equal(long.at(-1).time_ms, 7505);
    assert.equal(long.length, 14);
    assert.equal(shiftGrid(long, -1000, 7600).items, GRID);
    // Never an empty grid.
    assert.equal(shiftGrid(GRID, -9000, END).items, GRID);
});

test('grid: the nearest beat goes to the playhead and takes the others along', () => {
    const { items } = gridToPosition(GRID, 1100, END);
    assert.equal(items[2].time_ms, 1100);
    assert.deepEqual(
        times(items),
        times(GRID).map((t) => t + 95)
    );
    // The beat of 1505 ms goes back by 205, the first one leaves the track.
    assert.equal(times(gridToPosition(GRID, 1300, END).items)[2], 1300);
    assert.deepEqual(times(gridToPosition(TWO, 4700.4, END).items)[9], 4700);
    // Behind the last entry the wave shows further beats: 8005 is one of them.
    assert.equal(gridToPosition(GRID, 8025, END).items[0].time_ms, 25);
    assert.equal(gridToPosition(GRID, 1005, END).items, GRID);
    assert.ok(gridToPosition([], 5, END).error);
});

test('grid: "this beat is 1" counts in fours both ways and keeps the times', () => {
    const { items } = firstBeatAt(GRID, 1490, END);
    assert.equal(counts(items), '2341234123412341');
    assert.deepEqual(times(items), times(GRID));
    assert.equal(counts(firstBeatAt(TWO, 4600, END).items), '4123412341234123');
    assert.equal(firstBeatAt(GRID, 5, END).items, GRID);
    // One entry per tempo: the count goes by the beats shown between them.
    const sparse = [GRID[0], { time_ms: 3005, bpm_x100: 6000, beat: 3 }];
    assert.equal(counts(firstBeatAt(sparse, 500, END).items), '42');
    const shown = (beats) => expandBeatGrid(gridEntries({ state: 'ok', items: beats }), 8);
    const one = shown(firstBeatAt(sparse, 500, END).items);
    assert.equal(one.map((b) => b.beat).join(''), '41234123412'.slice(0, one.length));
});

test('grid: "this beat is 1" keeps the beats a shift pushed out', () => {
    for (const [ms, endMs, left] of [
        [-10, END, 15],
        [-600, END, 14],
        [1000, 7600, 14],
    ]) {
        const moved = shiftGrid(GRID, ms, endMs).items;
        assert.equal(moved.length, left);
        const one = firstBeatAt(moved, 2005 + ms, endMs).items;
        assert.deepEqual(times(one), times(moved));
        assert.equal(one.find((b) => b.time_ms === 2005 + ms).beat, 1);
        // 2005 ms was a 1 already: now the beat before it.
        const other = firstBeatAt(one, 1505 + ms, endMs).items;
        assert.equal(other.find((b) => b.time_ms === 1505 + ms).beat, 1);
        const back = shiftGrid(other, -ms, endMs).items;
        assert.deepEqual(times(back), times(GRID));
        assert.equal(counts(back), '2341234123412341');
        // Half of the way back, too: in one piece or in two it is the same grid.
        const half = shiftGrid(other, -ms / 2, endMs).items;
        assert.deepEqual(shiftGrid(half, -ms / 2, endMs).items, back);
    }
    // The beat next to 0 is the one shown, not the nearer one that is out.
    const out = firstBeatAt(shiftGrid(GRID, -10, END).items, 0, END).items;
    assert.deepEqual(out[0], { time_ms: 495, bpm_x100: 12000, beat: 1 });
    assert.equal(counts(shiftGrid(out, 10, END).items), '4123412341234123');
    // Beats only Rekordbox may keep do not come back with an edit in between.
    const odd = [{ time_ms: 5, bpm_x100: 0, beat: 1 }, ...GRID.slice(1)];
    const edited = firstBeatAt(shiftGrid(odd, -600, END).items, 405, END).items;
    assert.deepEqual(times(shiftGrid(edited, 600, END).items), times(GRID.slice(1)));
});

test('grid: another tempo turns around the beat at the playhead', () => {
    const { items } = setGridBpm(GRID, 12500, 2000, 8000);
    const kept = items.find((b) => b.time_ms === 2005);
    assert.deepEqual(kept, { time_ms: 2005, bpm_x100: 12500, beat: 1 });
    assert.equal(items[0].time_ms, 85);
    assert.equal(items[0].beat, 1);
    assert.equal(items.at(-1).time_ms, 7765);
    assert.ok(items.every((b) => b.bpm_x100 === 12500));
    assert.equal(setGridBpm(GRID, 12000, 2000, END).items, GRID);
    for (const bad of [0, 999, 65536, NaN, null]) assert.ok(setGridBpm(GRID, bad, 0, END).error);
});

test('grid: no drift over ten minutes at 128.03 BPM', () => {
    const { items } = newGrid(12803, 300_000, END);
    const one = items.findIndex((b) => b.time_ms === 300_000);
    items.forEach((b, i) => {
        const exact = 300_000 + ((i - one) * 60_000) / 128.03;
        assert.ok(Math.abs(b.time_ms - exact) < 1, `beat ${i}: ${b.time_ms} / ${exact}`);
        if (i) assert.equal(b.beat, (items[i - 1].beat % 4) + 1);
    });
    assert.equal(items[one].beat, 1);
    assert.ok(items[0].time_ms >= 0 && items[0].time_ms < 469);
    assert.ok(END - items.at(-1).time_ms < 469);
});

test('grid: twice and half, back at the same playhead', () => {
    const full = newGrid(12800, 1000, END).items;
    const twice = scaleGridBpm(full, 2, 1000, END).items;
    assert.equal(tempoOf(twice), 25600);
    assert.ok(Math.abs(twice.length - full.length * 2) <= 1);
    assert.deepEqual(scaleGridBpm(twice, 0.5, 1000, END).items, full);
    assert.equal(tempoOf(scaleGridBpm(newGrid(12803, 0, END).items, 0.5, 0, END).items), 6402);
    assert.ok(scaleGridBpm(newGrid(40000, 0, END).items, 2, 0, END).error);
    // A list of a hundred thousand beats is the most the server takes.
    assert.ok(newGrid(65535, 0, 3 * 3600 * 1000).error);
});

test('grid: several tempos can be moved and counted, not given one tempo', () => {
    assert.equal(tempoOf(TWO), null);
    assert.equal(tempoOf(GRID), 12000);
    assert.equal(tempoOf([]), null);
    assert.deepEqual(setGridBpm(TWO, 12000, 0, END), { error: SEVERAL_TEMPOS });
    assert.deepEqual(scaleGridBpm(TWO, 2, 0, END), { error: SEVERAL_TEMPOS });
    assert.deepEqual(
        [0, 3999, 4005, 99_999].map((ms) => bpmAt(TWO, ms)),
        [12000, 12000, 10000, 10000]
    );
    assert.equal(bpmAt([], 5), 0);
});

test('grid: beats only Rekordbox may keep are left out of an edit', () => {
    const odd = [
        { time_ms: 5, bpm_x100: 0, beat: 1 },
        ...GRID.slice(1, 4),
        { ...GRID[3], beat: 1 },
        { time_ms: 2005, bpm_x100: 12000, beat: 0 },
    ];
    assert.deepEqual(shiftGrid(odd, 1, END).items, shiftGrid(GRID.slice(1, 4), 1, END).items);
    assert.equal(shiftGrid(shiftGrid(odd, 1, END).items, -1, END).items, odd);
});

test('grid: a second grid behind the first is left out of an edit', () => {
    // One real file holds a whole grid and after it another one that starts at 0 again.
    const both = [...GRID, ...even(54, 167, 7, 3)];
    assert.deepEqual(shiftGrid(both, 10, END).items, shiftGrid(GRID, 10, END).items);
    assert.equal(shiftGrid(shiftGrid(both, 10, END).items, -10, END).items, both);
});

test('grid: one stray beat goes alone, the good ones around it stay', () => {
    const good = shiftGrid(GRID, 10, END).items;
    const stray = (time_ms) => ({ time_ms, bpm_x100: 12000, beat: 1 });
    // Far too late at the start, in the middle and before the last beat; a bit too late.
    for (const [at, ms] of [
        [0, 300_000],
        [1, 300_000],
        [8, 300_000],
        [8, 6000],
        [8, 4100],
        [15, 300_000],
        // Too early.
        [8, 100],
        [8, 3400],
        [1, 2],
    ]) {
        const odd = [...GRID.slice(0, at), stray(ms), ...GRID.slice(at)];
        assert.deepEqual(shiftGrid(odd, 10, END).items, good, `${ms} ms at ${at}`);
        assert.equal(counts(firstBeatAt(odd, 1490, END).items), '2341234123412341');
        assert.equal(shiftGrid(shiftGrid(odd, 10, END).items, -10, END).items, odd);
    }
});

test('grid: several stray beats together go alone, the good ones around them stay', () => {
    const good = shiftGrid(GRID, 10, END).items;
    const stray = (time_ms) => ({ time_ms, bpm_x100: 12000, beat: 1 });
    // Each list: the strays, and how many good beats stand before each of them.
    for (const strays of [
        // Next to each other: in the middle, at the start, before the last beat, three.
        [
            [6, 4600],
            [6, 5300],
        ],
        [
            [0, 200_000],
            [0, 300_000],
        ],
        [
            [15, 200_000],
            [15, 300_000],
        ],
        [
            [6, 200_000],
            [6, 300_000],
            [6, 400_000],
        ],
        // One good beat between them: at the start, in the middle.
        [
            [0, 300_000],
            [1, 400_000],
        ],
        [
            [6, 300_000],
            [7, 400_000],
        ],
        // Too early.
        [
            [8, 3100],
            [8, 3200],
            [8, 3300],
        ],
    ]) {
        const odd = GRID.flatMap((b, i) => [
            ...strays.filter(([at]) => at === i).map(([, ms]) => stray(ms)),
            b,
        ]);
        const name = JSON.stringify(strays);
        assert.equal(odd.length, GRID.length + strays.length);
        assert.deepEqual(shiftGrid(odd, 10, END).items, good, name);
        assert.equal(counts(firstBeatAt(odd, 1490, END).items), '2341234123412341', name);
        assert.equal(shiftGrid(shiftGrid(odd, 10, END).items, -10, END).items, odd);
    }
});

test('grid: a beat with a wrong time or a stray before a hole takes no good beat with it', () => {
    const late = (time_ms) => ({ time_ms, bpm_x100: 12000, beat: 1 });
    // Each list: how many good beats stay before the late ones, how many are missing, the late ones.
    for (const [at, missing, ...ms] of [
        // One beat has a wrong time: far too late, a bit too late.
        [1, 1, 200_000],
        [5, 1, 200_000],
        [5, 1, 3905],
        // Two neighbours have one.
        [5, 2, 200_000, 300_000],
        // A beat is missing, and there is an extra one.
        [5, 1, 200_000, 200_500],
        [5, 2, 200_000],
    ]) {
        const good = [...GRID.slice(0, at), ...GRID.slice(at + missing)];
        const odd = [...GRID.slice(0, at), ...ms.map(late), ...GRID.slice(at + missing)];
        const name = `${ms} ms at ${at}, ${missing} missing`;
        assert.deepEqual(shiftGrid(odd, 10, END).items, shiftGrid(good, 10, END).items, name);
        assert.deepEqual(
            gridToPosition(odd, 7000, END).items,
            gridToPosition(good, 7000, END).items,
            name
        );
        assert.deepEqual(
            firstBeatAt(odd, 7005, END).items,
            firstBeatAt(good, 7005, END).items,
            name
        );
        assert.equal(shiftGrid(shiftGrid(odd, 10, END).items, -10, END).items, odd);
    }
});

test('grid: a stray behind a hole takes none of the good beats around it', () => {
    const beat = (time_ms) => ({ time_ms, bpm_x100: 12000, beat: 1 });
    for (const [stray, ...list] of [
        // About one beat after the last one before the hole; 3, 2 and 1 good beats behind it.
        [11_874, 11_005, 11_505, 13_005, 13_505, 14_005, 11_874, 14_505, 15_005],
        [4724, 3505, 4005, 5005, 5505, 6005, 4724, 6505],
        [11_874, 11_005, 11_505, 13_005, 13_505, 11_874, 14_005, 14_505],
        [11_874, 11_005, 11_505, 13_005, 11_874, 13_505, 14_005],
        // About one beat before the first one behind the hole: the beat after it is good.
        [3485, 505, 1005, 3485, 1505, 4005, 4505],
        // Exactly one beat before it.
        [3505, 505, 1005, 3505, 1505, 4005, 4505],
    ]) {
        const odd = list.map(beat);
        const good = list.filter((ms) => ms !== stray).map((ms) => ms + 10);
        assert.deepEqual(times(shiftGrid(odd, 10, END).items), good, `${list}`);
        assert.equal(shiftGrid(shiftGrid(odd, 10, END).items, -10, END).items, odd);
    }
});

test('grid: a beat that goes back far never takes a whole bar with it', () => {
    // A hole in the grid, then an early beat; a second grid in time with the first.
    const hole = [...GRID, ...even(120, 20_005, 8)];
    const early = [...hole.slice(0, 22), { ...GRID[0], time_ms: 8005 }, ...hole.slice(22)];
    assert.deepEqual(shiftGrid(early, 10, END).items, shiftGrid(hole, 10, END).items);
    // Less than a bar behind the hole: the early beat fits nowhere.
    const short = [...GRID, ...even(120, 20_005, 3)];
    const odd = [...short.slice(0, 18), { ...GRID[0], time_ms: 12_005 }, ...short.slice(18)];
    assert.deepEqual(shiftGrid(odd, 10, END).items, shiftGrid(short, 10, END).items);
    // The last beat is rounded up, the one of the second grid is not.
    const first = [...GRID.slice(0, 15), { ...GRID[15], time_ms: 7506 }];
    const again = [...first, ...even(120, 5, 16, 3)];
    assert.deepEqual(shiftGrid(again, 10, END).items, shiftGrid(first, 10, END).items);
});

test('grid: "this beat is 1" leaves out the beats behind the end of the track', () => {
    // 16 beats up to 7505 ms on a track of 5 s: the server refuses a changed beat there.
    const end = gridEnd(5, 5.2);
    const inside = (beats) => beats.every((b) => b.time_ms <= end);
    const one = firstBeatAt(GRID, 1490, end).items;
    assert.deepEqual(times(one), times(GRID).slice(0, 11));
    assert.equal(counts(one), '23412341234');
    // Over a move and back they stay out, and a move to the left brings them in.
    const there = shiftGrid(one, 10, end).items;
    assert.deepEqual(shiftGrid(there, -10, end).items, one);
    const left = shiftGrid(one, -1000, end).items;
    assert.equal(left.length, 11);
    assert.equal(left.at(-1).time_ms, 5005);
    assert.deepEqual(shiftGrid(left, 1000, end).items, one);
    // Counted while moved, then back.
    const moved = firstBeatAt(shiftGrid(GRID, -10, end).items, 1480, end).items;
    const back = shiftGrid(moved, 10, end).items;
    assert.ok(inside(back));
    assert.deepEqual(times(back), times(one));
    // Nothing to count anew: the grid of Rekordbox stays whole.
    assert.equal(firstBeatAt(GRID, 5, end).items, GRID);
    // No beat on the track: nothing to keep.
    assert.equal(firstBeatAt(GRID.slice(12), 7005, end).items.length, 4);
});

test('grid: the last beat ends with the track', () => {
    assert.equal(gridEnd(200, 200.7), 200_699);
    assert.equal(gridEnd(0, 200.7), 200_699);
    assert.equal(gridEnd(200, 0), 200_000);
    assert.equal(gridEnd(0, 0), 0);
    // The server takes one second more than the length of the library.
    assert.equal(gridEnd(200, 300), 201_000);
    assert.ok(newGrid(12000, 0, 0).items.length === 1);
});

test('grid: the short form for the storage is the same grid', () => {
    assert.ok(sameGrid(unpackGrid(JSON.parse(JSON.stringify(packGrid(TWO)))), TWO));
    assert.ok(!sameGrid(TWO, GRID));
    assert.throws(() => unpackGrid([1, 2]));
    assert.throws(() => unpackGrid([1, 2, null]));
});

test('grid: a held button is one edit, made on letting go', () => {
    const shown = [];
    const edits = [];
    let now = GRID;
    const change = (edit) => {
        now = edit(now).items;
        edits.push(now);
    };
    const hold = createGridHold((preview) => shown.push(preview?.items ?? null));
    const step = (ms, key = 'a') => hold.step({ key, items: now, ms, endMs: END, change });
    for (let i = 0; i < 3; i++) step(-10);
    assert.equal(edits.length, 0);
    assert.deepEqual(
        shown.map((items) => items[0].time_ms),
        [495, 485, 475]
    );
    hold.release();
    assert.equal(edits.length, 1);
    assert.equal(shown.at(-1), null);
    assert.equal(now[0].time_ms, 475);
    hold.release();
    assert.equal(edits.length, 1);
    // There and back is no edit.
    step(10);
    step(-10);
    hold.release();
    assert.equal(edits.length, 1);
    // Another track ends the hold of the one before.
    step(1, 'a');
    step(1, 'b');
    assert.equal(edits.length, 2);
    // Changed by somebody else meanwhile: theirs stays.
    now = TWO;
    hold.release();
    assert.equal(now, TWO);
});

test('keys: Alt with an arrow moves the grid, no other key with Alt', () => {
    const key = (over) =>
        editorKeyAction({ key: '', code: '', altKey: true, repeat: false, ...over });
    assert.deepEqual(key({ key: 'ArrowLeft' }), { type: 'gridShift', dir: -1 });
    assert.deepEqual(key({ key: 'ArrowRight', repeat: true }), { type: 'gridShift', dir: 1 });
    assert.equal(key({ key: 'ArrowRight', ctrlKey: true }), null);
    assert.equal(key({ key: 'ArrowRight', shiftKey: true }), null);
    assert.equal(key({ key: 'q' }), null);
});

test('history: cues and grid share one line, a part can lose its steps alone', () => {
    const history = createHistory();
    assert.deepEqual(history.next('a'), { undo: null, redo: null });
    history.push('a', { part: 'grid', items: GRID });
    history.push('a', { part: 'cues', items: [] });
    assert.equal(history.next('a').undo.part, 'cues');
    history.undo('a', { part: 'cues', items: [1] });
    assert.deepEqual(history.next('a'), {
        undo: { part: 'grid', items: GRID },
        redo: { part: 'cues', items: [1] },
    });
    history.clear('a', 'grid');
    assert.deepEqual(history.can('a'), { undo: false, redo: true });
    history.clear('a');
    assert.deepEqual(history.can('a'), { undo: false, redo: false });
});

test('status: one unsaved part is enough for "Not saved"', () => {
    const edits = { cues: { state: 'ok', source: 'app' }, grid: { state: 'ok', source: 'app' } };
    const saved = { dirty: false, status: 'idle' };
    const of = (entry, gridEntry, more = {}) => {
        const { text, part } = editStatus({ edits: { ...edits, ...more }, entry, gridEntry });
        return [text, part];
    };
    const stuck = { dirty: true, status: 'stuck', message: 'no' };
    const saving = { dirty: true, status: 'saving' };
    assert.equal(of(saved, saved)[0], 'Saved in this app - not in Rekordbox or on USB yet');
    assert.deepEqual(of(saved, stuck), ['Not saved', 'grid']);
    assert.deepEqual(of(saving, stuck), ['Not saved', 'grid']);
    assert.deepEqual(of(stuck, saving), ['Not saved', 'cues']);
    assert.deepEqual(of(saved, saving), ['Saving...', 'grid']);
    const grid = { ...edits.grid, base_changed: true };
    assert.deepEqual(of(saved, saved, { grid }), ['Changed in Rekordbox since your edit', 'grid']);
    assert.deepEqual(of(saving, saved, { grid }), ['Saving...', 'cues']);
});

test('grid: the page shows the queue, never an edit of a grid that was not read', () => {
    const entry = { items: GRID, part: null };
    const shown = withLocalGrid({ cues: 1, grid: { state: 'none', items: [] } }, entry);
    assert.deepEqual(shown, { cues: 1, grid: { state: 'ok', items: GRID } });
    assert.equal(gridNotice(shown.grid), '');
    for (const state of ['loading', 'error']) {
        const edits = { grid: { state, items: [] } };
        assert.equal(withLocalGrid(edits, entry), edits);
        assert.notEqual(gridNotice(edits.grid), 'No beatgrid');
    }
});

test('list: a grid edit has its own mark', () => {
    const rows = [
        { content_id: '1', parts: [{ part: 'grid', rev: 3 }] },
        { content_id: '2', parts: [{ part: 'cues', rev: 1 }] },
    ];
    const marks = new Map([['5', 'unsaved']]);
    const grids = editedTracks(rows, marks, 'grid');
    assert.deepEqual([...grids.keys()], ['1', '5']);
    assert.deepEqual(grids.get('1'), { rev: 3, unsaved: false });
    assert.equal(grids.get('5').unsaved, true);
});

// The queue with the options of editorStore.js and a server that keeps one grid.
function gridQueue({ data = new Map(), down = false, base = GRID } = {}) {
    const server = { items: base, rev: 0, token: 't0', down, puts: [] };
    const part = (over) => ({
        state: 'ok',
        source: server.rev ? 'app' : 'rekordbox',
        items: server.items,
        rev: server.rev,
        base_token: server.token,
        current_token: server.token,
        ...over,
    });
    const queue = createSaveQueue({
        client: {
            library: async () => 'lib',
            put: async (trackId, body) => {
                if (server.down) throw new Error('down');
                server.puts.push(body);
                server.items = JSON.parse(JSON.stringify(body.items));
                server.rev += 1;
                return part();
            },
            discard: async () => {
                server.items = base;
                server.rev = 0;
                return part();
            },
        },
        storage: {
            get length() {
                return data.size;
            },
            key: (i) => [...data.keys()][i] ?? null,
            getItem: (k) => data.get(k) ?? null,
            setItem: (k, v) => data.set(k, v),
            removeItem: (k) => data.delete(k),
        },
        clock: { now: () => 0, setTimeout: () => 1, clearTimeout: () => {} },
        retryMs: [1000],
        same: sameGrid,
        merge: null,
        prefix: 'grid|',
        pack: packGrid,
        unpack: unpackGrid,
    });
    queue.setLibrary('lib');
    return { queue, server, data, part };
}

test('grid queue: saved, kept over a crash in the short form, sent after it', async () => {
    const first = gridQueue({ down: true });
    first.queue.adopt('lib', '7', first.part());
    const moved = shiftGrid(GRID, 10, END).items;
    first.queue.edit('lib', '7', moved, 'Song');
    await first.queue.flush();
    assert.equal(first.queue.get('lib', '7').status, 'failed');
    const [kept] = [...first.data.values()];
    assert.ok(kept.length < JSON.stringify(moved).length);

    const second = gridQueue({ data: first.data });
    await second.queue.flush();
    const entry = second.queue.get('lib', '7');
    assert.equal(entry.dirty, false);
    assert.ok(sameGrid(entry.items, moved));
    assert.deepEqual(second.server.puts[0].items, moved);
    assert.equal(second.data.size, 0);
    // The answer keeps the array: the wave is not drawn again.
    const shown = entry.items;
    second.queue.adopt('lib', '7', second.part({ items: [...shown] }));
    assert.equal(second.queue.get('lib', '7').items, shown);
});

test('grid queue: a kept edit replaces a changed Rekordbox grid as a whole', async () => {
    const { queue, server, part } = gridQueue();
    queue.adopt('lib', '7', part());
    queue.edit('lib', '7', TWO);
    await queue.flush();
    queue.adopt('lib', '7', part({ base_changed: true, current_token: 't9' }));
    queue.offerNewBase('lib', '7');
    queue.resolve('lib', '7', true);
    await queue.flush();
    assert.equal(server.puts.at(-1).base_token, 't9');
    assert.deepEqual(server.puts.at(-1).items, TWO);
    assert.equal(server.puts.at(-1).rev, 1);
});
