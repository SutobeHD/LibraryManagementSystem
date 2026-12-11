/**
 * fetchRowPages: the quality view's "Show more" grew one request's `limit` past the
 * route's PAGE_MAX = 2000 and got 422 from 2100 rows on (review PR #139).
 * node --test frontend/src/api/qualityPages.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { fetchRowPages } from './qualityPages.js';

const PAGE_MAX = 2000;

// The route: one sorted list, 422 for a limit outside 1..PAGE_MAX.
function fakeRoute(total, { reorderAfterFirst = false } = {}) {
    const calls = [];
    let ids = Array.from({ length: total }, (_, i) => `t${i}`);
    const fetchPage = async ({ offset, limit }) => {
        calls.push({ offset, limit });
        if (limit < 1 || limit > PAGE_MAX) throw new Error(`422 limit=${limit}`);
        const rows = ids.slice(offset, offset + limit).map((id) => ({ id }));
        // A scan re-sorts the list between two requests: the first page's last row
        // moves one place down, onto the next page.
        if (reorderAfterFirst && calls.length === 1) {
            const end = offset + limit;
            ids = [...ids.slice(0, end - 1), ids[end], ids[end - 1], ...ids.slice(end + 1)];
        }
        return { summary: { files: total }, total, rows };
    };
    return { fetchPage, calls };
}

test('a list longer than one page is fetched by offset, never above PAGE_MAX', async () => {
    const { fetchPage, calls } = fakeRoute(4930);
    const got = await fetchRowPages(fetchPage, 4800, PAGE_MAX);
    assert.equal(got.rows.length, 4800);
    assert.equal(new Set(got.rows.map((r) => r.id)).size, 4800);
    assert.equal(got.total, 4930);
    assert.equal(got.offset, 0);
    assert.deepEqual(calls, [
        { offset: 0, limit: 2000 },
        { offset: 2000, limit: 2000 },
        { offset: 4000, limit: 800 },
    ]);
});

test('stops at the end of the list', async () => {
    const { fetchPage, calls } = fakeRoute(2100);
    const got = await fetchRowPages(fetchPage, 2400, PAGE_MAX);
    assert.equal(got.rows.length, 2100);
    assert.deepEqual(calls, [
        { offset: 0, limit: 2000 },
        { offset: 2000, limit: 400 },
    ]);
});

test('a short list is one request', async () => {
    const { fetchPage, calls } = fakeRoute(43);
    const got = await fetchRowPages(fetchPage, 300, PAGE_MAX);
    assert.equal(got.rows.length, 43);
    assert.equal(calls.length, 1);
});

test('an empty list is one request', async () => {
    const { fetchPage, calls } = fakeRoute(0);
    const got = await fetchRowPages(fetchPage, 300, PAGE_MAX);
    assert.deepEqual(got.rows, []);
    assert.deepEqual(calls, [{ offset: 0, limit: 300 }]);
});

test('a row that moved onto the next page between two requests is shown once', async () => {
    const { fetchPage } = fakeRoute(2500, { reorderAfterFirst: true });
    const got = await fetchRowPages(fetchPage, 2500, PAGE_MAX);
    const ids = got.rows.map((r) => r.id);
    assert.equal(new Set(ids).size, ids.length);
});

test('a failing page rejects the whole fetch', async () => {
    const fetchPage = async ({ offset }) => {
        if (offset > 0) throw new Error('network');
        return { total: 4000, rows: Array.from({ length: 2000 }, (_, i) => ({ id: i })) };
    };
    await assert.rejects(fetchRowPages(fetchPage, 4000, PAGE_MAX), /network/);
});
