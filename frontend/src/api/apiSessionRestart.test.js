/**
 * node --test frontend/src/api/apiSessionRestart.test.js
 *
 * The real axios instance of api.js against a small HTTP server whose session token
 * changes like that of a restarted backend. Vite loads the module (extensionless
 * imports, import.meta.env); no server port of Vite is opened.
 */

import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { after, before, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

// Loaded before `window` exists: with one, its styles would look for a document.
import 'react-hot-toast';
import { createServer as createVite } from 'vite';

const RESTARTED = 'lms:backend-restarted';
const root = fileURLToPath(new URL('../../', import.meta.url));

const backend = { token: 'first', published: 'first', seen: [] };
let http, vite, api, authStore;

const server = createServer((req, res) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
        const ok = req.headers.authorization === `Bearer ${backend.token}`;
        backend.seen.push({ url: req.url, ok, body: Buffer.concat(chunks).toString() });
        res.writeHead(ok ? 200 : 401, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(ok ? [{ task_id: 't1' }] : { detail: 'Unauthorized' }));
    });
});

before(async () => {
    globalThis.window = new EventTarget();
    globalThis.fetch = async (url) => {
        assert.equal(url, '/dev-token');
        return new Response(backend.published);
    };
    http = await new Promise((resolve) => {
        server.listen(0, '127.0.0.1', () => resolve(server));
    });
    vite = await createVite({
        root,
        configFile: false,
        appType: 'custom',
        logLevel: 'error',
        optimizeDeps: { noDiscovery: true },
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    });
    api = (await vite.ssrLoadModule('/src/api/api.js')).default;
    authStore = await vite.ssrLoadModule('/src/store/authStore.js');
    api.defaults.baseURL = `http://127.0.0.1:${http.address().port}`;
    await api.get('/ready');
});

after(async () => {
    await vite?.close();
    http?.close();
    http?.closeAllConnections();
});

beforeEach(() => {
    backend.seen = [];
});

const restart = (token, published = token) => Object.assign(backend, { token, published });

function upload() {
    const form = new FormData();
    form.append('files', new Blob(['RIFFdata']), 'short_c.wav');
    return api.post('/api/audio/import', form);
}

test('an upload after a restart from outside goes through with the new token', async () => {
    restart('second');
    let events = 0;
    const count = () => events++;
    window.addEventListener(RESTARTED, count);
    const res = await upload();
    window.removeEventListener(RESTARTED, count);

    assert.equal(res.data[0].task_id, 't1');
    assert.deepEqual(
        backend.seen.map((r) => [r.url, r.ok]),
        [
            ['/api/audio/import', false],
            ['/api/audio/import', true],
        ]
    );
    assert.match(backend.seen[1].body, /filename="short_c\.wav"[\s\S]*RIFFdata/);
    assert.equal(events, 1);
});

test('the resend waits for the library; it stays away when that failed', async () => {
    restart('third');
    const order = [];
    const slow = (event) =>
        event.detail.waitFor(
            api.post('/api/library/mode', { mode: 'xml' }).then(() => order.push('mode') > 0)
        );
    window.addEventListener(RESTARTED, slow);
    await upload().then(() => order.push('upload'));
    window.removeEventListener(RESTARTED, slow);
    assert.deepEqual(order, ['mode', 'upload']);

    restart('fourth');
    backend.seen = [];
    const failed = (event) => event.detail.waitFor(Promise.resolve(false));
    window.addEventListener(RESTARTED, failed);
    await assert.rejects(upload(), (err) => err.response.status === 401);
    window.removeEventListener(RESTARTED, failed);
    assert.equal(backend.seen.length, 1);
});

test('without a newer token the session is given up; a later restart lifts that', async () => {
    restart('fifth', 'fourth'); // the published token is the one the page has
    await assert.rejects(upload(), (err) => err.response.status === 401);
    assert.equal(authStore.isAuthBootstrapFailed(), true);
    assert.deepEqual(
        backend.seen.map((r) => r.url),
        ['/api/audio/import', '/api/soundcloud/refresh']
    );

    restart('sixth');
    assert.equal((await upload()).status, 200);
    assert.equal(authStore.isAuthBootstrapFailed(), false);
});
