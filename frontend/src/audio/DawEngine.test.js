/**
 * DawEngine with a fake AudioContext and a clock the test moves by hand.
 *
 * From the project root (the resolver adds the `.js` Vite leaves out):
 *
 *   node --import ./frontend/src/audio/dawState/dawReducer.test.resolver.mjs \
 *        --test frontend/src/audio/DawEngine.test.js
 */
import { afterEach, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { createElement } from 'react';
import { renderToString } from 'react-dom/server';

import * as DawEngine from './DawEngine.js';
import { createInitialState } from './dawState/helpers.js';
import { regionsReducer } from './dawState/regions.js';
import useDawKeyhandlers from '../components/daw/useDawKeyhandlers.js';

// ─── Fakes ─────────────────────────────────────────────────────────────────────

let now = 0; // milliseconds
let timers = [];
let nextTimerId = 1;
let contexts = [];
let decodes = 0;
let holdResume = null; // a promise: resume() waits for it

const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;

class FakeContext {
    constructor() {
        this.state = 'running';
        this.audible = 0; // the context clock stands still while suspended
        this.since = now;
        this.sources = [];
        this.suspends = 0;
        contexts.push(this);
    }
    get currentTime() {
        return (this.audible + (this.state === 'running' ? now - this.since : 0)) / 1000;
    }
    async suspend() {
        this.suspends++;
        await null; // the state follows later, as in a browser
        this.audible = this.currentTime * 1000;
        this.state = 'suspended';
    }
    async resume() {
        await holdResume;
        if (this.state === 'closed') throw new Error('closed');
        await null;
        if (this.state !== 'running') this.since = now;
        this.state = 'running';
    }
    async close() {
        await null;
        this.state = 'closed';
    }
    async decodeAudioData() {
        decodes++;
        return { duration: 30, length: 1, numberOfChannels: 2 };
    }
    createBufferSource() {
        const source = { stopped: false, connect() {}, disconnect() {} };
        source.start = (...args) => (source.started = args);
        source.stop = () => (source.stopped = true);
        this.sources.push(source);
        return source;
    }
}

globalThis.window = {
    AudioContext: FakeContext,
    __TAURI_INTERNALS__: { convertFileSrc: (path) => `asset://${path}` },
};
let answer = async () => ({
    ok: true,
    headers: new Map(),
    arrayBuffer: async () => new ArrayBuffer(8),
});
globalThis.fetch = (url) => answer(url);

const settle = () => new Promise((resolve) => setImmediate(resolve));

/** Move the clock on; timers fire in order, promises settle in between. */
async function pass(ms) {
    const until = now + ms;
    for (;;) {
        await settle();
        const due = timers.filter((t) => t.at <= until).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter((t) => t !== due);
        now = due.at;
        due.fn();
    }
    now = until;
    await settle();
}

const REGION = {
    id: 'r1',
    timelineStart: 0,
    duration: 30,
    sourceStart: 0,
    sourceEnd: 30,
    sourceDuration: 30,
};
const BUFFER = { duration: 30 };
const { IDLE_SUSPEND_MS } = DawEngine;

/** playRegions with a counter for onEnd. */
async function play(from, { regions = [REGION], to = null } = {}) {
    const ends = { count: 0 };
    await DawEngine.playRegions(regions, BUFFER, from, to, () => ends.count++);
    return ends;
}

beforeEach(() => {
    now = 0;
    timers = [];
    contexts = [];
    decodes = 0;
    holdResume = null;
    globalThis.setTimeout = (fn, ms = 0) => {
        const id = nextTimerId++;
        timers.push({ id, fn, at: now + ms });
        return id;
    };
    globalThis.clearTimeout = (id) => {
        timers = timers.filter((t) => t.id !== id);
    };
});

afterEach(async () => {
    await DawEngine.dispose();
    assert.equal(timers.length, 0, 'dispose() leaves no timer behind');
    globalThis.setTimeout = realSetTimeout;
    globalThis.clearTimeout = realClearTimeout;
});

// ─── One decoded track ─────────────────────────────────────────────────────────

test('only the latest track stays decoded', async () => {
    const first = await DawEngine.loadAudio('A.mp3');
    assert.equal(await DawEngine.loadAudio('A.mp3'), first);
    assert.equal(decodes, 1, 'the same track again comes from the cache');

    await DawEngine.loadAudio('B.mp3');
    await DawEngine.loadAudio('A.mp3');
    assert.equal(decodes, 3, 'A was dropped when B came in');
});

test('a slow load that a newer one has overtaken does not push it out', async () => {
    const quick = answer;
    let release;
    const gate = new Promise((resolve) => (release = resolve));
    answer = async (url) => {
        if (url.includes('slow')) await gate;
        return quick(url);
    };
    const slow = DawEngine.loadAudio('slow.mp3');
    await DawEngine.loadAudio('new.mp3');
    release();
    await slow;
    answer = quick;

    await DawEngine.loadAudio('new.mp3');
    assert.equal(decodes, 2);
});

// ─── End of playback ───────────────────────────────────────────────────────────

test('playing to the end reports it once and lets go of the source nodes', async () => {
    const ends = await play(29);
    await pass(900);
    assert.equal(ends.count, 0);
    assert.equal(DawEngine.isPlaying(), true);
    await pass(5000);
    assert.equal(ends.count, 1);
    assert.equal(DawEngine.isPlaying(), false);
    assert.equal(contexts[0].sources[0].stopped, true);
});

for (const [name, from, options] of [
    ['at the end', 30, {}],
    ['behind the loop end', 20, { to: 10 }],
    ['without regions', 5, { regions: [] }],
]) {
    test(`play ${name}: nothing to hear, onEnd once, not playing`, async () => {
        const ends = await play(from, options);
        assert.equal(ends.count, 1);
        assert.equal(DawEngine.isPlaying(), false);
        assert.equal(DawEngine.getCurrentTime(), from);
        await pass(1000);
        assert.equal(ends.count, 1);
    });
}

test('onEnd never comes before the caller has gone on', async () => {
    const order = [];
    const started = DawEngine.playRegions([], BUFFER, 0, null, () => order.push('end'));
    order.push('caller');
    await started;
    assert.deepEqual(order, ['caller', 'end']);
});

test('stop and start within 50 ms leaves one end check, the old onEnd stays silent', async () => {
    const old = await play(0);
    await pass(20);
    DawEngine.stopPlayback();
    const fresh = await play(29);
    assert.equal(timers.length, 1);
    await pass(200);
    assert.equal(timers.length, 1);
    await pass(2000);
    assert.equal(old.count, 0);
    assert.equal(fresh.count, 1);
});

// ─── Idle output ───────────────────────────────────────────────────────────────

test('the output sleeps after a stop and wakes up for the next start', async () => {
    await play(0);
    await pass(3000);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS - 1);
    assert.equal(contexts[0].state, 'running');
    await pass(1);
    assert.equal(contexts[0].state, 'suspended');

    await play(10);
    assert.equal(contexts[0].state, 'running');
    await pass(2000);
    assert.equal(DawEngine.getCurrentTime(), 12);
    assert.equal(contexts.length, 1);
});

test('the output never sleeps while playing', async () => {
    await play(0);
    await pass(29_000);
    assert.equal(contexts[0].suspends, 0);
    assert.equal(DawEngine.isPlaying(), true);
});

test('a start within the idle time cancels the sleep', async () => {
    await play(0);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS - 100);
    await play(0);
    await pass(IDLE_SUSPEND_MS + 100);
    assert.equal(contexts[0].suspends, 0);
});

test('the output sleeps after the natural end, after a bare resume and after a load', async () => {
    await play(29);
    await pass(1100 + IDLE_SUSPEND_MS);
    assert.equal(contexts[0].state, 'suspended', 'natural end');

    await DawEngine.resumeContext();
    await settle();
    assert.equal(contexts[0].state, 'running');
    await pass(IDLE_SUSPEND_MS);
    assert.equal(contexts[0].state, 'suspended', 'resumeContext() without playback');

    await DawEngine.dispose();
    await DawEngine.loadAudio('A.mp3');
    await pass(IDLE_SUSPEND_MS);
    assert.equal(contexts[1].state, 'suspended', 'track opened, never played');
    await DawEngine.loadAudio('B.mp3');
    assert.equal(contexts[1].state, 'suspended', 'decoding does not wake it');
});

test('a start in the moment the output falls asleep is heard', async () => {
    const ctx = DawEngine.getAudioContext();
    timers.shift().fn(); // the idle timer: suspend() runs, the state still reads 'running'
    assert.equal(ctx.suspends, 1);
    assert.equal(ctx.state, 'running');
    await play(0);
    await settle();
    assert.equal(ctx.state, 'running');
    assert.equal(DawEngine.isPlaying(), true);
});

test('a stop while the output wakes up wins over the start', async () => {
    await play(0);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS);
    let wake;
    holdResume = new Promise((resolve) => (wake = resolve));
    const starting = play(0);
    DawEngine.stopPlayback();
    wake();
    const ends = await starting;
    assert.equal(DawEngine.isPlaying(), false);
    assert.equal(contexts[0].sources.length, 1);
    assert.equal(ends.count, 0);
});

/** The order of DjEditDaw's handlePlay; `ui.playing` is the state of the button. */
async function pressPlay(ui, from = 0) {
    await DawEngine.resumeContext();
    ui.playing = true;
    await DawEngine.playRegions([REGION], BUFFER, from, null, () => (ui.playing = false));
}

test('Stop during the wake-up wins over the Play button', async () => {
    const ui = { playing: false };
    await pressPlay(ui);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS);
    assert.equal(contexts[0].state, 'suspended');

    let wake;
    holdResume = new Promise((resolve) => (wake = resolve));
    ui.playing = false;
    const starting = pressPlay(ui);
    await pass(10);
    assert.equal(ui.playing, true, 'the button reacts at once, so a second press stops');
    DawEngine.stopPlayback();
    ui.playing = false;
    wake();
    await starting;
    await settle();
    assert.equal(DawEngine.isPlaying(), false);
    assert.equal(ui.playing, false);
    assert.equal(contexts[0].sources.length, 1, 'nothing new was scheduled');
    await pass(IDLE_SUSPEND_MS);
    assert.equal(contexts[0].state, 'suspended', 'and the output sleeps again');
});

test('an output that does not start puts the button back', async (t) => {
    t.mock.method(console, 'warn', () => {});
    t.mock.method(console, 'error', () => {});
    await play(0);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS);
    holdResume = Promise.reject(new Error('no device'));
    holdResume.catch(() => {});
    const ui = { playing: false };
    await pressPlay(ui);
    assert.equal(DawEngine.isPlaying(), false);
    assert.equal(ui.playing, false);
});

test('quick Play / Stop leaves one source, one context and an undisturbed clock', async () => {
    const ui = { playing: false };
    await pressPlay(ui);
    await pass(1000);
    DawEngine.stopPlayback();
    await pass(IDLE_SUSPEND_MS);
    const [ctx] = contexts;
    for (let i = 0; i < 8; i++) {
        await pressPlay(ui);
        await pass(120);
        DawEngine.stopPlayback();
        await pass(80);
    }
    const sleeps = ctx.suspends;
    await pressPlay(ui);
    for (let second = 1; second <= 18; second++) {
        await pass(1000);
        assert.ok(Math.abs(DawEngine.getCurrentTime() - second) < 1e-6, `at ${second} s`);
    }
    assert.equal(contexts.length, 1);
    assert.equal(ctx.suspends, sleeps);
    assert.equal(ctx.sources.filter((s) => !s.stopped).length, 1);
    assert.equal(timers.length, 1);
    await pass(12_100);
    assert.equal(ui.playing, false, 'the end puts the button back');
});

test('dispose never leaves a closed context to the next caller', async () => {
    const old = DawEngine.getAudioContext();
    const closing = DawEngine.dispose();
    assert.notEqual(DawEngine.getAudioContext(), old);
    await closing;
    assert.equal(old.state, 'closed');
    assert.equal(DawEngine.getAudioContext().state, 'running');
});

// ─── Paste / duplicate shortcuts on the running engine ─────────────────────────

/** Press one shortcut on the given state; returns what reached the reducer. */
function press(action, state) {
    const sent = [];
    const pendingResumeAt = { current: null };
    let handlers;
    const Probe = () => {
        ({ handlers } = useDawKeyhandlers({
            state,
            dispatch: (a) => sent.push(a.type),
            playheadStore: { getLiveTime: () => 5 },
            pendingResumeAt,
        }));
        return null;
    };
    renderToString(createElement(Probe));
    handlers[action]({ preventDefault() {} });
    return { sent, resumeAt: pendingResumeAt.current };
}

for (const [action, type, ready] of [
    ['paste', 'PASTE_INSERT', { clipboard: [{ ...REGION, _offset: 0 }], clipboardSpan: 30 }],
    ['duplicate', 'DUPLICATE_SELECTION', { selectedRegionIds: new Set(['r1']) }],
]) {
    const state = { ...createInitialState(), regions: [REGION], isPlaying: true };

    test(`${action} with nothing to ${action} leaves the playback alone`, async () => {
        assert.equal(regionsReducer(state, { type }), state, 'the reducer would change nothing');
        await play(0);
        assert.deepEqual(press(action, state), { sent: [], resumeAt: null });
        assert.equal(DawEngine.isPlaying(), true);
    });

    test(`${action} with something to ${action} still restarts the playback`, async () => {
        const full = { ...state, ...ready };
        assert.notEqual(regionsReducer(full, { type }).regions, full.regions);
        await play(0);
        const { sent, resumeAt } = press(action, full);
        assert.equal(sent.at(-1), type);
        assert.equal(resumeAt, 5);
        assert.equal(DawEngine.isPlaying(), false);
    });
}

test('the backend is asked at the address of the app, not at a fixed port', async () => {
    const before = answer;
    const asked = [];
    answer = (url) => {
        asked.push(url);
        return url.startsWith('asset:') ? Promise.reject(new Error('blocked')) : before(url);
    };
    const tauri = window.__TAURI_INTERNALS__;
    try {
        await DawEngine.loadAudio('C:/a b.aiff');
        await DawEngine.loadAudio('C:/c.mp3');
        delete window.__TAURI_INTERNALS__; // a browser: the dev server passes /api on
        await DawEngine.loadAudio('C:/d.mp3');
    } finally {
        window.__TAURI_INTERNALS__ = tauri;
        answer = before;
        DawEngine.clearCache();
    }
    const stream = '/api/audio/stream?path=C%3A%2F';
    assert.deepEqual(asked, [
        `http://127.0.0.1:8000${stream}a%20b.aiff`,
        'asset://C:/c.mp3',
        `http://127.0.0.1:8000${stream}c.mp3`,
        `${stream}d.mp3`,
    ]);
});
