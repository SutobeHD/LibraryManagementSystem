// node:test — `node --test frontend/src/utils/extendedStore.test.js`
import assert from 'node:assert/strict';
import test from 'node:test';

import { createExtendedStore } from './extendedStore.js';

const job = (state, done = 0) => ({ job_id: 'j', state, total: 4, done, calls: done, note: '' });

/** A store on a scripted backend; `tick()` runs the pending poll. */
const setup = (over = {}) => {
    const calls = { badges: 0, stop: 0 };
    const errors = [];
    let pending = null;
    const api = {
        fetchBadges: async () => {
            calls.badges += 1;
            return { 1: 'high' };
        },
        fetchStatus: async () => null,
        startScan: async () => job('running'),
        stopScan: async () => {
            calls.stop += 1;
        },
        ...over,
    };
    const store = createExtendedStore({
        api,
        pollMs: 1,
        maxPollFailures: 2,
        onError: (what) => errors.push(what),
        timers: {
            set: (fn) => {
                pending = fn;
                return 1;
            },
            clear: () => {
                pending = null;
            },
        },
    });
    const tick = async () => {
        const fn = pending;
        pending = null;
        await fn();
    };
    return { store, api, calls, errors, tick, waiting: () => pending !== null };
};

test('badges: read on a change, none before and none after the library is gone', async () => {
    const { store } = setup();
    let told = 0;
    const off = store.subscribe(() => (told += 1));
    assert.equal(store.getBadge('1'), null);
    await store.changed();
    assert.equal(store.getBadge('1'), 'high');
    assert.equal(store.getBadge(1), 'high');
    assert.equal(store.getBadge('2'), null);
    assert.equal(store.getState().version, 1);
    store.clearBadges();
    assert.equal(store.getBadge('1'), null);
    off();
    const before = told;
    store.clearBadges();
    assert.equal(told, before);
});

test('badges: changes during a request end in one more request, not one each', async () => {
    const answers = [];
    const { store } = setup({ fetchBadges: () => new Promise((done) => answers.push(done)) });
    const first = store.changed();
    store.changed();
    store.changed();
    assert.equal(answers.length, 1);
    answers[0]({ 1: 'high' });
    await new Promise((r) => setImmediate(r));
    assert.equal(answers.length, 2);
    assert.equal(store.getBadge('1'), null); // the outdated answer is not shown
    answers[1]({ 2: 'medium' });
    await first;
    assert.equal(store.getBadge('2'), 'medium');
});

test('badges: a failed request keeps the marks and is reported', async () => {
    let fail = false;
    const { store, errors } = setup({
        fetchBadges: async () => {
            if (fail) throw new Error('503');
            return { 1: 'high' };
        },
    });
    await store.changed();
    fail = true;
    await store.changed();
    assert.equal(store.getBadge('1'), 'high');
    assert.deepEqual(errors, ['badges']);
});

test('badges: an answer that arrives after the library was closed is dropped', async () => {
    let answer;
    const { store } = setup({ fetchBadges: () => new Promise((done) => (answer = done)) });
    const reading = store.changed();
    store.clearBadges();
    answer({ 1: 'high' });
    await reading;
    assert.equal(store.getBadge('1'), null);
});

test('search: progress is polled until the end, then the marks are read again', async () => {
    const script = [job('running', 2), job('done', 4)];
    const { store, calls, tick, waiting } = setup({ fetchStatus: async () => script.shift() });
    await store.start({});
    assert.equal(store.getState().job.state, 'running');
    await tick();
    assert.equal(store.getState().job.done, 2);
    assert.equal(calls.badges, 0);
    await tick();
    assert.equal(store.getState().job.state, 'done');
    assert.equal(calls.badges, 1);
    assert.equal(waiting(), false);
});

test('search: one that is over at once still refreshes the list', async () => {
    const { store, calls, waiting } = setup({ startScan: async () => job('done', 4) });
    await store.start({});
    assert.equal(store.getState().job.state, 'done');
    assert.equal(store.getState().version, 1);
    assert.equal(calls.badges, 1);
    assert.equal(waiting(), false);
});

test('search: stop shows as stopping until the job ends; a refused stop is taken back', async () => {
    const script = [job('running', 2), job('stopped', 2)];
    const { store, api, calls, tick } = setup({ fetchStatus: async () => script.shift() });
    await store.start({});
    await store.stop();
    assert.equal(calls.stop, 1);
    await tick();
    assert.equal(store.getState().stopping, true);
    await tick();
    assert.equal(store.getState().stopping, false);
    assert.equal(store.getState().job.state, 'stopped');

    await store.start({});
    api.stopScan = async () => {
        throw new Error('down');
    };
    await assert.rejects(store.stop());
    assert.equal(store.getState().stopping, false);
});

test('search: a refused start changes nothing and reaches the caller', async () => {
    const { store, waiting } = setup({
        startScan: async () => {
            throw new Error('409');
        },
    });
    await assert.rejects(store.start({}), /409/);
    assert.equal(store.getState().job, null);
    assert.equal(waiting(), false);
});

test('search: a silent backend ends it after the allowed failures', async () => {
    const { store, errors, tick, waiting } = setup({
        fetchStatus: async () => {
            throw new Error('down');
        },
    });
    await store.start({});
    await tick();
    assert.equal(store.getState().job.state, 'running');
    await tick();
    assert.equal(store.getState().job.state, 'failed');
    assert.equal(waiting(), false);
    assert.deepEqual(errors, ['status', 'status']);
});

test('search: a restarted backend without the job ends it, an idle one shows nothing', async () => {
    const { store, tick, waiting } = setup();
    await store.refreshJob();
    assert.equal(store.getState().job, null);
    assert.equal(waiting(), false);
    await store.start({});
    await tick();
    assert.equal(store.getState().job.state, 'failed');
});

test('search: one that already runs is picked up', async () => {
    const { store, waiting } = setup({ fetchStatus: async () => job('running', 1) });
    await store.refreshJob();
    assert.equal(store.getState().job.done, 1);
    assert.equal(waiting(), true);
});

test('search: a status asked before the start does not end the new search', async () => {
    let answer;
    const { store } = setup({ fetchStatus: () => new Promise((done) => (answer = done)) });
    const asking = store.refreshJob();
    await store.start({});
    answer(null);
    await asking;
    assert.equal(store.getState().job.state, 'running');
});
