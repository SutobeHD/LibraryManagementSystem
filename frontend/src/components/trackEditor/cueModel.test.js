import assert from 'node:assert/strict';
import test from 'node:test';

import {
    MAX_CUES,
    MAX_NAME,
    addCue,
    moveCue,
    removeCue,
    renameCue,
    resizeCue,
    sameCues,
    setActiveLoop,
    setCueSlot,
    takeOverCues,
    withReadonly,
} from './cueModel.js';
import { createHistory } from './history.js';
import {
    NO_LOOP,
    beatLoop,
    engineOut,
    leavesLoop,
    loopBeats,
    loopEdgeAt,
    nearestBeat,
    newCuePosition,
    pointAt,
    resizeLoop,
    setLoopIn,
    setLoopOut,
    stepLength,
} from './loopModel.js';

const cue = (id, slot, in_ms, over) => ({
    id,
    slot,
    in_ms,
    out_ms: null,
    name: '',
    active_loop: false,
    rgb: null,
    readonly: false,
    raw: {},
    ...over,
});
const RAW = { Kind: 1, Color: 255, ColorTableIndex: 22, ActiveLoop: null };
const LIST = [
    cue('11', 0, 1000, { name: 'Intro', raw: RAW, rgb: [1, 2, 3] }),
    cue('12', -1, 5000),
    cue('13', 9, 7000, { readonly: true, name: 'I' }),
    cue('14', 1, 8000, { out_ms: 10_000, active_loop: true }),
];
const TRACK_S = 60;
const byId = (items, id) => items.find((c) => c.id === id);

test('cues: a new one gets an app id, whole ms and its place by time', () => {
    const { items } = addCue(LIST, { slot: 2, in_ms: 6000.4 }, TRACK_S);
    const added = items.find((c) => c.slot === 2);
    assert.match(added.id, /^app-[0-9a-f-]{36}$/);
    assert.equal(added.in_ms, 6000);
    assert.equal(added.out_ms, null);
    assert.deepEqual(
        items.map((c) => c.in_ms),
        [1000, 5000, 6000, 7000, 8000]
    );
    assert.equal(LIST.length, 4);
    // Everything else is the very same object, raw and names included.
    LIST.forEach((c) => assert.equal(byId(items, c.id), c));
    const loop = addCue(LIST, { slot: -1, in_ms: 5000, out_ms: 7000 }, TRACK_S).items;
    assert.equal(loop.filter((c) => c.slot === -1).length, 2);
});

test('cues: what the server would refuse is refused here', () => {
    const add = (over, items = LIST) =>
        addCue(items, { slot: -1, in_ms: 100, ...over }, TRACK_S).error;
    assert.equal(add({}), undefined);
    assert.match(add({ slot: 0 }), /Hot cue A is already set/);
    assert.match(add({ slot: 8 }), /no such pad/);
    assert.match(add({ in_ms: -1 }), /before the track/);
    assert.match(add({ in_ms: NaN }), /not on the track/);
    assert.match(add({ out_ms: 100 }), /after its start/);
    // 1000 ms past the end is the last position.
    assert.equal(add({ in_ms: 61_000 }), undefined);
    assert.match(add({ in_ms: 61_001 }), /behind the end/);
    assert.match(add({ out_ms: 61_001 }), /behind the end/);
    assert.match(add({ in_ms: 5000 }), /already a memory cue/);
    assert.match(add({ id: '11' }), /already there/);
    const full = Array.from({ length: MAX_CUES }, (_, i) => cue(`m${i}`, -1, i));
    assert.match(add({ in_ms: 9999 }, full), /500 cues/);
    const long = addCue([], { slot: 0, in_ms: 0, name: 'x'.repeat(300) }, TRACK_S).items[0];
    assert.equal(long.name.length, MAX_NAME);
    // Length unknown: no end to be behind of.
    assert.ok(addCue([], { slot: 0, in_ms: 9_000_000 }, 0).items);
});

test('cues: moving keeps id, name, raw, colour and the length of a loop', () => {
    const { items } = moveCue(LIST, '11', 6500.6, TRACK_S);
    assert.deepEqual(byId(items, '11'), { ...LIST[0], in_ms: 6501 });
    assert.deepEqual(
        items.map((c) => c.id),
        ['12', '11', '13', '14']
    );
    const loop = byId(moveCue(LIST, '14', 20_000, TRACK_S).items, '14');
    assert.deepEqual([loop.in_ms, loop.out_ms, loop.active_loop], [20_000, 22_000, true]);
    // Both edges of the track.
    assert.equal(byId(moveCue(LIST, '14', -50, TRACK_S).items, '14').in_ms, 0);
    assert.equal(byId(moveCue(LIST, '14', 99_000, TRACK_S).items, '14').out_ms, 61_000);
    // Nothing moved: the same list, so nothing to save.
    assert.equal(moveCue(LIST, '11', 1000, TRACK_S).items, LIST);
    assert.match(moveCue(LIST, 'x', 0, TRACK_S).error, /gone/);
});

test('cues: read-only ones stay, whatever is done around them', () => {
    assert.match(moveCue(LIST, '13', 0, TRACK_S).error, /only be changed in Rekordbox/);
    assert.match(removeCue(LIST, '13').error, /only be changed in Rekordbox/);
    assert.deepEqual(
        removeCue(LIST, '12').items.map((c) => c.id),
        ['11', '13', '14']
    );
    const theirs = [cue('77', 10, 200, { readonly: true })];
    assert.deepEqual(
        withReadonly(LIST, theirs).map((c) => c.id),
        ['77', '11', '12', '14']
    );
    const plain = [LIST[0]];
    assert.equal(withReadonly(plain, []), plain);
});

test('cues: the same ones are recognised in any order and without raw', () => {
    assert.equal(sameCues(LIST, [...LIST].reverse()), true);
    assert.equal(sameCues(LIST, [{ ...LIST[0], raw: {} }, ...LIST.slice(1)]), true);
    assert.equal(sameCues(LIST, [{ ...LIST[0], name: 'x' }, ...LIST.slice(1)]), false);
    assert.equal(sameCues(LIST, LIST.slice(1)), false);
    assert.equal(sameCues(LIST, null), false);
});

test('history: undo and redo per track, 100 steps', () => {
    const history = createHistory();
    assert.equal(history.undo('a', []), null);
    for (let i = 0; i < 130; i++) history.push('a', [i]);
    history.push('b', ['other']);
    let now = [130];
    for (let i = 129; i >= 30; i--) {
        now = history.undo('a', now);
        assert.deepEqual(now, [i]);
    }
    assert.equal(history.undo('a', now), null);
    assert.deepEqual(history.can('a'), { undo: false, redo: true });
    assert.deepEqual(history.redo('a', now), [31]);
    // A new edit ends the redo line; the other track never noticed.
    history.push('a', [31]);
    assert.deepEqual(history.can('a'), { undo: true, redo: false });
    assert.deepEqual(history.undo('b', ['b2']), ['other']);
    history.clear('b');
    assert.deepEqual(history.can('b'), { undo: false, redo: false });
});

// 120 BPM from 0.1 s, then slower from beat 8 on.
const BEATS = [
    ...Array.from({ length: 8 }, (_, i) => ({ time: 0.1 + i * 0.5 })),
    ...Array.from({ length: 40 }, (_, i) => ({ time: 4.1 + i * 0.6 })),
];

test('beats: the nearest one, on both ends and without a grid', () => {
    assert.equal(nearestBeat(BEATS, 0), 0.1);
    assert.equal(nearestBeat(BEATS, 0.34), 0.1);
    assert.equal(nearestBeat(BEATS, 0.36), 0.6);
    assert.equal(nearestBeat(BEATS, 999), BEATS.at(-1).time);
    assert.equal(nearestBeat([], 1.234), 1.234);
});

test('loops: in, out and what is refused', () => {
    const none = { in: null, out: null, on: false };
    assert.match(setLoopOut(none, 4).error, /start first/);
    const started = setLoopIn(none, 2.00049).loop;
    assert.deepEqual(started, { in: 2, out: null, on: false });
    assert.match(setLoopOut(started, 2).error, /after its start/);
    const loop = setLoopOut(started, 4).loop;
    assert.deepEqual(loop, { in: 2, out: 4, on: true });
    assert.deepEqual(setLoopIn(loop, 3).loop, { in: 3, out: 4, on: true });
    assert.deepEqual(setLoopIn(loop, 5).loop, { in: 5, out: null, on: false });
    // Jumps: into the loop it goes on, out of it and exactly on Out it ends.
    assert.equal(leavesLoop(loop, 2), false);
    assert.equal(leavesLoop(loop, 3.9), false);
    assert.equal(leavesLoop(loop, 4), true);
    assert.equal(leavesLoop(loop, 1), true);
    assert.equal(leavesLoop({ ...loop, on: false }, 1), false);
    // The engine has to see the playhead pass Out.
    assert.equal(engineOut({ ...loop, out: 60 }, 60), 59.95);
    assert.equal(engineOut(loop, 60), 4);
});

test('loops: a beat loop follows the grid, also over a tempo change', () => {
    assert.deepEqual(beatLoop(BEATS, 0.1, 4, 60).loop, { in: 0.1, out: 2.1, on: true });
    assert.deepEqual(beatLoop(BEATS, 3.1, 4, 60).loop, { in: 3.1, out: 5.3, on: true });
    assert.deepEqual(beatLoop(BEATS, 0.1, 0.5, 60).loop.out, 0.35);
    assert.match(beatLoop(BEATS, 26, 16, 28).error, /behind the track/);
    assert.match(beatLoop([], 1, 4, 60).error, /need a beatgrid/);
    const loop = beatLoop(BEATS, 0.1, 4, 60).loop;
    assert.equal(loopBeats(BEATS, loop), 4);
    assert.equal(loopBeats([], loop), null);
    assert.deepEqual(resizeLoop(BEATS, loop, -1, 60), {
        loop: { in: 0.1, out: 1.1, on: true },
        length: 2,
    });
    assert.equal(resizeLoop(BEATS, { ...loop, on: false }, 1, 60).loop.on, false);
    assert.deepEqual([stepLength(16, 1), stepLength(32, 1), stepLength(0.5, -1)], [32, 32, 0.5]);
    assert.equal(stepLength(3, 1), 8);
});

test('new points: on a beat with quantize, also between two frames while playing', () => {
    const beats = [0, 0.5, 1, 1.5].map((time) => ({ time }));
    assert.equal(pointAt(beats, 0.71, true), 0.5);
    assert.equal(pointAt(beats, 0.76, true), 1);
    assert.equal(pointAt(beats, 0.71, false), 0.71);
    assert.equal(pointAt([], 0.71, true), 0.71);
});

test('loops: a jump outside leaves it, a cue set with it on stores it', () => {
    const loop = { in: 1, out: 3, on: true };
    assert.deepEqual(
        [0.9, 1, 2.999, 3, 9].map((t) => leavesLoop(loop, t)),
        [true, false, false, true, true]
    );
    assert.equal(leavesLoop({ ...loop, on: false }, 9), false);
    assert.equal(leavesLoop(NO_LOOP, 9), false);
    assert.deepEqual(newCuePosition(loop, 2), { in_ms: 1000, out_ms: 3000 });
    assert.deepEqual(newCuePosition({ ...loop, on: false }, 2.0004), {
        in_ms: 2000,
        out_ms: null,
    });
    assert.deepEqual(newCuePosition({ in: 1, out: null, on: false }, 2), {
        in_ms: 2000,
        out_ms: null,
    });
});

test('names: cut, cleaned and saved only when they are new', () => {
    const named = (name, id = '11', items = LIST) => {
        const res = renameCue(items, id, name, TRACK_S);
        return res.error || byId(res.items, id).name;
    };
    assert.equal(named('Übergang ß'), 'Übergang ß');
    assert.equal(named('x'.repeat(300)), 'x'.repeat(MAX_NAME));
    assert.equal(named('a\u0000b\tc\u0085'), 'abc');
    // The cut goes through the middle of an emoji: its first half must not stay.
    assert.equal(named(`${'x'.repeat(MAX_NAME - 1)}\u{1F3A7}`), 'x'.repeat(MAX_NAME - 1));
    assert.equal(named('\u{1F3A7} drop'), '\u{1F3A7} drop');
    assert.equal(named(''), '');
    assert.equal(renameCue(LIST, '11', 'Intro', TRACK_S).items, LIST);
    assert.equal(renameCue(LIST, '11', 'In\ntro', TRACK_S).items, LIST);
    const { items } = renameCue(LIST, '11', 'New', TRACK_S);
    assert.deepEqual(byId(items, '11'), { ...LIST[0], name: 'New' });
    assert.equal(byId(items, '14'), LIST[3]);
    assert.match(named('x', '13'), /only be changed in Rekordbox/);
    assert.match(named('x', '99'), /gone/);
});

test('names: an unclean one of Rekordbox does not block another edit', () => {
    const odd = [cue('1', 0, 1000, { name: 'a\u0007b' })];
    assert.equal(moveCue(odd, '1', 2000, TRACK_S).items[0].name, 'ab');
});

test('slots: to a free pad, among the memory cues and back', () => {
    const toC = setCueSlot(LIST, '11', 2, TRACK_S).items;
    assert.deepEqual(byId(toC, '11'), { ...LIST[0], slot: 2 });
    const memory = setCueSlot(LIST, '11', -1, TRACK_S).items;
    assert.deepEqual(byId(memory, '11'), { ...LIST[0], slot: -1 });
    assert.deepEqual(setCueSlot(memory, '11', 0, TRACK_S).items, LIST);
    assert.equal(setCueSlot(LIST, '11', 0, TRACK_S).items, LIST);
});

test('slots: a full pad swaps, also with a memory cue, and Undo brings both back', () => {
    const slots = (items) => items.map((c) => [c.id, c.slot]);
    const swapped = setCueSlot(LIST, '11', 1, TRACK_S).items;
    assert.deepEqual(slots(swapped), [
        ['11', 1],
        ['12', -1],
        ['13', 9],
        ['14', 0],
    ]);
    assert.deepEqual(byId(swapped, '14'), { ...LIST[3], slot: 0 });
    const fromMemory = setCueSlot(LIST, '12', 0, TRACK_S).items;
    assert.equal(byId(fromMemory, '12').slot, 0);
    assert.deepEqual(byId(fromMemory, '11'), { ...LIST[0], slot: -1 });
    assert.deepEqual(setCueSlot(swapped, '14', 1, TRACK_S).items, LIST);
    const history = createHistory();
    history.push('t', LIST);
    assert.equal(history.undo('t', swapped), LIST);
});

test('slots: what is refused', () => {
    const put = (items, id, slot) => setCueSlot(items, id, slot, TRACK_S).error;
    assert.match(put(LIST, '11', 8), /no such pad/);
    assert.match(put(LIST, '11', -2), /no such pad/);
    assert.match(put(LIST, '13', 2), /only be changed in Rekordbox/);
    const locked = [cue('1', 0, 1000), cue('2', 1, 2000, { readonly: true })];
    assert.match(put(locked, '1', 1), /only be changed in Rekordbox/);
    const twins = [cue('1', 0, 1000), cue('2', -1, 1000), cue('3', -1, 2000)];
    assert.match(put(twins, '1', -1), /already a memory cue/);
    // By swap: the hot cue would land on top of the other memory cue.
    assert.match(put(twins, '3', 0), /already a memory cue/);
    assert.equal(put(twins, '2', 0), undefined);
});

test('active loop: one per track, none next to a read-only one', () => {
    const list = [
        ...LIST,
        cue('15', -1, 20_000, { out_ms: 21_000 }),
        cue('16', -1, 30_000, { out_ms: 31_000, active_loop: true }),
    ];
    const active = (items) => items.filter((c) => c.active_loop).map((c) => c.id);
    const { items } = setActiveLoop(list, '15', true, TRACK_S);
    assert.deepEqual(active(items), ['15']);
    assert.deepEqual(active(setActiveLoop(items, '15', false, TRACK_S).items), []);
    assert.equal(setActiveLoop(items, '15', true, TRACK_S).items, items);
    assert.match(setActiveLoop(list, '11', true, TRACK_S).error, /Only a loop/);
    const locked = [...list.slice(0, 5), { ...list[5], slot: 9, readonly: true }];
    assert.match(setActiveLoop(locked, '15', true, TRACK_S).error, /only be changed/);
    assert.match(setActiveLoop(locked, '16', false, TRACK_S).error, /only be changed/);
    const both = locked.map((c) => (c.id === '15' ? { ...c, active_loop: true } : c));
    assert.deepEqual(active(setActiveLoop(both, '15', false, TRACK_S).items), ['14', '16']);
});

test('loop edges: one moves, the other stays, they never cross', () => {
    const edges = (edge, ms, id = '14') => {
        const { items, error } = resizeCue(LIST, id, edge, ms, TRACK_S);
        const c = items && byId(items, id);
        return error || [c.in_ms, c.out_ms];
    };
    assert.deepEqual(edges('in', 8500.4), [8500, 10_000]);
    assert.deepEqual(edges('out', 12_000), [8000, 12_000]);
    assert.deepEqual(edges('in', 11_000), [9999, 10_000]);
    assert.deepEqual(edges('out', 1), [8000, 8001]);
    assert.deepEqual(edges('in', -5), [0, 10_000]);
    assert.deepEqual(edges('out', 99_000), [8000, 61_000]);
    assert.equal(resizeCue(LIST, '14', 'out', 10_000.2, TRACK_S).items, LIST);
    assert.match(edges('in', NaN), /not on the track/);
    assert.match(edges('in', 1, '11'), /not a loop/);
    assert.match(edges('in', 1, '13'), /only be changed/);
});

test('loop edges: the pointer gets the next beat on its side of the other edge', () => {
    const out = { edge: 'out', start: 2.1, other: 1.1 };
    const into = { edge: 'in', start: 1.1, other: 2.1 };
    const at = (loop, time, over) =>
        loopEdgeAt(BEATS, loop, time, { free: false, duration: 60, ...over });
    assert.equal(at(out, 1.7), 1.6);
    assert.equal(at(out, 0.2), 1.6, 'never on or before the In');
    assert.equal(at(into, 1.7), 1.6);
    assert.equal(at(into, 9), 1.6);
    assert.equal(at(out, 1.7, { free: true }), 1.7);
    assert.equal(at(out, 0.2, { free: true }), 1.101);
    assert.equal(at(into, 9, { free: true }), 2.099);
    assert.equal(at(into, -1, { free: true }), 0);
    assert.equal(at(out, 99, { free: true }), 60);
    assert.equal(loopEdgeAt([], out, 1.7, { free: false, duration: 60 }), 1.7);
    // No beat left in front of the first one: the edge stays.
    assert.equal(at({ edge: 'in', start: 0.05, other: 0.1 }, 0.02), 0.05);
});

test('loops: halve and double never go the other way on a very long or short loop', () => {
    const long = { in: 0.1, out: 40.1, on: false };
    const same = resizeLoop(BEATS, long, 1, 600);
    assert.equal(same.loop, long);
    assert.ok(same.length > 32);
    assert.ok(resizeLoop(BEATS, long, -1, 600).loop.out < 40.1);
    const short = { in: 0.1, out: 0.2, on: false };
    assert.equal(resizeLoop(BEATS, short, -1, 600).loop, short);
    const beat = { in: 0.1, out: 0.6, on: false };
    assert.equal(resizeLoop(BEATS, beat, 1, 600).loop.out, 1.1);
});

test('take over: new ids, no raw, the read-only cues of this entry stay', () => {
    const theirs = [
        cue('a', 0, 2000, { name: 'x'.repeat(300), raw: RAW, rgb: [9, 9, 9] }),
        cue('b', 0, 3000),
        cue('c', -1, 90_000),
        cue('d', 9, 4000, { readonly: true }),
        cue('e', -1, 5000, { out_ms: 6000, active_loop: true }),
    ];
    const { items, taken, left } = takeOverCues(theirs, LIST, TRACK_S);
    assert.deepEqual([taken, left], [2, 2]);
    assert.deepEqual(
        items.map((c) => [c.slot, c.in_ms, c.out_ms, c.active_loop, c.readonly]),
        [
            [0, 2000, null, false, false],
            [-1, 5000, 6000, true, false],
            [9, 7000, null, false, true],
        ]
    );
    assert.equal(items[2], LIST[2]);
    assert.match(items[0].id, /^app-/);
    assert.notEqual(items[0].id, items[1].id);
    assert.deepEqual([items[0].raw, items[0].rgb], [{}, [9, 9, 9]]);
    assert.equal(items[0].name.length, MAX_NAME);
    const none = takeOverCues([theirs[2]], LIST, TRACK_S);
    assert.deepEqual([none.items === LIST, none.taken, none.left], [true, 0, 1]);
    // The user had removed all cues there.
    for (const list of [[], [theirs[3]]]) {
        const gone = takeOverCues(list, LIST, TRACK_S);
        assert.deepEqual([gone.items, gone.taken, gone.left], [[LIST[2]], 0, 0]);
        assert.equal(takeOverCues(list, gone.items, TRACK_S).items, gone.items);
    }
    const loops = [theirs[4], { ...theirs[4], in_ms: 5500 }];
    const actives = (own) => takeOverCues(loops, own, TRACK_S).items.map((c) => c.active_loop);
    assert.deepEqual(actives([]), [true, false]);
    const lock = cue('r', 9, 7000, { out_ms: 8000, active_loop: true, readonly: true });
    assert.deepEqual(actives([lock]), [false, false, true]);
    const full = Array.from({ length: MAX_CUES + 5 }, (_, i) => cue(`m${i}`, -1, i * 10));
    const capped = takeOverCues(full, LIST, TRACK_S);
    assert.deepEqual([capped.items.length, capped.left], [MAX_CUES, 6]);
});

test('take over: a cue this track has too keeps its own id and Rekordbox colour', () => {
    const old = { Kind: 1, Color: 1, ColorTableIndex: 5, ActiveLoop: null };
    const theirs = [
        cue('old-1', 0, 1000, { name: 'Renamed', raw: old }),
        cue('old-2', -1, 5000, { raw: old }),
        cue('old-3', 1, 8000, { out_ms: 9000, raw: old }),
    ];
    const { items, taken } = takeOverCues(theirs, LIST, TRACK_S);
    assert.equal(taken, 3);
    assert.deepEqual(byId(items, '11'), { ...LIST[0], name: 'Renamed' });
    assert.deepEqual(byId(items, '12'), LIST[1]);
    const loop = items.find((c) => c.slot === 1);
    assert.match(loop.id, /^app-/, 'another end: not the same loop');
    assert.deepEqual(loop.raw, {});
    assert.ok(!JSON.stringify(items).includes('old-'), 'no row id of the earlier entry');
    // Rekordbox can hold two memory cues at one place: no id twice.
    const twins = takeOverCues([theirs[1], theirs[1]], LIST, TRACK_S).items;
    assert.deepEqual([twins.length, new Set(twins.map((c) => c.id)).size], [3, 3]);
    // Nothing would change: no edit is made.
    const equal = LIST.map((c) => ({ ...c, id: `old-${c.id}`, raw: old }));
    assert.equal(takeOverCues(equal, LIST, TRACK_S).items, LIST);
});
