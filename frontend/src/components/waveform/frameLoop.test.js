// Run: node --test frontend/src/components/waveform/frameLoop.test.js
import assert from 'node:assert/strict';
import test from 'node:test';
import EventEmitter from 'wavesurfer.js/dist/event-emitter.js';
import { createFrameLoop, followPlayer } from './frameLoop.js';

function fakeFrames() {
    const due = new Map();
    let nextId = 1;
    let requests = 0;
    return {
        request: (callback) => {
            requests += 1;
            due.set(nextId, callback);
            return nextId++;
        },
        cancel: (id) => due.delete(id),
        // Runs `count` screen refreshes.
        refresh(count = 1) {
            for (let i = 0; i < count; i++) {
                const callbacks = [...due.values()];
                due.clear();
                callbacks.forEach((callback) => callback());
            }
        },
        get requests() {
            return requests;
        },
        get due() {
            return due.size;
        },
    };
}

function setup({ playing = false, active = true } = {}) {
    const frames = fakeFrames();
    const drawn = { count: 0 };
    const loop = createFrameLoop({
        step: () => {
            drawn.count += 1;
        },
        request: frames.request,
        cancel: frames.cancel,
    });
    const view = { active };
    const ws = new EventEmitter();
    ws.playing = playing;
    ws.isPlaying = () => ws.playing;
    ws.play = () => {
        ws.playing = true;
        ws.emit('play');
    };
    ws.pause = (event = 'pause') => {
        ws.playing = false;
        ws.emit(event);
    };
    return { frames, drawn, loop, view, ws };
}

test('start twice gives one chain, stop leaves nothing behind', () => {
    const { frames, drawn, loop } = setup();
    loop.start();
    loop.start();
    assert.equal(frames.due, 1);
    frames.refresh(10);
    assert.equal(drawn.count, 10);
    assert.equal(frames.due, 1);
    loop.stop();
    assert.equal(frames.due, 0);
    frames.refresh(10);
    assert.equal(drawn.count, 10);
});

test('once draws one frame, shares it, and does not double a running loop', () => {
    const { frames, drawn, loop } = setup();
    loop.once();
    loop.once();
    frames.refresh(5);
    assert.equal(drawn.count, 1);
    assert.equal(frames.due, 0);
    loop.once();
    loop.start();
    loop.once();
    assert.equal(frames.due, 1);
    frames.refresh(5);
    assert.equal(drawn.count, 6);
});

test('stop from inside a frame ends the loop', () => {
    const frames = fakeFrames();
    const loop = createFrameLoop({
        step: () => loop.stop(),
        request: frames.request,
        cancel: frames.cancel,
    });
    loop.start();
    frames.refresh(3);
    assert.equal(frames.requests, 2);
    assert.equal(frames.due, 0);
});

test('paused for 60 s: one sync at the start, then no frame requests', () => {
    const { frames, drawn, loop, view, ws } = setup();
    followPlayer(ws, loop, () => view.active);
    frames.refresh();
    assert.equal(drawn.count, 1);
    const before = frames.requests;
    frames.refresh(3600);
    assert.equal(frames.requests - before, 0);
});

test('runs from play to pause or finish, with one last sync', () => {
    for (const end of ['pause', 'finish']) {
        const { frames, drawn, loop, view, ws } = setup();
        followPlayer(ws, loop, () => view.active);
        frames.refresh();
        ws.play();
        frames.refresh(60);
        assert.equal(drawn.count, 61, end);
        ws.pause(end);
        frames.refresh(60);
        assert.equal(drawn.count, 62, end);
        assert.equal(frames.due, 0, end);
    }
});

test('restarted by another listener of finish: keeps running', () => {
    const { frames, loop, view, ws } = setup({ playing: true });
    ws.on('finish', () => ws.play());
    followPlayer(ws, loop, () => view.active);
    ws.pause('finish');
    frames.refresh(5);
    assert.equal(frames.due, 1);
});

test('paused: each position event gives exactly one frame', () => {
    const { frames, drawn, loop, view, ws } = setup();
    followPlayer(ws, loop, () => view.active);
    frames.refresh();
    ['seeking', 'timeupdate', 'scroll', 'zoom', 'redraw'].forEach((event, index) => {
        ws.emit(event);
        frames.refresh(10);
        assert.equal(drawn.count, index + 2, event);
    });
});

test('hidden view: no requests, even while it plays; back: sync, loop only if it plays', () => {
    const { frames, drawn, loop, view, ws } = setup({ playing: true });
    const follower = followPlayer(ws, loop, () => view.active);
    frames.refresh(5);
    view.active = false;
    follower.update();
    const hidden = frames.requests;
    ws.emit('timeupdate');
    ws.pause();
    ws.play();
    frames.refresh(60);
    assert.equal(frames.requests, hidden);

    view.active = true;
    follower.update();
    frames.refresh(5);
    assert.equal(drawn.count, 10);
    assert.equal(frames.due, 1);

    view.active = false;
    follower.update();
    ws.pause();
    view.active = true;
    follower.update();
    frames.refresh(5);
    assert.equal(drawn.count, 11);
    assert.equal(frames.due, 0);
});

test('dispose removes every listener', () => {
    const { frames, loop, view, ws } = setup({ playing: true });
    const follower = followPlayer(ws, loop, () => view.active);
    follower.dispose();
    const before = frames.requests;
    ws.play();
    ws.pause();
    ['seeking', 'timeupdate', 'scroll', 'zoom', 'redraw', 'finish'].forEach((e) => ws.emit(e));
    assert.equal(frames.requests, before);
    assert.equal(frames.due, 0);
});
