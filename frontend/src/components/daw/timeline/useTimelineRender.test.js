/**
 * Runs the real render hook with a fake clock: React, the audio engine and the
 * canvas are stubs, so what counts is when the loop asks for frames, builds
 * bitmaps and frees them. What the canvas shows is not checked here.
 */
import assert from 'node:assert/strict';
import { register } from 'node:module';
import { test } from 'node:test';

// Stubs for react and DawEngine, and `.js` for Vite's extensionless imports.
const stub = (code) => `data:text/javascript,${encodeURIComponent(code)}`;
const STUBS = {
    react: stub(`export const useRef = (v) => globalThis.__hooks.useRef(v);
        export const useEffect = (fn, deps) => globalThis.__hooks.useEffect(fn, deps);`),
    '../../../audio/DawEngine': stub(
        'export const getCurrentTime = () => globalThis.__engineTime;'
    ),
};
register(
    stub(`const STUBS = ${JSON.stringify(STUBS)};
        export const resolve = (name, context, next) => {
            if (STUBS[name]) return { url: STUBS[name], shortCircuit: true };
            const bare = name.startsWith('.') && !name.endsWith('.js');
            return next(bare ? name + '.js' : name, context);
        };`)
);
const { useTimelineRender: runRenderHook } = await import('./useTimelineRender.js');

/** Canvas context that accepts every call and every property. */
const fakeContext = () =>
    new Proxy({}, { get: () => () => ({ addColorStop() {}, width: 10 }), set: () => true });

/** One mounted timeline with its own clock. */
function mountTimeline() {
    const bitmaps = [];
    const dispatched = [];
    const slots = [];
    let cursor = 0;
    let queued = null;
    let now = 1000;
    let requests = 0;

    globalThis.window = { innerWidth: 1600 };
    globalThis.Path2D = function Path2D() {
        return fakeContext();
    };
    globalThis.OffscreenCanvas = class {
        getContext() {
            return fakeContext();
        }
        transferToImageBitmap() {
            const bitmap = { closed: 0, close: () => (bitmap.closed += 1) };
            bitmaps.push(bitmap);
            return bitmap;
        }
    };
    globalThis.requestAnimationFrame = (fn) => {
        requests += 1;
        queued = fn;
        return requests;
    };
    globalThis.cancelAnimationFrame = () => (queued = null);
    globalThis.__engineTime = 0;
    globalThis.__hooks = {
        useRef: (value) => (slots[cursor++] ??= { current: value }),
        useEffect: (fn, deps) => {
            const slot = (slots[cursor++] ??= {});
            if (slot.deps && deps.every((dep, i) => Object.is(dep, slot.deps[i]))) return;
            slot.cleanup?.();
            slot.deps = deps;
            slot.cleanup = fn();
        },
    };

    const d = { width: 1600, height: 400, dpr: 1, scrollX: 0, lodLevel: 1, lastFrameTime: 0 };
    const props = {
        dispatch: (action) => dispatched.push(action),
        canvasRef: { current: { getContext: fakeContext } },
        ds: { current: d },
        goodFramesRef: { current: 0 },
    };
    let state = {
        zoom: 100,
        scrollX: 0,
        playhead: 0,
        isPlaying: false,
        regions: [{ id: 'r', timelineStart: 0, sourceStart: 0, duration: 300 }],
        selectedRegionIds: new Set(),
        bpm: 128,
        tempoMap: [],
        totalDuration: 300,
        hotCues: [],
        memoryCues: [],
        loops: [],
        fallbackPeaks: Array(3000).fill(0.5),
        waveformStyle: 'liquid',
    };
    const render = (active, change = {}) => {
        state = { ...state, ...change };
        cursor = 0;
        runRenderHook({ ...props, state, active });
    };
    const frames = (count, ms) => {
        for (let i = 0; i < count; i++) {
            now += typeof ms === 'function' ? ms() : ms;
            const fn = queued;
            queued = null;
            fn?.(now);
        }
    };
    return {
        d,
        bitmaps,
        dispatched,
        render,
        frames,
        requests: () => requests,
        unmount: () => slots.forEach((slot) => slot.cleanup?.()),
    };
}

test('slow frames: a few rebuilds in a minute, all old bitmaps closed', (t) => {
    const daw = mountTimeline();
    daw.render(true);
    daw.frames(1801, 33.3);
    const closed = daw.bitmaps.filter((b) => b.closed === 1).length;
    t.diagnostic(`rebuilds ${daw.bitmaps.length}, closed ${closed}`);
    assert.equal(daw.bitmaps.length, 4); // the first picture + 3 levels
    assert.equal(closed, 3);
    assert.equal(daw.bitmaps.at(-1).closed, 0);
    daw.unmount();
    assert.ok(daw.bitmaps.every((b) => b.closed === 1));
});

test('60 Hz: late frames leave no coarse waveform behind', (t) => {
    const daw = mountTimeline();
    daw.render(true);
    daw.frames(1, 16.67);
    daw.frames(5, 33.3);
    daw.frames(3600, 16.67);
    t.diagnostic(`level ${daw.d.lodLevel}`);
    assert.equal(daw.d.lodLevel, 1);
});

test('a state change after a level change does not build the waveform again', () => {
    const daw = mountTimeline();
    daw.render(true);
    daw.frames(1, 16.67);
    daw.frames(1, 33.3);
    assert.equal(daw.d.lodLevel, 2);
    daw.frames(1, 16.67);
    const built = daw.bitmaps.length;
    assert.equal(built, 2); // the first picture + the coarser one
    daw.render(true, { selectedRegionIds: new Set() });
    daw.frames(1, 16.67);
    assert.equal(daw.bitmaps.length, built);
});

test('a slow rebuild does not throw the waveform back to the coarser level', () => {
    const daw = mountTimeline();
    let built = 0;
    daw.render(true);
    // Every frame after a rebuild comes late: the rebuild itself took that long.
    daw.frames(3600, () => {
        const late = daw.bitmaps.length > built;
        built = daw.bitmaps.length;
        return late ? 40 : 16.67;
    });
    assert.equal(daw.d.lodLevel, 1);
    assert.ok(daw.bitmaps.length <= 7, `${daw.bitmaps.length} rebuilds`);
});

test('hidden: no frame requests; visible again: drawn at once', (t) => {
    const daw = mountTimeline();
    daw.render(true);
    daw.frames(10, 16.67);
    const before = daw.requests();
    daw.render(false);
    daw.frames(3600, 16.67);
    t.diagnostic(`requests while hidden ${daw.requests() - before}`);
    assert.equal(daw.requests() - before, 0);

    const built = daw.bitmaps.length;
    daw.render(true);
    daw.frames(1, 16.67);
    assert.equal(daw.bitmaps.length, built + 1);
    assert.equal(daw.bitmaps.at(-1).closed, 0);
    assert.equal(daw.d.lodLevel, 1);
    assert.equal(daw.d.scrollX, 0); // nothing played: the view stays where it was
});

test('back from hidden during playback: the view is at the playhead', () => {
    const daw = mountTimeline();
    daw.render(true, { isPlaying: true });
    daw.frames(10, 16.67);
    daw.render(false);
    daw.d.width = 0; // what the layout pass measures under display: none
    globalThis.__engineTime = 60;
    daw.render(true);
    daw.frames(2, 16.67);
    daw.d.width = 1600;
    daw.frames(1, 16.67);
    assert.equal(daw.d.playhead, 60);
    assert.equal(daw.d.scrollX, 60 * 100 - 1600 * 0.3);
    assert.deepEqual(daw.dispatched.at(-1), { type: 'SET_SCROLL_X', payload: 5520 });
});

test('playback that ended while hidden: the view is at the parked playhead', () => {
    const daw = mountTimeline();
    daw.render(true, { isPlaying: true });
    daw.frames(10, 16.67);
    daw.render(false);
    daw.render(false, { isPlaying: false, playhead: 200 });
    daw.render(true);
    daw.frames(1, 16.67);
    assert.equal(daw.d.scrollX, 200 * 100 - 1600 * 0.3);
});
