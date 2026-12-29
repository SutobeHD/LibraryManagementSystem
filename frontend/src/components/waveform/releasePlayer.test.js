// Run: node --test frontend/src/components/waveform/releasePlayer.test.js
import assert from 'node:assert/strict';
import test from 'node:test';
// The installed classes, not a copy: the leak sits in Player.destroy() and has to show up here
// again when wavesurfer.js is upgraded and changes it.
import Player from 'wavesurfer.js/dist/player.js';
import WebAudioPlayer from 'wavesurfer.js/dist/webaudio.js';
import { releasePlayer } from './releasePlayer.js';

class FakeAudioContext {
    state = 'running';
    closeCalls = 0;
    destination = {};
    createGain() {
        return { gain: { value: 1 }, connect() {}, disconnect() {} };
    }
    async close() {
        this.closeCalls += 1;
        if (this.state === 'closed') throw new Error('InvalidStateError');
        this.state = 'closed';
    }
}

// What WaveSurfer.create({ backend: 'WebAudio' }) builds, minus the rendering.
function mountPlayer() {
    const context = new FakeAudioContext();
    const media = new WebAudioPlayer(context);
    media.buffer = { duration: 1 };
    return { context, media, ws: new Player({ media }) };
}

test('20 players: every audio context is closed exactly once and the sound is dropped', () => {
    const mounts = Array.from({ length: 20 }, mountPlayer);
    mounts.forEach(({ ws }) => releasePlayer(ws));
    assert.equal(mounts.filter(({ context }) => context.state === 'running').length, 0);
    assert.deepEqual(
        mounts.map(({ context }) => context.closeCalls),
        Array(20).fill(1)
    );
    assert.ok(mounts.every(({ media }) => media.buffer === null));
});

test('reads the media element before destroy, closes after it', () => {
    const calls = [];
    const player = {
        buffer: {},
        audioContext: {
            state: 'running',
            close: async () => calls.push('close'),
        },
    };
    let destroyed = false;
    releasePlayer({
        getMediaElement: () => {
            calls.push('getMediaElement');
            return destroyed ? null : player;
        },
        destroy: () => {
            destroyed = true;
            calls.push('destroy');
        },
    });
    assert.deepEqual(calls, ['getMediaElement', 'destroy', 'close']);
    assert.equal(player.buffer, null);
});

test('closes the context even when destroy throws', () => {
    const { context, ws } = mountPlayer();
    ws.destroy = () => {
        throw new Error('plugin failed');
    };
    assert.throws(() => releasePlayer(ws), /plugin failed/);
    assert.equal(context.state, 'closed');
});

test('missing player: nothing to do', () => {
    assert.doesNotThrow(() => releasePlayer(null));
    assert.doesNotThrow(() => releasePlayer(undefined));
});

test('missing fields: still destroys', () => {
    let destroyed = 0;
    const destroy = () => {
        destroyed += 1;
    };
    releasePlayer({ destroy });
    releasePlayer({ destroy, getMediaElement: () => undefined });
    releasePlayer({ destroy, getMediaElement: () => ({ buffer: {} }) });
    releasePlayer({ destroy, getMediaElement: () => ({ buffer: {}, audioContext: {} }) });
    assert.equal(destroyed, 4);
});

test('context already closed: no second close, no unhandled rejection', async () => {
    const { context, ws } = mountPlayer();
    context.state = 'closed';
    releasePlayer(ws);
    assert.equal(context.closeCalls, 0);

    // Closed by somebody else between the check and the call: the rejection stays inside.
    const unhandled = [];
    const record = (reason) => unhandled.push(reason);
    process.on('unhandledRejection', record);
    const racing = mountPlayer();
    racing.context.close = () => Promise.reject(new Error('InvalidStateError'));
    releasePlayer(racing.ws);
    await new Promise((resolve) => setImmediate(resolve));
    process.off('unhandledRejection', record);
    assert.deepEqual(unhandled, []);
});

test('plain media element: destroyed, nothing added to it', () => {
    const element = { src: '' };
    let destroyed = 0;
    releasePlayer({ getMediaElement: () => element, destroy: () => (destroyed += 1) });
    assert.equal(destroyed, 1);
    assert.deepEqual(Object.keys(element), ['src']);
});
