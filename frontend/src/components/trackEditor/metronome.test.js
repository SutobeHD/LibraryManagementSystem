import assert from 'node:assert/strict';
import { test } from 'node:test';
import computeBeats from '../waveform/computeBeats.js';
import { newGrid } from './gridModel.js';
import { gridEntries } from './editorModel.js';
import { createMetronome } from './metronome.js';

// The WebAudioPlayer of wavesurfer, as far as the metronome knows it, with a clock that the
// test turns. `clicks` are the ones that were not taken back.
function setup(beats, { start = 100, end = Infinity } = {}) {
    const clicks = [];
    const handlers = {};
    const context = {
        currentTime: start,
        createOscillator: () => ({
            frequency: { value: 0 },
            connect(out) {
                this.out = out;
            },
            start(at) {
                assert.ok(at >= context.currentTime);
                clicks.push({ at, hz: this.frequency.value, out: this.out });
            },
            stop() {},
        }),
        createGain: () => {
            const gain = { setValueAtTime() {}, exponentialRampToValueAtTime() {} };
            return {
                gain,
                connect(to) {
                    this.to = to;
                },
                disconnect() {
                    this.to = null;
                },
            };
        },
    };
    const player = {
        audioContext: context,
        gainNode: {},
        paused: true,
        position: 0,
        startedAt: 0,
        get currentTime() {
            return this.paused
                ? this.position
                : this.position + context.currentTime - this.startedAt;
        },
        on(name, fn) {
            handlers[name] = fn;
            return () => delete handlers[name];
        },
        play() {
            this.startedAt = context.currentTime;
            this.paused = false;
            handlers.play?.();
        },
        pause() {
            this.position = this.currentTime;
            this.paused = true;
            handlers.pause?.();
        },
        seek(time) {
            this.position = time;
            this.startedAt = context.currentTime;
            handlers.seeking?.();
        },
    };
    let tick = null;
    const state = { beats, end };
    const metronome = createMetronome({
        player,
        getBeats: () => state.beats,
        getEnd: () => state.end,
        timers: {
            setInterval: (fn) => {
                tick = fn;
                return 1;
            },
            clearInterval: () => {
                tick = null;
            },
        },
    });
    const run = (seconds, step = 0.025) => {
        const until = context.currentTime + seconds;
        while (context.currentTime < until - 1e-9) {
            context.currentTime = Math.min(until, context.currentTime + step);
            tick?.();
        }
    };
    const sounding = () => clicks.filter((c) => c.out.to === player.gainNode);
    return { player, context, state, metronome, run, clicks, sounding, ticks: () => !!tick };
}

const even = (bpm, count, first = 0) =>
    Array.from({ length: count }, (_, i) => ({
        time: first + (i * 60) / bpm,
        isDownbeat: i % 4 === 0,
    }));
const near = (actual, expected) => {
    assert.equal(actual.length, expected.length, `${actual} / ${expected}`);
    actual.forEach((a, i) => assert.ok(Math.abs(a - expected[i]) < 1e-6, `${i}: ${a}`));
};

test('a click on every beat, the first of a bar higher, on the clock of the track', () => {
    const { player, run, sounding, metronome, ticks } = setup(even(120, 100));
    assert.equal(ticks(), false);
    player.play();
    run(5);
    // 0 to 5 s and the one that is planned ahead.
    near(
        sounding().map((c) => c.at),
        Array.from({ length: 11 }, (_, i) => 100 + i / 2)
    );
    const high = sounding().map((c) => c.hz > sounding()[1].hz);
    assert.deepEqual(high.slice(0, 5), [true, false, false, false, true]);
    metronome.stop();
    assert.equal(ticks(), false);
});

test('a tempo change: the distance follows the grid', () => {
    const slow = even(100, 8);
    const fast = even(150, 20, 4.8);
    const { player, run, sounding } = setup([...slow, ...fast]);
    player.play();
    run(7.5);
    const at = sounding().map((c) => c.at);
    const steps = at.slice(1).map((t, i) => t - at[i]);
    near(steps.slice(0, 8), Array(8).fill(0.6));
    near(steps.slice(8), Array(steps.length - 8).fill(0.4));
    assert.ok(steps.length >= 14);
});

test('the grid of the editor: 10 minutes at 128.03 without drift', () => {
    const { items } = newGrid(12803, 250, 600_000);
    const beats = computeBeats(gridEntries({ state: 'ok', items }), 128.03, 600);
    const { player, run, sounding } = setup(beats);
    player.play();
    run(600, 0.05);
    const at = sounding().map((c) => c.at);
    assert.equal(at.length, items.length);
    at.forEach((t, i) => assert.ok(Math.abs(t - 100.25 - (i * 60) / 128.03) < 0.001));
});

test('pause takes back what is planned, play goes on where the track is', () => {
    const { player, context, run, sounding } = setup(even(120, 100));
    player.play();
    run(0.45);
    assert.equal(sounding().length, 2);
    player.pause();
    assert.equal(sounding().length, 1);
    run(3);
    assert.equal(sounding().length, 1);
    player.play();
    run(0.2);
    near([sounding().at(-1).at], [context.currentTime - 0.15]);
});

test('a jump drops the old clicks, a beat at its target is heard', () => {
    const { player, context, run, sounding } = setup(even(120, 100));
    player.play();
    run(0.45);
    player.seek(10);
    near(
        sounding().map((c) => c.at),
        [100, context.currentTime]
    );
    run(0.5);
    near([sounding().at(-1).at], [100.95]);
});

test('a loop: no click at its end, one at its start, every round', () => {
    const { player, run, sounding } = setup(even(120, 100), { end: 3 });
    player.seek(2);
    player.play();
    for (let round = 0; round < 3; round += 1) {
        // The engine jumps a little after the end.
        run(1.01);
        player.seek(2);
    }
    near(
        sounding().map((c) => c.at),
        [100, 100.5, 101.01, 101.51, 102.02, 102.52, 103.03]
    );
});

test('a grid that is moved while it clicks: every beat once, at its new place', () => {
    const { player, run, state, metronome, sounding } = setup(even(120, 100));
    const shift = (s) => {
        state.beats = state.beats.map((b) => ({ ...b, time: b.time + s }));
        metronome.update();
    };
    player.play();
    run(0.505);
    shift(0.01);
    run(0.4);
    shift(0.01);
    run(0.3);
    near(
        sounding().map((c) => c.at),
        [100, 100.5, 101.02]
    );
    state.beats = even(240, 200, 0.02);
    metronome.update();
    run(0.2);
    near([sounding().at(-1).at], [101.27]);
});

test('beats at uneven distances: none is taken for an echo of the one before', () => {
    // From a real grid: 180 ms after a beat comes one that is 380 ms before the next.
    const beats = [0.1, 0.65, 0.83, 1.21, 1.6].map((time, i) => ({ time, isDownbeat: !i }));
    const { player, run, sounding } = setup(beats);
    player.play();
    run(1.7);
    near(
        sounding().map((c) => c.at),
        [100.1, 100.65, 100.83, 101.21, 101.6]
    );
});

test('a grid that moves on by more than the clicks are planned ahead: no second click', () => {
    const { player, run, state, metronome, sounding } = setup(even(120, 100));
    player.play();
    run(0.505);
    state.beats = even(120, 100, 0.2);
    metronome.update();
    run(0.8);
    near(
        sounding().map((c) => c.at),
        [100, 100.5, 101.2]
    );
});

test('no grid, switched on while it plays, a page that stood still', () => {
    const { player, context, run, state, metronome, sounding } = setup([]);
    player.play();
    run(1.2);
    assert.equal(sounding().length, 0);
    state.beats = even(120, 100);
    metronome.update();
    run(0.35);
    near(
        sounding().map((c) => c.at),
        [101.5]
    );
    context.currentTime += 1.2;
    run(0.3);
    near(
        sounding().map((c) => c.at),
        [101.5, 103]
    );
});
