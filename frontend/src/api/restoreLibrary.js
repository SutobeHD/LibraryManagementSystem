/**
 * restoreLibrary — put a restarted backend back into the UI's library mode and XML file.
 *
 * Resolves to false when that failed: a request refused before must then not be resent,
 * because the backend may have another library open (switching to XML mode loads its
 * default file first). A failed load or switch is an HTTP 200 with status "error".
 *
 * `api` comes in as a parameter, so the rule is testable without React.
 */

const RESTORABLE_MODES = ['live', 'xml'];

async function postChecked(api, url, body) {
    const { data } = await api.post(url, body);
    if (data?.status !== 'success') {
        throw new Error(`${url}: ${data?.message || data?.status || 'no status in the answer'}`);
    }
}

export async function restoreLibrary(api, { mode, path }) {
    if (!RESTORABLE_MODES.includes(mode)) return true;
    try {
        const res = await api.get('/api/library/status');
        if (res.data?.mode !== mode) await postChecked(api, '/api/library/mode', { mode });
        if (mode === 'xml' && path) await postChecked(api, '/api/library/load', { path });
        return true;
    } catch (err) {
        console.error('[restoreLibrary] library reload after restart failed', err);
        return false;
    }
}
