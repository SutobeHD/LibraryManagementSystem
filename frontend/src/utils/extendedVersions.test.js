// node:test — `node --test frontend/src/utils/extendedVersions.test.js`
import assert from 'node:assert/strict';
import test from 'node:test';

import {
    bestHit,
    extBadgeTitle,
    extendedErrorText,
    fetchAllItems,
    jobSummary,
    lengthText,
    libraryRowsOf,
    longerText,
    overviewRows,
    progressOf,
    visibleHits,
} from './extendedVersions.js';
import { keepOverrides, withOverride } from './rowOverrides.js';

const hit = (id, band, extra = {}) => ({
    source: 'library',
    source_id: id,
    band,
    decision: null,
    ...extra,
});
const item = (id, artist, title, hits) => ({ track: { id, artist, title }, hits });

test('lengths: minutes, hours, and a dash without one', () => {
    assert.equal(lengthText(185), '3:05');
    assert.equal(lengthText(3725), '1:02:05');
    assert.equal(lengthText(59.6), '1:00');
    for (const none of [0, null, undefined, NaN, -3]) assert.equal(lengthText(none), '—');
    assert.equal(longerText(130), '+2:10');
    assert.equal(longerText(0), '');
});

test('low and dismissed hits show only when asked for', () => {
    const hits = [hit('1', 'high'), hit('2', 'low'), hit('3', 'high', { decision: 'dismissed' })];
    const shown = (opts) => visibleHits(hits, opts).map((h) => h.source_id);
    assert.deepEqual(shown(), ['1']);
    assert.deepEqual(shown({ showLow: true }), ['1', '2']);
    assert.deepEqual(shown({ showDismissed: true }), ['1', '3']);
    assert.deepEqual(visibleHits(undefined), []);
    const confirmed = hit('4', 'low', { decision: 'accepted' });
    assert.deepEqual(visibleHits([confirmed]), [confirmed]);
});

test('the best hit: the wanted one, else the surest, a dismissed one last', () => {
    const medium = hit('m', 'medium');
    const high = hit('h', 'high');
    const second = hit('h2', 'high');
    const gone = hit('g', 'high', { decision: 'dismissed' });
    const wanted = hit('w', 'low', { decision: 'accepted' });
    assert.equal(bestHit([medium, high, second]), high);
    assert.equal(bestHit([medium, gone]), medium);
    assert.equal(bestHit([high, wanted]), wanted);
    assert.equal(bestHit([wanted, high]), wanted);
    assert.equal(bestHit([gone]), gone);
    assert.equal(bestHit([]), null);
});

test('overview: surest first, counts before the band and text filters', () => {
    const items = [
        item('1', 'Zed', 'Alpha', [hit('a', 'medium')]),
        item('2', 'Mono Lake', 'Tide', [hit('b', 'high')]),
        item('3', 'Ada North', 'Rain', [hit('c', 'high')]),
        item('4', 'Low One', 'Fog', [hit('d', 'low')]),
        item('5', 'Gone', 'Dust', [hit('e', 'high', { decision: 'dismissed' })]),
    ];
    const ids = (opts) => overviewRows(items, opts).rows.map((r) => r.track.id);
    assert.deepEqual(ids(), ['3', '2', '1']);
    assert.deepEqual(overviewRows(items).counts, { high: 2, medium: 1, low: 0 });
    assert.deepEqual(ids({ band: 'medium' }), ['1']);
    assert.deepEqual(overviewRows(items, { band: 'medium' }).counts.high, 2);
    assert.deepEqual(ids({ text: ' mono ' }), ['2']);
    assert.deepEqual(ids({ showLow: true }), ['3', '2', '1', '4']);
    assert.deepEqual(ids({ showDismissed: true }), ['3', '5', '2', '1']);
    const confirmed = [item('6', 'Low Two', 'Mist', [hit('f', 'low', { decision: 'accepted' })])];
    assert.equal(overviewRows(confirmed).rows.length, 1);
    assert.equal(overviewRows(confirmed).counts.low, 1);
});

test('overview: an empty or missing list gives no rows', () => {
    const none = { rows: [], counts: { high: 0, medium: 0, low: 0 } };
    assert.deepEqual(overviewRows([]), none);
    assert.deepEqual(overviewRows(undefined), none);
});

test('library rows keep the order and drop a track the library lost', () => {
    const { rows } = overviewRows([
        item('7', 'B', 'x', [hit('a', 'high')]),
        item('8', 'A', 'y', [hit('b', 'high')]),
        item('9', 'C', 'z', [hit('c', 'high')]),
    ]);
    const library = [{ id: 7, BPM: 120 }, { ID: '8' }];
    assert.deepEqual(libraryRowsOf(rows, library), [library[1], library[0]]);
    assert.deepEqual(libraryRowsOf(rows, null), []);
});

test('a saved edit of a row stays when the filter or the list changes', () => {
    const items = [
        item('1', 'Mono Lake', 'Tide', [hit('a', 'high')]),
        item('2', 'Mono Lake', 'Rain', [hit('b', 'medium')]),
    ];
    const library = [
        { id: '1', BPM: 140 },
        { id: '2', BPM: 120 },
    ];
    const shown = (list, opts) => libraryRowsOf(overviewRows(list, opts).rows, library);
    const edits = withOverride(new Map(), shown(items)[0], { BPM: 128 });
    for (const rows of [
        shown(items, { text: 'tide' }),
        shown(items, { band: 'high' }),
        shown(structuredClone(items)), // read again while a search runs
    ]) {
        assert.equal(keepOverrides(edits, rows).get('1')?.merged.BPM, 128);
    }
});

test('progress and summary of a search', () => {
    const job = { state: 'running', total: 40, done: 10, calls: 12, found_tracks: 1, note: '' };
    assert.deepEqual(progressOf(job), { pct: 25, text: '10 / 40' });
    assert.deepEqual(progressOf({ ...job, total: 0, done: 0 }), { pct: 0, text: '0 / 0' });
    assert.equal(progressOf(job, true).text, 'Stopping…');
    assert.equal(jobSummary(job), '');
    assert.equal(jobSummary(null), '');
    assert.equal(
        jobSummary({ ...job, state: 'done', note: 'Log in first.' }),
        'Done: 12 SoundCloud searches, 1 track with a hit. Log in first.'
    );
    assert.match(jobSummary({ ...job, state: 'stopped' }), /^Stopped at 10 \/ 40: /);
    assert.match(jobSummary({ ...job, state: 'failed' }), /broke off/);
});

test('summary: a search without an answer is not a clean "nothing found"', () => {
    const job = {
        state: 'done',
        total: 1,
        done: 1,
        calls: 1,
        failed: 1,
        not_searched: 0,
        found_tracks: 0,
        soundcloud: 'ok',
        note: '',
    };
    const text = (extra) => jobSummary({ ...job, ...extra });
    assert.match(text(), /hit\. SoundCloud did not answer for this track, try again later\.$/);
    assert.match(text({ total: 40, failed: 2 }), /did not answer for 2 tracks/);
    assert.match(
        text({ total: 400, failed: 1, soundcloud: 'call_limit', note: 'Limit.', not_searched: 90 }),
        /hit\. Limit\. SoundCloud did not answer for 1 track, try again later\.$/
    );
    // The note says it already.
    assert.match(
        text({ total: 40, failed: 3, soundcloud: 'unreachable', note: 'No answer.' }),
        /hit\. No answer\.$/
    );
    const thin = { calls: 0, failed: 0, not_searched: 1 };
    assert.match(text(thin), /hit\. The tags of this track are too thin to search for\.$/);
    assert.match(text({ ...thin, total: 40 }), /The tags of 1 track are too thin/);
    assert.match(text({ failed: 0 }), /hit\.$/);
});

test('errors: known ones get a sentence, others the fallback', () => {
    const err = (status, detail) => ({ response: { status, data: { detail } } });
    assert.match(extendedErrorText(err(503, 'suggestion_store_unavailable'), 'x'), /Restart/);
    assert.match(extendedErrorText(err(409, 'busy'), 'x'), /already running/);
    assert.match(extendedErrorText(err(404, 'Track not found'), 'x'), /no longer in the library/);
    assert.match(extendedErrorText(err(404, 'Hit not found'), 'x'), /no longer in the list/);
    assert.equal(extendedErrorText(err(500, 'boom'), 'x'), 'x');
    assert.equal(extendedErrorText(new Error('Network Error'), 'x'), 'x');
    assert.match(extBadgeTitle('high'), /high confidence/);
    assert.match(extBadgeTitle('confirmed'), /confirmed by you/);
});

test('all pages are read, a track that moved between two pages is listed once', async () => {
    const all = ['1', '2', '3', '4', '5'].map((id) => item(id, 'A', id, []));
    const asked = [];
    const page = async ({ offset, limit }) => {
        asked.push(offset);
        const from = offset ? offset - 1 : 0; // the second page starts one track early
        return { total: 5, calibrated: false, items: all.slice(from, from + limit) };
    };
    const list = await fetchAllItems(page, 3);
    assert.deepEqual(asked, [0, 3]);
    assert.deepEqual(
        list.items.map((i) => i.track.id),
        ['1', '2', '3', '4', '5']
    );
    assert.equal(list.calibrated, false);
    // A list that shrank meanwhile must not loop.
    const shrunk = await fetchAllItems(
        async ({ offset }) => ({ total: 9, items: offset ? [] : all.slice(0, 3) }),
        3
    );
    assert.equal(shrunk.items.length, 3);
});
