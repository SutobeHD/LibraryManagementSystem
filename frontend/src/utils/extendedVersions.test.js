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
    longerText,
    overviewRows,
    progressOf,
    visibleHits,
    withLibraryRows,
} from './extendedVersions.js';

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
    const joined = withLibraryRows(rows, [{ id: 7, BPM: 120 }, { ID: '8' }]);
    assert.deepEqual(
        joined.map((t) => [t.id ?? t.ID, t.extended.track.id]),
        [
            ['8', '8'],
            [7, '7'],
        ]
    );
    assert.deepEqual(withLibraryRows(rows, null), []);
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

test('errors: known ones get a sentence, others the fallback', () => {
    const err = (status, detail) => ({ response: { status, data: { detail } } });
    assert.match(extendedErrorText(err(503, 'suggestion_store_unavailable'), 'x'), /Restart/);
    assert.match(extendedErrorText(err(409, 'busy'), 'x'), /already running/);
    assert.match(extendedErrorText(err(404, 'Track not found'), 'x'), /no longer in the library/);
    assert.match(extendedErrorText(err(404, 'Hit not found'), 'x'), /no longer in the list/);
    assert.equal(extendedErrorText(err(500, 'boom'), 'x'), 'x');
    assert.equal(extendedErrorText(new Error('Network Error'), 'x'), 'x');
    assert.match(extBadgeTitle('high'), /high confidence/);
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
