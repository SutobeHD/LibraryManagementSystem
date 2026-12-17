/**
 * Offset paging for GET /api/quality/report: the route serves at most PAGE_MAX rows
 * per request and answers 422 above that, so a longer list is fetched page by page.
 * Pure (the page fetcher is passed in): node --test frontend/src/api/qualityPages.test.js
 */

/**
 * The first `count` rows of a paged list.
 *
 * `fetchPage({ offset, limit })` resolves to `{ rows, total, ... }`. The last page's
 * other fields come back with all rows. A row id already seen on an earlier page is
 * dropped: the list re-sorts between two requests while a scan runs.
 */
export async function fetchRowPages(fetchPage, count, pageMax) {
    const want = Math.max(1, count);
    const rows = [];
    const seen = new Set();
    let offset = 0;
    let page;
    do {
        page = await fetchPage({ offset, limit: Math.min(pageMax, want - offset) });
        offset += page.rows.length;
        for (const row of page.rows) {
            if (!seen.has(row.id)) {
                seen.add(row.id);
                rows.push(row);
            }
        }
    } while (page.rows.length > 0 && offset < Math.min(want, page.total));
    return { ...page, offset: 0, rows };
}
