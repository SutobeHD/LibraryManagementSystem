/**
 * rankingSession: a refused save keeps the ranking view on its track, a My Tag failure
 * does not, and the counter stays within the queue.
 * node --test frontend/src/utils/rankingSession.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    spaceAction,
    changedFields,
    changedMyTags,
    createLeaveGuard,
    createSaveGate,
    emptyQueueText,
    followRow,
    formOf,
    hasUnsavedEdits,
    queueProgress,
    rankingQueue,
    rankingScreen,
    saveRankedTrack,
} from './rankingSession.js';
import { refreshTrack } from './trackRefresh.js';

const FIELDS = { Rating: 4, ColorID: 3, Comment: 'Raw', Genre: 'Techno' };
const refused = (status, detail) =>
    Object.assign(new Error(`Request failed with status code ${status}`), {
        response: { status, data: { detail } },
    });

const timeout = () => Object.assign(new Error('timeout'), { code: 'ECONNABORTED' });

/** post() that records its calls; `answers` maps a URL to a body or an Error. */
function fakePost(answers = {}) {
    const calls = [];
    const post = async (url, body) => {
        calls.push([url, body]);
        const answer = answers[url] ?? { status: 'success', file_tags: 'written' };
        if (answer instanceof Error) throw answer;
        return { data: answer };
    };
    return { post, calls };
}

test('a saved track advances without a warning', async () => {
    const { post, calls } = fakePost();
    const out = await saveRankedTrack(post, { track: { ID: 'a/1' }, fields: FIELDS });
    assert.deepEqual(out, { advance: true, error: null, warning: null });
    assert.deepEqual(calls, [['/api/track/a%2F1', FIELDS]]);
});

test('only what the user changed is sent, the rating in rekordbox units', async () => {
    const track = { ID: '1', Rating: 3, ratingStep: 51, Comment: 'old', Genre: null };
    const { post, calls } = fakePost();
    const form = { ...formOf(track), Rating: 4 };
    assert.deepEqual(changedFields(track, form), { Rating: 4 });
    await saveRankedTrack(post, { track, fields: changedFields(track, form) });
    assert.deepEqual(calls, [['/api/track/1', { Rating: 204 }]]);
    assert.deepEqual(changedFields(track, { ...form, Comment: '' }), { Rating: 4, Comment: '' });
});

test('after a save that may have landed, going back to the old value is sent too', () => {
    const track = { ID: '1', Rating: 3, Comment: 'old' };
    assert.deepEqual(changedFields(track, formOf(track)), {});
    assert.deepEqual(changedFields(track, formOf(track), ['Rating']), { Rating: 3 });
});

test('a save without changes sends nothing, or only the My Tags', async () => {
    const { post, calls } = fakePost({ '/api/track/1/mytags': refused(500, 'No') });
    const none = await saveRankedTrack(post, { track: { ID: '1' }, fields: {} });
    assert.deepEqual(none, { advance: true, error: null, warning: null });
    assert.equal(calls.length, 0);
    const out = await saveRankedTrack(post, { track: { ID: '1' }, fields: {}, myTagIds: ['7'] });
    assert.deepEqual(
        calls.map(([url]) => url),
        ['/api/track/1/mytags']
    );
    assert.equal(out.warning, 'My Tags were not saved: No');
});

test('a batch comment on the open track survives the next save', () => {
    const before = { ID: '1', Rating: 2, Comment: 'old', Genre: 'Techno', path: 'C:/a.mp3' };
    const after = refreshTrack(before, [{ id: '1', Comment: 'batch' }]);
    const follow = (form) =>
        Object.fromEntries(
            Object.entries(form).map(([key, v]) => [key, followRow(key, v, before, after)])
        );
    // Genre edited but not saved, comment untouched: the save must not write 'old' back.
    const form = follow({ ...formOf(before), Genre: 'House' });
    assert.deepEqual(form, { Rating: 2, ColorID: 0, Comment: 'batch', Genre: 'House' });
    assert.deepEqual(changedFields(after, form), { Genre: 'House' });
    // An own unsaved comment stays and is what the save writes.
    const own = follow({ ...formOf(before), Comment: 'mine' });
    assert.deepEqual(changedFields(after, own), { Comment: 'mine' });
});

test('a refused save stays, names the reason and does not try the My Tags', async () => {
    const reason = 'Rekordbox is running. Close it before editing tracks.';
    const { post, calls } = fakePost({ '/api/track/1': refused(409, reason) });
    const out = await saveRankedTrack(post, {
        track: { ID: '1' },
        fields: FIELDS,
        myTagIds: ['7'],
    });
    assert.deepEqual(out, { advance: false, error: `Not saved: ${reason}`, warning: null });
    assert.equal(calls.length, 1);
});

test('every kind of failed save names a reason in words', async () => {
    const cases = [
        [
            refused(422, [{ msg: 'Input should be a valid integer' }]),
            'Not saved: Input should be a valid integer',
        ],
        [refused(500, undefined), 'Not saved: Request failed with status code 500'],
        // The backend may still finish this write: no claim that it was not saved.
        [
            timeout(),
            'The app did not answer in time; the track may or may not be saved. Save again to be sure.',
        ],
        [new Error('Network Error'), 'Not saved: The app backend cannot be reached.'],
    ];
    for (const [error, expected] of cases) {
        const { post } = fakePost({ '/api/track/1': error });
        const out = await saveRankedTrack(post, { track: { ID: '1' }, fields: FIELDS });
        assert.equal(out.advance, false);
        assert.equal(out.error, expected);
    }
    const { post, calls } = fakePost();
    const noId = await saveRankedTrack(post, { track: {}, fields: FIELDS });
    assert.equal(noId.advance, false);
    assert.equal(calls.length, 0);
});

test('a My Tag failure advances but does not claim everything was saved', async () => {
    const { post } = fakePost({ '/api/track/1/mytags': refused(500, 'Could not update MyTags') });
    const out = await saveRankedTrack(post, {
        track: { ID: '1' },
        fields: FIELDS,
        myTagIds: ['7'],
    });
    assert.equal(out.advance, true);
    assert.equal(
        out.warning,
        'Saved: rating, color, comment, genre. My Tags were not saved: Could not update MyTags'
    );
    const one = await saveRankedTrack(post, {
        track: { ID: '1' },
        fields: { Rating: 4 },
        myTagIds: ['7'],
    });
    assert.match(one.warning, /^Saved: rating\. My Tags/, 'only what was sent is named');
});

test('My Tags that timed out are reported as unknown', async () => {
    const { post } = fakePost({ '/api/track/1/mytags': timeout() });
    const out = await saveRankedTrack(post, {
        track: { ID: '1' },
        fields: FIELDS,
        myTagIds: ['7'],
    });
    assert.equal(out.advance, true);
    assert.match(out.warning, /My Tags may or may not be saved\.$/);
});

test('a running save blocks the next one and is waited for before a new queue', async () => {
    const gate = createSaveGate();
    await gate.idle(); // nothing running: resolves
    const order = [];
    let land;
    const save = gate.run(() => new Promise((resolve) => (land = resolve)));
    assert.equal(gate.busy(), true);
    const fetched = gate.idle().then(() => order.push('fetch', gate.busy()));
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(order, []);
    order.push('saved');
    land('done');
    assert.equal(await save, 'done');
    await fetched;
    assert.deepEqual(order, ['saved', 'fetch', false]);
    await assert.rejects(gate.run(() => Promise.reject(new Error('x'))));
    assert.equal(gate.busy(), false);
});

test('file tags that were not written are a warning, a skipped write-back is not', async () => {
    for (const [fileTags, warned] of [
        ['failed', true],
        ['error', true],
        ['skipped', false],
        ['written', false],
    ]) {
        const { post } = fakePost({ '/api/track/1': { status: 'success', file_tags: fileTags } });
        const out = await saveRankedTrack(post, { track: { ID: '1' }, fields: FIELDS });
        assert.equal(out.advance, true);
        assert.equal(out.warning !== null, warned, fileTags);
    }
});

test('My Tags are sent only when they were read and changed', () => {
    assert.equal(changedMyTags(null, null), null);
    assert.equal(changedMyTags(['1', '2'], ['2', '1']), null);
    assert.deepEqual(changedMyTags(['1'], ['1', '2']), ['1', '2']);
    assert.deepEqual(changedMyTags(['1'], []), []);
});

test('edits count as unsaved only while they differ from the loaded track', () => {
    const track = { ID: '7', ...FIELDS };
    const form = formOf(track);
    assert.equal(hasUnsavedEdits(track, form, ['1'], ['1']), false);
    const edits = { Rating: 5, ColorID: 0, Comment: '', Genre: 'House' };
    for (const [key, value] of Object.entries(edits)) {
        assert.equal(hasUnsavedEdits(track, { ...form, [key]: value }, ['1'], ['1']), true, key);
        assert.equal(hasUnsavedEdits(track, { ...form, [key]: form[key] }, ['1'], ['1']), false);
    }
    const bare = { ID: '8', Rating: null, Comment: null };
    assert.equal(hasUnsavedEdits(bare, formOf(bare), null, null), false, 'empty columns');
    assert.equal(hasUnsavedEdits(null, form, null, null), false, 'no track shown');
});

test('My Tags count as unsaved when changed, not while they load', () => {
    const track = { ID: '7', ...FIELDS };
    const form = formOf(track);
    assert.equal(hasUnsavedEdits(track, form, ['1'], ['1', '2']), true);
    assert.equal(hasUnsavedEdits(track, form, ['1'], []), true);
    assert.equal(hasUnsavedEdits(track, form, ['1', '2'], ['2', '1']), false);
    assert.equal(hasUnsavedEdits(track, form, null, null), false);
    assert.equal(hasUnsavedEdits(track, { ...form, Rating: 1 }, null, null), true);
});

test('leaving asks once, and only for unsaved edits', async () => {
    const answers = [];
    const guard = createLeaveGuard(() => new Promise((resolve) => answers.push(resolve)));
    const steps = [];

    guard.leave(false, () => steps.push('clean'));
    assert.deepEqual([steps, answers.length], [['clean'], 0]);

    const kept = guard.leave(true, () => steps.push('kept'));
    assert.equal(guard.asking(), true);
    await guard.leave(true, () => steps.push('second press'));
    await guard.leave(false, () => steps.push('second press'));
    assert.equal(answers.length, 1);
    answers[0](false);
    await kept;
    assert.deepEqual([steps, guard.asking()], [['clean'], false]);

    const dropped = guard.leave(true, () => steps.push('discarded'));
    answers[1](true);
    await dropped;
    assert.deepEqual([steps, guard.asking()], [['clean', 'discarded'], false]);
});

test('an XML row is ranked in stars and written back on the XML scale', async () => {
    const rows = [0, 51, 255, 3].map((Rating, i) => ({ id: String(i), Rating }));
    const queue = rankingQueue(rows, 'all');
    assert.deepEqual(
        queue.map((t) => [t.ID, t.Rating]),
        [
            ['0', 0],
            ['1', 1],
            ['2', 5],
            ['3', 3],
        ]
    );
    const { post, calls } = fakePost();
    await saveRankedTrack(post, { track: queue[1], fields: FIELDS });
    assert.deepEqual(calls, [['/api/track/1', { ...FIELDS, Rating: 204 }]]);
});

test('a color of an XML row is a number, like the ids of the color buttons', () => {
    const rows = ['2', undefined, null, ''].map((ColorID, i) => ({ id: String(i), ColorID }));
    assert.deepEqual(
        rankingQueue(rows, 'all').map((t) => t.ColorID),
        [2, 0, 0, 0]
    );
});

test('counter and bar stay inside the queue', () => {
    assert.deepEqual(queueProgress(0, 0), { label: '0 tracks', percent: 0 });
    assert.deepEqual(queueProgress(0, 4), { label: 'Track 1 / 4', percent: 25 });
    assert.deepEqual(queueProgress(3, 4), { label: 'Track 4 / 4', percent: 100 });
    assert.deepEqual(queueProgress(4, 4), { label: 'Track 4 / 4', percent: 100 });
});

test('screen for each state of the source', () => {
    assert.equal(rankingScreen('loading', 0, 0), 'loading');
    assert.equal(rankingScreen('failed', 0, 0), 'failed');
    assert.equal(rankingScreen('ready', 0, 0), 'empty');
    assert.equal(rankingScreen('ready', 0, 1), 'track');
    assert.equal(rankingScreen('ready', 1, 1), 'finished');
});

test('ranking filter and the reason for an empty queue', () => {
    const tracks = [
        { ID: '1', Rating: 0, Comment: 'Raw' },
        { ID: '2', Rating: 3, Comment: '  ' },
        { ID: '3', Rating: 3 },
    ];
    const ids = (mode) => rankingQueue(tracks, mode).map((t) => t.ID);
    assert.deepEqual(ids('all'), ['1', '2', '3']);
    assert.deepEqual(ids('unrated'), ['1']);
    assert.deepEqual(ids('untagged'), ['2', '3']);
    assert.equal(emptyQueueText(0, 'unrated'), 'This source has no tracks.');
    assert.match(emptyQueueText(3, 'unrated'), /^All 3 tracks are already rated\./);
    assert.match(emptyQueueText(1, 'untagged'), /^Its only track is already commented\./);
});

test('space saves only in the visible Ranking view', () => {
    const shown = { active: true, hasTrack: true, repeat: false };
    assert.equal(spaceAction(shown), 'save');
    assert.equal(spaceAction({ ...shown, repeat: true }), 'swallow');
    assert.equal(spaceAction({ ...shown, active: false }), 'ignore');
    assert.equal(spaceAction({ ...shown, hasTrack: false }), 'ignore');
});
