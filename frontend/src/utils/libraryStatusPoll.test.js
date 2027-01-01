/**
 * node --test frontend/src/utils/libraryStatusPoll.test.js
 *
 * The library status poll: what counts as news, how often it asks, and that it never rests
 * while the loading overlay is up.
 */

import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';

import {
    SAME_LOADING_TEXT_LIMIT,
    sameStatus,
    skipStatusPoll,
    startStatusPoll,
    statusPollDelay,
} from './libraryStatusPoll.js';

const STATUS = {
    loaded: false,
    mode: 'xml',
    path: 'rekordbox.xml',
    tracks: 0,
    playlists: 0,
    loading_current_item: 'Idle',
};
const MINUTE = 60_000;

test('an equal answer keeps the old object, any changed field is news', () => {
    assert.equal(sameStatus(STATUS, { ...STATUS }), STATUS);
    for (const change of [
        { loaded: true },
        { tracks: 1 },
        { playlists: 1 },
        { path: 'b.xml' },
        { loading_current_item: 'Loading: A' },
    ]) {
        const next = { ...STATUS, ...change };
        assert.equal(sameStatus(STATUS, next), next, JSON.stringify(change));
    }
    const { path: _path, ...short } = STATUS;
    assert.equal(sameStatus(short, STATUS), STATUS);
    assert.equal(sameStatus(STATUS, short), short);
});

test('1 s while loading, else 5 s; only the slow stage rests while hidden', () => {
    assert.equal(statusPollDelay({ isInitialLoading: true }), 1000);
    assert.equal(statusPollDelay({ isInitialLoading: false, loadRunning: true }), 1000);
    assert.equal(statusPollDelay({ isInitialLoading: false }), 5000);
    assert.equal(skipStatusPoll({ hidden: true, delay: 1000 }), false);
    assert.equal(skipStatusPoll({ hidden: true, delay: 5000 }), true);
    assert.equal(skipStatusPoll({ hidden: false, delay: 5000 }), false);
});

/** Runs the poll on a fake clock for `ms`; returns the times it asked. */
const run = async (ms, { answer = () => STATUS, ...options } = {}) => {
    let clock = 0;
    let nextId = 1;
    const timers = new Map();
    const asked = [];
    const stop = startStatusPoll({
        isInitialLoading: false,
        isHidden: () => false,
        ...options,
        check: () => {
            asked.push(clock);
            return answer(clock);
        },
        setTimer: (fn, delay) => {
            timers.set(nextId, { at: clock + delay, fn });
            return nextId++;
        },
        clearTimer: (id) => timers.delete(id),
    });
    for (;;) {
        const due = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
        if (!due || due[1].at > ms) break;
        timers.delete(due[0]);
        clock = due[1].at;
        due[1].fn();
        await new Promise((resolve) => setImmediate(resolve));
    }
    stop();
    assert.equal(timers.size, 0, 'stopping leaves no timer behind');
    return asked;
};

test('one idle minute without a library: 12 requests instead of 60', async () => {
    const asked = await run(MINUTE);
    assert.equal(asked.length, 12);
    assert.equal(asked[0], 1000);
});

test('hidden: the slow stage asks nothing, the loading overlay keeps its 1 s', async () => {
    const isHidden = () => true;
    assert.equal((await run(MINUTE, { isHidden })).length, 0);
    assert.equal((await run(MINUTE, { isHidden, isInitialLoading: true })).length, 60);
});

test('a load the backend reports speeds the poll up at once', async () => {
    let n = 0;
    const answer = (at) => ({
        ...STATUS,
        loading_current_item: at >= 6000 ? `Loading: ${n++}` : 'Idle',
    });
    assert.deepEqual(await run(9000, { answer }), [1000, 6000, 7000, 8000, 9000]);
});

test('`loading` of the status counts as a load, also without a text', async () => {
    const answer = (at) => ({ ...STATUS, loaded: true, loading: at >= 6000 && at < 9000 });
    assert.deepEqual(await run(15_000, { answer }), [1000, 6000, 7000, 8000, 9000, 10_000, 15_000]);
    const long = await run(2 * MINUTE, { answer: () => ({ ...STATUS, loading: true }) });
    assert.equal(long.length, 120);
});

test('a loading text left behind by a failed load does not keep it fast', async () => {
    const answer = () => ({ ...STATUS, loading_current_item: 'Loading: Last' });
    const asked = await run(10 * MINUTE, { answer });
    const lastGap = asked.at(-1) - asked.at(-2);
    assert.equal(lastGap, 5000);
    assert.equal(asked[SAME_LOADING_TEXT_LIMIT] - asked[0], SAME_LOADING_TEXT_LIMIT * 1000);
});

test('failed and hanging requests do not stop the poll', async () => {
    assert.equal((await run(MINUTE, { answer: () => null, isInitialLoading: true })).length, 60);
    const hang = () => new Promise(() => {});
    assert.equal((await run(MINUTE, { answer: hang, isInitialLoading: true })).length, 60);
});

test('an XML import and a new empty library ask for the status at once', () => {
    // Neither sets the overlay nor a "Loading" text, so the poll alone would need up to 5 s.
    const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8');
    const view = read('../components/XmlImportView.jsx');
    assert.match(view, /setScanResult\(res\.data\);\s*onLibraryReplaced\?\.\(\);/);
    assert.match(
        view,
        /setScanResult\(\{ tracks: 0, playlists: 0 \}\);\s*onLibraryReplaced\?\.\(\);/
    );
    assert.match(
        read('../main.jsx'),
        /<XmlImportView onLibraryReplaced=\{checkLibraryStatus\} \/>/
    );
});
