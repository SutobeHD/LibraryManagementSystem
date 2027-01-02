/**
 * What the playlist view says when a track cannot be added: the real `handleAddToPlaylist`,
 * taken out of PlaylistBrowser.jsx as text, so the test needs neither React nor Vite.
 *
 *   node --test frontend/src/components/playlistAddTrack.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const source = readFileSync(new URL('./PlaylistBrowser.jsx', import.meta.url), 'utf8');
const handler = source.match(
    /const handleAddToPlaylist = (async \(playlistId, trackId\) => \{[\s\S]*?\r?\n {4}\});/
)?.[1];

/** The toasts of one call whose POST ends in `post`. */
async function toastsFor(post) {
    const said = [];
    const scope = {
        api: { post },
        toast: {
            success: (text) => said.push(['success', text]),
            error: (text) => said.push(['error', text]),
        },
        selectedPlaylist: null,
        handleSelect: () => {},
        requireSuccess: (res) => res, // used by the handler once pull request 195 is in
    };
    const run = new Function(...Object.keys(scope), `return ${handler};`)(...Object.values(scope));
    await run('7', '1');
    return said;
}

const refused = (data) => () =>
    Promise.reject(Object.assign(new Error('refused'), { response: { data } }));

test('the reason of the server is shown', async () => {
    assert.ok(handler, 'handleAddToPlaylist not found in PlaylistBrowser.jsx');
    const detail = 'This playlist is no longer in the library.';
    assert.deepEqual(await toastsFor(refused({ detail })), [['error', detail]]);
});

test('without a readable reason the general text stays', async () => {
    const general = [['error', 'Failed to add track to playlist.']];
    assert.deepEqual(await toastsFor(refused({ detail: [{ msg: 'field required' }] })), general);
    assert.deepEqual(await toastsFor(refused(undefined)), general);
    assert.deepEqual(await toastsFor(() => Promise.reject(new Error('offline'))), general);
});

test('a track that was added is reported as before', async () => {
    const ok = async () => ({ data: { status: 'success' } });
    assert.deepEqual(await toastsFor(ok), [['success', 'Track added to playlist!']]);
});
