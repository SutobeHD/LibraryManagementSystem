import assert from 'node:assert/strict';
import test from 'node:test';

import { flushBeforeClose, registerCloseFlush } from '../../utils/closeFlush.js';
import { addCue } from './cueModel.js';
import { createHistory } from './history.js';
import { createSaveQueue } from './saveQueue.js';

const LIB = 'live|C:/a/master.db';
const OTHER = 'xml|C:/a/rekordbox.xml';
const cue = (id, in_ms, over) => ({
    id,
    slot: -1,
    in_ms,
    out_ms: null,
    name: '',
    active_loop: false,
    rgb: null,
    readonly: false,
    raw: {},
    ...over,
});
const A = [cue('a', 1)];
const B = [cue('b', 2)];
const C = [cue('c', 3)];
const part = (items, over) => ({
    state: 'ok',
    source: 'app',
    items,
    base_token: 't0',
    current_token: 't0',
    base_changed: false,
    rev: 0,
    ...over,
});
const httpError = (status, detail) =>
    Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });

class Storage {
    data = new Map();
    get length() {
        return this.data.size;
    }
    key(i) {
        return [...this.data.keys()][i] ?? null;
    }
    getItem(k) {
        return this.data.get(k) ?? null;
    }
    setItem(k, v) {
        this.data.set(k, v);
    }
    removeItem(k) {
        this.data.delete(k);
    }
}

/** A clock that only moves when told to. */
function fakeClock() {
    let now = 0;
    const timers = new Map();
    let id = 0;
    return {
        now: () => now,
        setTimeout: (fn, ms) => {
            timers.set(++id, { fn, at: now + ms });
            return id;
        },
        clearTimeout: (t) => timers.delete(t),
        advance(ms) {
            now += ms;
            for (const [t, { fn, at }] of [...timers]) if (at <= now && timers.delete(t)) fn();
        },
    };
}

// Lets every settled promise run on.
const tick = async () => {
    for (let i = 0; i < 20; i++) await null;
};

/** Queue with a client whose calls wait for `answer` / `fail`. */
function setup({ storage = new Storage(), library = LIB, open = LIB } = {}) {
    const calls = [];
    const events = [];
    const ask = (name) => (trackId, body) =>
        new Promise((resolve, reject) => {
            calls.push({ name, trackId, body, resolve, reject });
        });
    const server = { open };
    const clock = fakeClock();
    const queue = createSaveQueue({
        client: {
            put: ask('put'),
            discard: ask('discard'),
            library: async () => {
                if (server.open instanceof Error) throw server.open;
                return server.open;
            },
        },
        storage,
        clock,
        retryMs: [2000, 4000],
        onReplaced: (_lib, id) => events.push(`replaced ${id}`),
        onTrouble: (e) => events.push(`${e.status} ${e.trackId}`),
    });
    queue.setLibrary(library);
    return {
        queue,
        calls,
        clock,
        storage,
        events,
        server,
        entry: (id = '1') => queue.get(LIB, id),
        async answer(result) {
            calls.at(-1).resolve(result);
            await tick();
        },
        async fail(error) {
            calls.at(-1).reject(error);
            await tick();
        },
    };
}

/** Same with track 1 read and one edit on its way. */
async function editing(options) {
    const s = setup(options);
    s.queue.adopt(LIB, '1', part(A, { source: 'rekordbox' }));
    s.queue.edit(LIB, '1', B);
    await tick();
    return s;
}

test('queue: an edit is stored first, sent at once and leaves the storage with the answer', async () => {
    const s = await editing();
    assert.equal(s.calls.length, 1);
    assert.deepEqual(s.calls[0].body, { rev: 0, base_token: 't0', items: B });
    assert.equal(s.entry().status, 'saving');
    assert.equal(s.storage.length, 1);
    await s.answer(part(B, { rev: 1 }));
    assert.equal(s.entry().status, 'idle');
    assert.equal(s.entry().dirty, false);
    assert.equal(s.entry().items, B);
    assert.equal(s.storage.length, 0);
    assert.deepEqual([...s.queue.marks(LIB)], [['1', 'edited']]);
});

test('queue: one request at a time, the newest list wins, on the rev of the answer', async () => {
    const s = await editing();
    s.queue.edit(LIB, '1', A);
    s.queue.edit(LIB, '1', C);
    s.queue.adopt(LIB, '2', part([], { source: 'rekordbox' }));
    s.queue.edit(LIB, '2', A);
    await tick();
    assert.equal(s.calls.length, 1);
    await s.answer(part(B, { rev: 1 }));
    // The answer of the first list does not take the newer one off the screen.
    assert.equal(s.entry().items, C);
    assert.equal(s.calls.length, 2);
    assert.deepEqual([s.calls[1].trackId, s.calls[1].body.rev, s.calls[1].body.items], ['1', 1, C]);
    await s.answer(part(C, { rev: 2 }));
    assert.deepEqual([s.calls[2].trackId, s.calls[2].body.rev], ['2', 0]);
    await s.answer(part(A, { rev: 1 }));
    // Every answer went to its own track.
    assert.equal(s.entry('1').rev, 2);
    assert.equal(s.entry('1').items, C);
    assert.equal(s.entry('2').items, A);
});

test('queue: back to the original is saved too, and the entry is Rekordbox again', async () => {
    const s = await editing();
    await s.answer(part(B, { rev: 1 }));
    s.queue.edit(LIB, '1', A);
    await tick();
    assert.deepEqual(s.calls[1].body, { rev: 1, base_token: 't0', items: A });
    await s.answer(part(A, { rev: 2, source: 'rekordbox' }));
    assert.equal(s.entry().part.source, 'rekordbox');
    assert.deepEqual([...s.queue.marks(LIB)], [['1', 'none']]);
});

test('undo to the start sends the original list, redo the edit again', async () => {
    const s = setup();
    const history = createHistory();
    s.queue.adopt(LIB, '1', part(A, { source: 'rekordbox' }));
    const { items } = addCue(A, { id: 'app-1', slot: 2, in_ms: 5, out_ms: null }, 100);
    history.push('1', s.entry().items);
    s.queue.edit(LIB, '1', items);
    await tick();
    await s.answer(part(items, { rev: 1 }));
    s.queue.edit(LIB, '1', history.undo('1', s.entry().items));
    await tick();
    assert.deepEqual(s.calls.at(-1).body.items, A);
    await s.answer(part(A, { rev: 2, source: 'rekordbox' }));
    assert.equal(s.entry().part.source, 'rekordbox');
    assert.deepEqual(history.can('1'), { undo: false, redo: true });
    s.queue.edit(LIB, '1', history.redo('1', s.entry().items));
    await tick();
    assert.deepEqual(s.calls.at(-1).body, { rev: 2, base_token: 't0', items });
    // The history was not taken for the answer of someone else.
    assert.deepEqual(s.events, []);
});

test('queue: 503, 401 and no answer try again after a pause, at once when the backend is back', async () => {
    const errors = [
        httpError(503, 'library is loading'),
        httpError(401),
        new Error('Network Error'),
    ];
    for (const error of errors) {
        const s = await editing();
        await s.fail(error);
        assert.equal(s.entry().status, 'failed');
        assert.ok(s.entry().message);
        assert.equal(s.storage.length, 1);
        s.clock.advance(1999);
        await tick();
        assert.equal(s.calls.length, 1);
        s.clock.advance(1);
        await tick();
        assert.equal(s.calls.length, 2);
        // The text stays while it tries by itself.
        assert.equal(s.entry().status, 'failed');
        await s.fail(error);
        s.clock.advance(3999);
        await tick();
        assert.equal(s.calls.length, 2);
        s.queue.kick();
        await tick();
        assert.equal(s.calls.length, 3);
        await s.answer(part(B, { rev: 1 }));
        assert.equal(s.entry().status, 'idle');
        assert.deepEqual(s.events, []);
    }
});

test('queue: 422 and 500 stop with the text of the server until Retry or the next edit', async () => {
    for (const status of [422, 500]) {
        const s = await editing();
        await s.fail(httpError(status, 'cue b: no'));
        assert.deepEqual([s.entry().status, s.entry().message], ['stuck', 'cue b: no']);
        s.clock.advance(1e6);
        await tick();
        assert.equal(s.calls.length, 1);
        assert.deepEqual(s.events, ['stuck 1']);
        assert.equal(s.storage.length, 1);
        s.queue.retry(LIB, '1');
        await tick();
        assert.equal(s.calls.length, 2);
        assert.equal(s.entry().status, 'saving');
        await s.fail(httpError(status, 'cue b: no'));
        s.queue.edit(LIB, '1', C);
        await tick();
        assert.deepEqual(s.calls[2].body.items, C);
    }
});

test('queue: an edit made while a gone track is checked again is not lost with it', async () => {
    const s = await editing();
    let release;
    s.server.open = new Promise((resolve) => (release = resolve));
    await s.fail(httpError(404, 'track not found'));
    s.queue.edit(LIB, '1', C);
    release(LIB);
    await tick();
    assert.equal(s.calls.length, 2);
    assert.equal(s.calls[1].body.items, C);
    assert.deepEqual([s.entry().items, s.entry().lost, s.events], [C, false, []]);
    assert.deepEqual(JSON.parse([...s.storage.data.values()][0]).items, C);
});

test('queue: a lost answer is recognised as our own edit', async () => {
    const s = await editing();
    await s.fail(new Error('timeout'));
    s.queue.edit(LIB, '1', C);
    await tick();
    const current = part(B, { rev: 1 });
    await s.fail(httpError(409, { reason: 'rev', message: 'elsewhere', current }));
    // No question to the user: the newer list goes out on the new rev.
    assert.equal(s.calls.length, 3);
    assert.deepEqual([s.calls[2].body.rev, s.calls[2].body.items], [1, C]);
    assert.deepEqual(s.events, []);
});

test('queue: rev conflict - keep mine, show the other, or leave it open', async () => {
    const conflicted = async () => {
        const s = await editing();
        const current = part(C, { rev: 5, base_token: 't5', current_token: 't6' });
        await s.fail(httpError(409, { reason: 'rev', message: 'elsewhere', current }));
        assert.equal(s.entry().status, 'conflict');
        assert.deepEqual(s.events, ['conflict 1']);
        return s;
    };
    const keep = await conflicted();
    keep.queue.resolve(LIB, '1', true);
    await tick();
    assert.deepEqual(keep.calls[1].body, { rev: 5, base_token: 't5', items: B });

    const other = await conflicted();
    other.queue.resolve(LIB, '1', false);
    await tick();
    assert.equal(other.calls.length, 1);
    assert.equal(other.entry().items, C);
    assert.equal(other.entry().dirty, false);
    assert.equal(other.storage.length, 0);
    assert.equal(other.events.at(-1), 'replaced 1');

    const open = await conflicted();
    open.queue.retry(LIB, '1');
    open.queue.edit(LIB, '1', A);
    open.clock.advance(1e6);
    await tick();
    assert.equal(open.calls.length, 1);
    assert.equal(open.entry().status, 'conflict');
    assert.equal(open.storage.length, 1);
    open.queue.resolve(LIB, '1', true);
    await tick();
    assert.deepEqual(open.calls[1].body.items, A);
});

test('queue: base_moved - mine on the new state with its read-only cues, or the new state', async () => {
    const theirs = cue('ro', 9, { readonly: true, slot: 9 });
    const current = part([theirs], {
        source: 'rekordbox',
        base_token: 't9',
        current_token: 't9',
    });
    const s = await editing();
    await s.fail(httpError(409, { reason: 'base_moved', message: 'moved', current }));
    s.queue.resolve(LIB, '1', true);
    await tick();
    assert.deepEqual(s.calls[1].body, { rev: 0, base_token: 't9', items: [...B, theirs] });

    const other = await editing();
    await other.fail(httpError(409, { reason: 'base_moved', message: 'moved', current }));
    other.queue.resolve(LIB, '1', false);
    assert.deepEqual(other.entry().items, [theirs]);
});

test('queue: source_error leaves nothing to choose', async () => {
    const s = await editing();
    const current = part([], { state: 'error' });
    await s.fail(httpError(409, { reason: 'source_error', message: 'not readable', current }));
    assert.deepEqual([s.entry().status, s.entry().message], ['stuck', 'not readable']);
    assert.equal(s.entry().conflict, null);
    assert.equal(s.storage.length, 1);
});

test('queue: changed in Rekordbox since a saved edit - keep, also with new read-only cues', async () => {
    const stored = part(B, { rev: 3, current_token: 't7', base_changed: true });
    const s = setup();
    s.queue.adopt(LIB, '1', stored);
    s.queue.offerNewBase(LIB, '1');
    s.queue.postpone(LIB, '1');
    assert.equal(s.entry().conflict, null);
    assert.equal(s.calls.length, 0);
    s.queue.offerNewBase(LIB, '1');
    s.queue.resolve(LIB, '1', true);
    await tick();
    assert.deepEqual(s.calls[0].body, { rev: 3, base_token: 't7', items: B });
    // The new state has a read-only cue that a stored edit hides.
    await s.fail(httpError(422, 'cue ro is read-only and is missing'));
    assert.deepEqual([s.calls[1].name, s.calls[1].body], ['discard', 3]);
    assert.equal(s.storage.length, 1);
    const theirs = cue('ro', 9, { readonly: true, slot: 9 });
    await s.answer(part([theirs], { source: 'rekordbox', rev: 4, base_token: 't7' }));
    assert.deepEqual(s.calls[2].body, { rev: 4, base_token: 't7', items: [...B, theirs] });
    await s.answer(part([...B, theirs], { rev: 5, base_token: 't7' }));
    assert.equal(s.entry().status, 'idle');

    const other = setup();
    other.queue.adopt(LIB, '1', stored);
    other.queue.offerNewBase(LIB, '1');
    other.queue.resolve(LIB, '1', false);
    await tick();
    assert.deepEqual([other.calls[0].name, other.calls[0].body], ['discard', 3]);
});

test('queue: discard, also after a lost answer and of an edit that cannot be read', async () => {
    const s = await editing();
    s.queue.discard(LIB, '1');
    await s.answer(part(B, { rev: 1 }));
    assert.deepEqual([s.calls[1].name, s.calls[1].body], ['discard', 1]);
    await s.answer(part(A, { rev: 2, source: 'rekordbox' }));
    assert.equal(s.entry().items.length, 1);
    assert.equal(s.entry().items[0].id, 'a');
    assert.equal(s.storage.length, 0);

    // Somebody changed it elsewhere: that state is shown, not thrown away.
    s.queue.discard(LIB, '1');
    await tick();
    const current = part(C, { rev: 7 });
    await s.fail(httpError(409, { reason: 'rev', message: 'elsewhere', current }));
    assert.equal(s.entry().items, C);
    assert.deepEqual(s.events, ['replaced 1', 'refused 1']);

    s.queue.discard(LIB, 'damaged', 12);
    await tick();
    assert.deepEqual([s.calls.at(-1).trackId, s.calls.at(-1).body], ['damaged', 12]);
});

test('queue: after a restart the kept edit is sent, and only to its own library', async () => {
    const before = await editing();
    before.queue.edit(LIB, '1', C);
    // The app ends here, without an answer.
    const { storage } = before;
    const wrong = setup({ storage, library: OTHER, open: OTHER });
    await tick();
    assert.equal(wrong.calls.length, 0);
    assert.equal(storage.length, 1);

    // The page still thinks LIB is open, the backend has already left it.
    const late = setup({ storage, library: LIB, open: OTHER });
    await tick();
    assert.equal(late.calls.length, 0);
    assert.equal(late.entry().status, 'failed');

    const again = setup({ storage });
    await tick();
    assert.deepEqual(again.calls[0].body, { rev: 0, base_token: 't0', items: C });
    // Read before it was saved: the kept list stays on screen.
    again.queue.adopt(LIB, '1', part(B, { rev: 1 }));
    assert.equal(again.entry().items[0].id, 'c');
    // The first list had arrived: known from the storage, no question.
    const current = part(B, { rev: 1 });
    await again.fail(httpError(409, { reason: 'rev', message: 'elsewhere', current }));
    assert.equal(again.calls[1].body.rev, 1);
    await again.answer(part(C, { rev: 2 }));
    assert.equal(storage.length, 0);
});

test('queue: also the first save and a discard wait while another library is open', async () => {
    const s = await editing({ open: OTHER });
    assert.equal(s.calls.length, 0);
    assert.deepEqual([s.entry().status, s.entry().dirty], ['failed', true]);
    assert.equal(s.entry().items, B);
    assert.equal(s.storage.length, 1);
    s.server.open = LIB;
    s.clock.advance(2000);
    await tick();
    assert.deepEqual(s.calls[0].body, { rev: 0, base_token: 't0', items: B });
    await s.answer(part(B, { rev: 1 }));
    assert.equal(s.storage.length, 0);

    s.server.open = OTHER;
    s.queue.discard(LIB, '1');
    await tick();
    assert.equal(s.calls.length, 1);
    assert.equal(s.storage.length, 1);
    s.server.open = LIB;
    s.queue.retry(LIB, '1');
    await tick();
    assert.deepEqual([s.calls[1].name, s.calls[1].body], ['discard', 1]);
    assert.deepEqual(s.events, []);
});

test('queue: a library that cannot be asked holds the edit back and tries again', async () => {
    const s = await editing({ open: httpError(500) });
    assert.equal(s.calls.length, 0);
    assert.equal(s.entry().status, 'failed');
    assert.equal(s.storage.length, 1);
    s.server.open = LIB;
    s.clock.advance(2000);
    await tick();
    assert.equal(s.calls.length, 1);
});

test('queue: an edit of a track that left the library stays until it is discarded', async () => {
    const s = await editing();
    await s.fail(httpError(404, 'track not found'));
    assert.equal(s.entry().status, 'stuck');
    assert.deepEqual(s.queue.lost(LIB), [s.entry()]);
    assert.equal(s.storage.length, 1);
    s.queue.discard(LIB, '1');
    await tick();
    await s.fail(httpError(404, 'track not found'));
    assert.equal(s.entry(), null);
    assert.equal(s.storage.length, 0);
    assert.deepEqual(s.events, ['stuck 1', 'replaced 1']);
});

test('queue: switching the library holds an edit back until its library is open again', async () => {
    const s = await editing();
    s.queue.setLibrary('');
    s.queue.setLibrary(OTHER);
    s.server.open = OTHER;
    await s.fail(httpError(404, 'track not found'));
    // Not judged by the answer of another library.
    assert.equal(s.entry().status, 'waiting');
    s.clock.advance(1e6);
    await tick();
    assert.equal(s.calls.length, 1);
    s.server.open = LIB;
    s.queue.setLibrary(LIB);
    await tick();
    assert.equal(s.calls.length, 2);
    assert.deepEqual(s.calls[1].body.items, B);
});

test('queue: a late GET does not take back what was saved', async () => {
    const s = await editing();
    await s.answer(part(B, { rev: 1 }));
    s.queue.adopt(LIB, '1', part(A, { rev: 0, source: 'rekordbox' }));
    assert.equal(s.entry().items, B);
    // A newer one is a change from elsewhere: shown, and Undo starts anew.
    s.queue.adopt(LIB, '1', part(C, { rev: 2 }));
    assert.equal(s.entry().items, C);
    assert.deepEqual(s.events, ['replaced 1']);
});

test('queue: a full or unreadable storage does not stop the save', async () => {
    const storage = new Storage();
    storage.setItem(`lms.trackEdits.pending|${LIB}|9`, '{broken');
    storage.setItem = () => {
        throw new Error('QuotaExceededError');
    };
    const s = await editing({ storage });
    assert.equal(s.calls.length, 1);
    await s.answer(part(B, { rev: 1 }));
    assert.equal(s.entry().status, 'idle');
});

test('closing: waits for unsaved edits, but never longer than the limit', async () => {
    const s = await editing();
    const stop = registerCloseFlush(() => s.queue.flush());
    let closed = false;
    const closing = flushBeforeClose(10_000).then(() => {
        closed = true;
    });
    await tick();
    assert.equal(closed, false);
    await s.answer(part(B, { rev: 1 }));
    await closing;

    // A pause between two tries is cut short; a second failure ends the wait.
    s.queue.edit(LIB, '1', C);
    await tick();
    await s.fail(new Error('down'));
    const again = flushBeforeClose(10_000);
    await tick();
    assert.equal(s.calls.length, 3);
    await s.fail(new Error('down'));
    await again;

    s.queue.kick();
    await tick();
    const start = Date.now();
    await flushBeforeClose(30); // the backend never answers
    assert.ok(Date.now() - start < 2000);
    stop();
    await flushBeforeClose(10_000);
});
