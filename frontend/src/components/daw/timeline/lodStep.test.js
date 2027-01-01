import assert from 'node:assert/strict';
import { test } from 'node:test';

import { swapBitmap } from './bitmapSwap.js';
import { lodStep, MAX_LOD, MIN_LOD } from './lodStep.js';

/** Feed frame times into lodStep, return the end state and the rebuild count. */
function run(frames, level = MIN_LOD) {
    let goodFrames = 0;
    let rebuilds = 0;
    for (const ms of frames) {
        const step = lodStep(level, goodFrames, ms);
        level = step.level;
        goodFrames = step.goodFrames;
        if (step.rebuild) rebuilds += 1;
    }
    return { level, goodFrames, rebuilds };
}
const frames = (count, ms) => Array(count).fill(ms);

test('one minute of slow frames rebuilds once per level, not once per frame', () => {
    const end = run(frames(1800, 33.3));
    assert.equal(end.level, MAX_LOD);
    assert.equal(end.rebuilds, 3);
});

test('60 Hz gets the finest level back after late frames', () => {
    const end = run([...frames(5, 33.3), ...frames(3600, 16.67)]);
    assert.equal(end.level, MIN_LOD);
    assert.equal(end.rebuilds, 6); // 3 up, 3 down
});

test('144 Hz gets it back too', () => {
    assert.equal(run([...frames(5, 33.3), ...frames(600, 6.94)]).level, MIN_LOD);
});

test('a gap of 400 ms is a pause and changes nothing', () => {
    assert.deepEqual(lodStep(2, 30, 400), { level: 2, goodFrames: 30, rebuild: false });
});

test('a late frame starts the count of good frames again', () => {
    assert.deepEqual(lodStep(MAX_LOD, 59, 30), { level: MAX_LOD, goodFrames: 0, rebuild: false });
});

test('good frames at the finest level ask for no rebuild', () => {
    assert.equal(run(frames(600, 16.67)).rebuilds, 0);
});

test('swapBitmap closes the old bitmap once and never the current one', () => {
    const bitmap = () => ({
        closed: 0,
        close() {
            this.closed += 1;
        },
    });
    const [a, b] = [bitmap(), bitmap()];
    const ref = { current: null };
    swapBitmap(ref, a);
    swapBitmap(ref, a);
    assert.equal(a.closed, 0);
    swapBitmap(ref, b);
    assert.deepEqual([a.closed, b.closed], [1, 0]);
    assert.equal(ref.current, b);
    swapBitmap(ref, null);
    swapBitmap(ref, null);
    assert.deepEqual([a.closed, b.closed], [1, 1]);
});
