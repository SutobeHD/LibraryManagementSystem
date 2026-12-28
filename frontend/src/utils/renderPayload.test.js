import test from 'node:test';
import assert from 'node:assert/strict';
import { numberedName, saveUnderFreeName, timelineCuts, volumeSteps } from './renderPayload.js';

test('a region keeps its place, length, gain and speed', () => {
    const regions = [
        { timelineStart: 0, duration: 2, sourceStart: 10, sourceEnd: 12, sourceDuration: 2 },
        { timelineStart: 3, timelineEnd: 5, sourceStart: 20, sourceEnd: 24, gain: 0.5 },
    ];
    assert.deepEqual(timelineCuts(regions), [
        { start: 10, end: 12, timeline_start: 0, duration: 2, gain: 1 },
        { start: 20, end: 24, timeline_start: 3, duration: 2, gain: 0.5 },
    ]);
});

test('regions without a length are left out, like in the WAV render', () => {
    const regions = [
        { timelineStart: 0, duration: 0, sourceStart: 0, sourceEnd: 1 },
        { timelineStart: 0, duration: 1, sourceStart: 2, sourceEnd: 2 },
        { timelineStart: 0, duration: NaN, sourceStart: 0, sourceEnd: 1 },
    ];
    assert.deepEqual(timelineCuts(regions), []);
    assert.deepEqual(timelineCuts(undefined), []);
});

test('volume steps are clamped to 0..2, broken ones dropped', () => {
    const volume = [
        { startSec: -1, vol: 3 },
        { startSec: 2, vol: -1 },
        { startSec: 4 },
        { startSec: 5, vol: NaN },
        { startSec: Infinity, vol: 1 },
    ];
    assert.deepEqual(volumeSteps(volume), [
        { start_sec: 0, vol: 2 },
        { start_sec: 2, vol: 0 },
        { start_sec: 4, vol: 1 },
    ]);
    assert.deepEqual(volumeSteps(null), []);
});

test('the number goes before the extension', () => {
    assert.equal(numberedName('Edit.wav', 2), 'Edit (2).wav');
    assert.equal(numberedName('v1.2 Edit.mp3', 3), 'v1.2 Edit (3).mp3');
    assert.equal(numberedName('Edit', 2), 'Edit (2)');
});

const folder = (...names) => {
    const files = new Set(names);
    return async (name) => {
        if (files.has(name)) {
            throw new Error(`File write failed: ${name}: Die Datei ist vorhanden. (os error 80)`);
        }
        files.add(name);
    };
};

test('a file of the same name is not replaced', async () => {
    assert.equal(await saveUnderFreeName(folder(), 'Edit.wav'), 'Edit.wav');
    assert.equal(
        await saveUnderFreeName(folder('Edit.wav', 'Edit (2).wav'), 'Edit.wav'),
        'Edit (3).wav'
    );
});

test("the backend's name is tried first", async () => {
    const real = 'Edit (2).mp3';
    assert.equal(await saveUnderFreeName(folder(), 'Edit.mp3', real), real);
    assert.equal(await saveUnderFreeName(folder(real), 'Edit.mp3', real), 'Edit (3).mp3');
});

test('any other write error is passed on', async () => {
    const denied = async () => {
        throw new Error('File write failed: Access denied (os error 5)');
    };
    await assert.rejects(saveUnderFreeName(denied, 'Edit.wav'), /os error 5/);
});
