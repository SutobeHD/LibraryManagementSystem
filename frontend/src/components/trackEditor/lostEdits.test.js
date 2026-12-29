import assert from 'node:assert/strict';
import test from 'node:test';

import { createLostEdits, createTurns } from './lostEdits.js';
import { createSaveQueue } from './saveQueue.js';

const LIB = 'live|C:/a/master.db';
const OTHER = 'xml|C:/a/rekordbox.xml';
const PREFIX = 'lms.trackEdits.pending|';
const GONE = [404, 'track not found'];
const CUE = { id: 'a', slot: 0, in_ms: 5, out_ms: null, name: '', readonly: false, raw: {} };

const httpError = (status, detail) =>
    Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });

function memoryStorage() {
    const data = new Map();
    return {
        data,
        get length() {
            return data.size;
        },
        key: (i) => [...data.keys()][i] ?? null,
        getItem: (k) => data.get(k) ?? null,
        setItem: (k, v) => data.set(k, v),
        removeItem: (k) => data.delete(k),
    };
}

const plant = (storage, trackId, over = {}) =>
    storage.setItem(
        `${PREFIX}${LIB}|${trackId}`,
        JSON.stringify({
            library: LIB,
            trackId,
            title: `Song ${trackId}`,
            op: 'put',
            items: [CUE],
            rev: 0,
            base_token: 't0',
            sent: [],
            ...over,
        })
    );

// Lets every settled promise run on.
const tick = async () => {
    for (let i = 0; i < 60; i++) await null;
};

/**
 * One start of the app with the page open. `answers` maps a track to the `[status, detail]`
 * of its refusal; a track without one is saved. A dialog stays open until `press`.
 */
async function start(storage, answers, { library = LIB } = {}) {
    const sent = [];
    const dialogs = [];
    const troubles = [];
    const replaced = [];
    const state = { open: library, answers };
    const reply = (kind) => async (trackId, body) => {
        sent.push(`${kind} ${trackId}`);
        const refusal = state.answers[trackId];
        if (refusal instanceof Error) throw refusal;
        if (refusal) throw httpError(...refusal);
        return { state: 'ok', source: 'app', items: body.items ?? [], base_token: 't0', rev: 1 };
    };
    const queue = createSaveQueue({
        client: { put: reply('put'), discard: reply('discard'), library: async () => state.open },
        storage,
        clock: { now: () => 0, setTimeout: () => 1, clearTimeout: () => {} },
        retryMs: [2000],
        onTrouble: (e) => !e.lost && troubles.push(`${e.status} ${e.trackId}`),
        onReplaced: (_lib, id) => replaced.push(id),
    });
    const inTurn = createTurns();
    const confirm = (options) =>
        new Promise((resolve) => {
            dialogs.push({ ...options, resolve });
        });
    const lostEdits = createLostEdits({ queue, confirm, inTurn });
    queue.subscribe(lostEdits.look);
    queue.setLibrary(library);
    lostEdits.show(library);
    await tick();
    return {
        queue,
        sent,
        dialogs,
        troubles,
        replaced,
        state,
        inTurn,
        lostEdits,
        confirm,
        async press(answer) {
            dialogs.at(-1).resolve(answer);
            await tick();
        },
    };
}

test('lost edit: thrown away it is gone, also after a restart', async () => {
    const storage = memoryStorage();
    plant(storage, '9', { title: 'Lost Song' });
    const s = await start(storage, { 9: GONE });
    assert.equal(s.dialogs.length, 1);
    assert.equal(
        s.dialogs[0].message,
        '"Lost Song" is no longer in this library. Its cue edit was never saved.'
    );
    await s.press('discard');
    assert.equal(storage.length, 0);
    assert.equal(s.queue.get(LIB, '9'), null);
    assert.deepEqual([s.sent, s.replaced, s.troubles], [['put 9'], ['9'], []]);

    const again = await start(storage, { 9: GONE });
    assert.deepEqual([again.sent, again.dialogs], [[], []]);
});

test('lost edit: Enter, Space, Escape and the X keep it, only its own button throws it away', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    // confirmModal answers true for its focused button and for Enter, false for Escape and
    // the X; Enter leaves a focused button alone only with a discardLabel.
    for (const answer of [true, false]) {
        const s = await start(storage, { 9: GONE });
        const { confirmLabel, discardLabel, cancelLabel, danger } = s.dialogs[0];
        assert.deepEqual(
            [confirmLabel, discardLabel, cancelLabel, danger],
            ['Keep', 'Throw away', 'Decide later', undefined]
        );
        await s.press(answer);
        assert.equal(storage.length, 1);
        assert.equal(s.queue.get(LIB, '9').lost, true);
        assert.equal(s.dialogs.length, 1);
    }
});

test('lost edit: kept it is not sent or asked about again before the next start', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    const s = await start(storage, { 9: GONE });
    const before = storage.getItem(`${PREFIX}${LIB}|9`);
    await s.press(false);
    s.queue.kick();
    // The page is left and shown again; the backend restarts.
    s.lostEdits.show('');
    s.lostEdits.show(LIB);
    s.queue.setLibrary('');
    s.queue.setLibrary(LIB);
    await tick();
    assert.deepEqual([s.sent, s.dialogs.length, s.troubles], [['put 9'], 1, []]);
    // A Retry by the user goes out, without a second question.
    s.queue.retry(LIB, '9');
    await tick();
    assert.deepEqual([s.sent.length, s.dialogs.length, s.troubles], [2, 1, []]);
    assert.deepEqual(JSON.parse(storage.getItem(`${PREFIX}${LIB}|9`)).items, [CUE]);
    assert.equal(storage.getItem(`${PREFIX}${LIB}|9`), before);

    const again = await start(storage, { 9: GONE });
    assert.equal(again.dialogs.length, 1);
    await again.press(false);
    // The track is back in the library.
    const back = await start(storage, {});
    assert.deepEqual([back.sent, back.dialogs, storage.length], [['put 9'], [], 0]);
});

test('lost edit: only the answer of the route itself counts', async () => {
    const refusals = [
        [404, 'Not Found'],
        [404, undefined],
        [404, { message: 'track not found' }],
        [503, 'library is loading'],
        [401, 'track not found'],
        [500, 'track not found'],
        new Error('Network Error'),
    ];
    for (const refusal of refusals) {
        const storage = memoryStorage();
        plant(storage, '9');
        const s = await start(storage, { 9: refusal });
        assert.deepEqual(s.dialogs, [], String(refusal));
        assert.equal(storage.length, 1);
        const status = [404, 500].includes(refusal[0]) ? 'stuck' : 'failed';
        assert.equal(s.queue.get(LIB, '9').status, status, String(refusal));
    }
});

test('lost edit: an answer of another library counts for nothing', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    const s = await start(storage, {}, { library: OTHER });
    s.state.answers = { 9: GONE };
    // The backend changes the library between the check and the request.
    let asked = 0;
    Object.defineProperty(s.state, 'open', { get: () => (asked++ ? OTHER : LIB) });
    s.queue.setLibrary(LIB);
    s.lostEdits.show(LIB);
    await tick();
    assert.deepEqual([s.sent, s.dialogs], [['put 9'], []]);
    assert.equal(s.queue.get(LIB, '9').status, 'failed');
    assert.equal(storage.length, 1);
});

test('lost edit: two tracks are asked about one after the other', async () => {
    const storage = memoryStorage();
    plant(storage, '8', { items: [] }); // every cue deleted is an edit too
    plant(storage, '9', { title: undefined }); // kept by an older version
    const s = await start(storage, { 8: GONE, 9: GONE });
    assert.deepEqual(s.sent, ['put 8', 'put 9']);
    assert.equal(s.dialogs.length, 1);
    assert.match(s.dialogs[0].message, /^"Song 8" is/);
    await s.press(false);
    assert.equal(s.dialogs.length, 2);
    assert.match(s.dialogs[1].message, /^"track 9" is/);
    await s.press('discard');
    assert.equal(s.dialogs.length, 2);
    assert.deepEqual([...storage.data.keys()], [`${PREFIX}${LIB}|8`]);
});

test('lost edit: waits for another dialog and for the page', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    const s = await start(storage, {}, { library: OTHER });
    s.state.answers = { 9: GONE };
    s.state.open = LIB;
    const other = s.inTurn(() => s.confirm({ title: 'Other' }));
    s.queue.setLibrary(LIB);
    await tick();
    // Hidden page (its library is not shown yet): nothing is asked.
    assert.deepEqual(
        s.dialogs.map((d) => d.title),
        ['Other']
    );
    s.lostEdits.show(LIB);
    await tick();
    assert.equal(s.dialogs.length, 1);
    await s.press('x');
    assert.equal(await other, 'x');
    assert.equal(s.dialogs.length, 2);
});

test('lost edit: not asked when edited or the page left while another dialog was open', async () => {
    const changes = {
        edited: (s) => {
            s.state.answers = { 9: [503, 'library is loading'] };
            s.queue.edit(LIB, '9', []);
        },
        left: (s) => s.lostEdits.show(''),
    };
    for (const [name, change] of Object.entries(changes)) {
        const storage = memoryStorage();
        plant(storage, '9');
        const s = await start(storage, {}, { library: OTHER });
        s.state.answers = { 9: GONE };
        s.state.open = LIB;
        s.inTurn(() => s.confirm({ title: 'Other' }));
        s.queue.setLibrary(LIB);
        s.lostEdits.show(LIB);
        await tick();
        assert.equal(s.queue.get(LIB, '9').lost, true, name);
        change(s);
        await tick();
        await s.press(true);
        assert.equal(s.dialogs.length, 1, name);
        assert.equal(storage.length, 1, name);
    }
});

test('lost edit: nothing is removed when library or edit changed behind the question', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    const s = await start(storage, { 9: GONE });
    s.queue.setLibrary(OTHER);
    s.lostEdits.show(OTHER);
    await s.press('discard');
    assert.equal(storage.length, 1);
    assert.equal(s.queue.get(LIB, '9').lost, true);
    assert.equal(s.dialogs.length, 1);

    const edited = await start(storage, { 9: GONE });
    edited.state.answers = { 9: [503, 'library is loading'] };
    edited.queue.edit(LIB, '9', [], 'New Name');
    await tick();
    await edited.press('discard');
    const kept = JSON.parse(storage.getItem(`${PREFIX}${LIB}|9`));
    assert.deepEqual([kept.items, kept.title], [[], 'New Name']);
    assert.equal(edited.dialogs.length, 1);
});

test('lost edit: a second window has thrown it away already', async () => {
    const storage = memoryStorage();
    plant(storage, '9');
    const one = await start(storage, { 9: GONE });
    const two = await start(storage, { 9: GONE });
    await one.press('discard');
    await two.press('discard');
    assert.equal(storage.length, 0);
    assert.deepEqual(two.troubles, []);
});
