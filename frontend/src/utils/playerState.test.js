/**
 * playerState: which play / pause events of the <audio> element set the button, and what
 * the mini-player takes up again after the editor or the ranking was open.
 * node --test frontend/src/utils/playerState.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { pauseCounts, playCounts, recallPlayer, rememberPlayer } from './playerState.js';
import { refreshTrack } from './trackRefresh.js';

const audio = (over = {}) => ({ paused: true, ended: false, error: null, ...over });

test('a pause from outside the button counts', () => {
    assert.equal(pauseCounts(audio(), false), true);
});

test('a pause by a track change does not count', () => {
    assert.equal(pauseCounts(audio(), true), false, 'new source, not started yet');
    assert.equal(pauseCounts(audio({ paused: false }), false), false, 'new track already plays');
});

test('the pause at the end and after an error is left to onEnded / onError', () => {
    assert.equal(pauseCounts(audio({ ended: true }), false), false);
    assert.equal(pauseCounts(audio({ error: { code: 4 } }), false), false);
});

test('a play counts only while the element really plays', () => {
    assert.equal(playCounts(audio({ paused: false })), true);
    assert.equal(playCounts(audio()), false, 'paused again meanwhile');
    assert.equal(playCounts(audio({ paused: false, error: { code: 4 } })), false);
});

test('no element, no change', () => {
    assert.equal(pauseCounts(null, false), false);
    assert.equal(playCounts(null), false);
});

test('a paused track is recalled paused, also after a rename', () => {
    const track = { ID: '1', path: 'C:/m/1.mp3' };
    rememberPlayer({ track, playing: false, time: 42 });
    assert.deepEqual(recallPlayer(track), { track, playing: false, time: 42 });
    const renamed = refreshTrack(track, [{ id: '1', path: 'C:/m/new.mp3' }]);
    assert.notEqual(renamed, track);
    assert.equal(recallPlayer(renamed).playing, false);
});

test('a new pick, a closed player and a first start recall nothing', () => {
    const track = { ID: '1', path: 'C:/m/1.mp3' };
    rememberPlayer({ track, playing: false, time: 42 });
    assert.equal(recallPlayer({ ...track }), null, 'same track picked again');
    assert.equal(recallPlayer({ ID: '2' }), null);
    assert.equal(recallPlayer(null), null);
    rememberPlayer({ track: null, playing: false, time: 0 });
    assert.equal(recallPlayer(track), null);
    assert.equal(recallPlayer(null), null);
});
