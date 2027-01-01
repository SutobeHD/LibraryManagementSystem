import assert from 'node:assert/strict';
import test from 'node:test';

import { createEarlierEdits } from './earlierEdits.js';
import { leftBehind } from './editorModel.js';
import { createTurns } from './lostEdits.js';

const LIB = 'live|C:/a/master.db';
const cue = (id, slot, in_ms, over) => ({
    id,
    slot,
    in_ms,
    out_ms: null,
    name: '',
    active_loop: false,
    rgb: null,
    readonly: false,
    raw: {},
    ...over,
});
const OLD = { content_id: 9, path: 'C:/a.mp3', in_library: false, parts: [{ part: 'cues' }] };

/** A page with one open track; `answers` are the clicks in the dialog. */
function setup({ answers = [true], theirs = [cue('x', 0, 5000, { name: 'Drop' })], fail } = {}) {
    const log = { asked: 0, told: [], fetched: [], changes: 0 };
    const page = {
        library: LIB,
        trackId: '1',
        path: 'c:/A.mp3',
        durationS: 100,
        rows: [OLD],
        free: true,
        items: [cue('rb-1', 1, 1000)],
        change(edit) {
            const { items } = edit(page.items);
            if (items !== page.items) log.changes += 1;
            page.items = items;
            return true;
        },
    };
    const inTurn = createTurns();
    const edits = createEarlierEdits({
        fetchCues: async (id) => {
            log.fetched.push(id);
            log.duringFetch?.();
            if (fail) throw new Error('away');
            return { items: theirs };
        },
        confirm: async (options) => {
            log.asked += 1;
            log.options = options;
            return answers.shift();
        },
        inTurn,
        tell: { info: (text) => log.told.push(text), error: (text) => log.told.push(`! ${text}`) },
    });
    return { log, page, edits, inTurn, offer: () => edits.offer(() => page) };
}

test('earlier edits: Take over puts them in with one change', async () => {
    const theirs = [cue('x', 0, 5000, { name: 'Drop' }), cue('y', 1, 200000)];
    const { log, page, edits, offer } = setup({ theirs });
    let seen = 0;
    edits.subscribe(() => (seen += 1));
    assert.equal(edits.taken(LIB), edits.taken('other'), 'one empty Map');
    await offer();
    assert.deepEqual([log.asked, log.fetched, log.changes, seen], [1, [9], 1, 1]);
    assert.deepEqual(
        page.items.map((c) => [c.slot, c.in_ms, c.name]),
        [[0, 5000, 'Drop']]
    );
    assert.match(page.items[0].id, /^app-/);
    assert.deepEqual(log.told, ['1 cue taken over, 1 left out: they do not fit this track']);
    assert.deepEqual([...edits.taken(LIB)], [['9', ['1']]]);
    assert.equal(edits.taken('other').size, 0);
    page.free = false; // it has edits now
    await offer();
    assert.equal(log.asked, 1);
});

test('earlier edits: the focus is on Not now, the question comes unasked', async () => {
    const { log, offer } = setup({ answers: [false] });
    await offer();
    assert.equal(log.options.defaultButton, 'cancel');
});

test('earlier edits: offered again after Undo or Discard, until Not now', async () => {
    const { log, page, edits, offer } = setup({ answers: [true, true, false] });
    const before = page.items;
    const leftNow = () =>
        leftBehind([OLD], edits.taken(LIB), new Map(page.free ? [] : [['1', {}]]));
    for (const times of [1, 2]) {
        await offer();
        page.free = false;
        await offer();
        assert.deepEqual([log.asked, log.changes], [times, times]);
        assert.deepEqual(leftNow(), []);
        Object.assign(page, { items: before, free: true });
        assert.deepEqual(leftNow(), [OLD]);
    }
    await offer();
    await offer();
    assert.deepEqual([log.asked, log.changes], [3, 2]);
});

test('earlier edits: the same cues as here make no edit', async () => {
    const { log, page, edits, offer } = setup({ theirs: [cue('x', 1, 1000)] });
    await offer();
    await offer();
    assert.deepEqual([log.asked, log.changes, edits.taken(LIB).size], [1, 0, 0]);
    assert.equal(page.items[0].id, 'rb-1');
    assert.deepEqual(log.told, ['The earlier cues are the ones this track has already']);
});

test('earlier edits: Not now holds, twice at once asks once', async () => {
    const { log, page, edits, offer } = setup({ answers: [false, true] });
    await Promise.all([offer(), offer()]);
    await offer();
    assert.deepEqual([log.asked, log.fetched.length, log.changes], [1, 0, 0]);
    assert.equal(edits.taken(LIB).size, 0);
    page.trackId = '2';
    await offer();
    assert.deepEqual([log.asked, log.changes], [2, 1], 'another track of the same file');
});

test('earlier edits: nothing is asked for a track with edits or without an old entry', async () => {
    const { log, page, offer } = setup();
    page.free = false;
    await offer();
    Object.assign(page, { free: true, path: 'C:/b.mp3' });
    await offer();
    assert.equal(log.asked, 0);
});

test('earlier edits: another track or an edit in between, and the question comes later', async () => {
    const { log, page, inTurn, offer } = setup({ answers: [true, true] });
    let close;
    inTurn(() => new Promise((done) => (close = done)));
    const waiting = offer();
    page.trackId = '2';
    await Promise.resolve();
    close();
    await waiting;
    assert.equal(log.asked, 0);

    page.trackId = '1';
    log.duringFetch = () => (page.free = false);
    await offer();
    assert.deepEqual([log.asked, log.changes, log.told], [1, 0, []]);
    page.free = true;
    log.duringFetch = null;
    await offer();
    assert.deepEqual([log.asked, log.changes], [2, 1]);
});

test('earlier edits: not readable, or none fits', async () => {
    const away = setup({ fail: true, answers: [true, false] });
    await away.offer();
    assert.deepEqual(away.log.told, ['! The earlier cue edits could not be read']);
    await away.offer();
    assert.deepEqual([away.log.asked, away.log.changes], [2, 0]);

    const none = setup({ theirs: [cue('x', 0, 200000)] });
    await none.offer();
    assert.equal(none.log.changes, 0);
    assert.deepEqual(none.log.told, ['None of the earlier cues fits this track']);
    assert.equal(none.edits.taken(LIB).size, 0);
});

test('earlier edits: all cues removed there, so they go here too', async () => {
    const locked = cue('rb-2', 9, 2000, { readonly: true });
    for (const theirs of [[], [cue('x', 9, 5000, { readonly: true })]]) {
        const { log, page, edits, offer } = setup({ theirs });
        page.items.push(locked);
        await offer();
        assert.deepEqual([page.items, log.changes], [[locked], 1]);
        assert.deepEqual(log.told, ['The earlier edit had no cues: all cues removed']);
        assert.deepEqual([...edits.taken(LIB).keys()], ['9']);
    }
    const bare = setup({ theirs: [] });
    bare.page.items = [];
    await bare.offer();
    assert.equal(bare.log.changes, 0);
    assert.deepEqual(bare.log.told, [
        'The earlier edit had no cues, and this track has none either',
    ]);
    assert.equal(bare.edits.taken(LIB).size, 0);
});
