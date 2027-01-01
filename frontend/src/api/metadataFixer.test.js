/**
 * node --test frontend/src/api/metadataFixer.test.js
 *
 * applyFixes, revertRun and announceRollback as the app wires them: the real axios instance
 * against a small HTTP server, heard through the window event the views listen to. Vite loads
 * the modules (extensionless imports, import.meta.env); no server port of Vite is opened.
 */

import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { after, before, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

// Loaded before `window` exists: with one, its styles would look for a document.
import 'react-hot-toast';
import { createServer as createVite } from 'vite';

const root = fileURLToPath(new URL('../../', import.meta.url));
const ROWS = [
    { ID: '1', Title: 'New', Artist: 'A', path: 'C:/a.mp3', Bitrate: 320, SampleRate: 44100 },
    { ID: '2', Title: 'Other', Artist: 'B', path: 'C:/b.mp3', Bitrate: 128, SampleRate: 48000 },
];
const NAMES = ROWS.map(({ ID, Title, Artist }) => ({ id: ID, Title, Artist }));
const ITEMS = [{ track_id: '1', rule_id: 'r', before: { Title: 'Old' } }];

let http, vite, fixer, rows, answers, seen, heard;

const server = createServer((req, res) => {
    req.resume();
    req.on('end', () => {
        seen.push(req.url);
        const [status, body] = answers[req.url] ?? [404, { detail: 'no such route' }];
        res.writeHead(status, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify(body));
    });
});

before(async () => {
    globalThis.window = new EventTarget();
    globalThis.fetch = async () => new Response('token');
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
    const api = (await vite.ssrLoadModule('/src/api/api.js')).default;
    api.defaults.baseURL = `http://127.0.0.1:${http.address().port}`;
    fixer = await vite.ssrLoadModule('/src/api/metadataFixer.js');
    window.addEventListener('lms:library-tracks-changed', (e) => heard.push(e.detail.changes));
});

after(async () => {
    await vite?.close();
    http?.close();
    http?.closeAllConnections();
});

beforeEach(() => {
    const started = [200, { status: 'ok', data: { job_id: 'j1', total: 1 } }];
    seen = [];
    heard = [];
    answers = {
        '/api/metadata-fixer/apply': started,
        '/api/metadata-fixer/revert': started,
        '/api/metadata-fixer/jobs/j1': [200, { data: { status: 'done', result: { applied: 1 } } }],
        '/api/library/tracks?light=true': [200, ROWS],
    };
});

test('an apply announces the new names of its tracks', async () => {
    const { result } = await fixer.applyFixes(ITEMS, undefined, {});
    assert.deepEqual(result, { applied: 1 });
    assert.deepEqual(heard, [[NAMES[0]]]);
});

test('an apply whose page was left still announces them', async () => {
    const { result } = await fixer.applyFixes(ITEMS, undefined, { isCancelled: () => true });
    assert.equal(result, null);
    assert.deepEqual(heard, [[NAMES[0]]]);
});

test('a revert announces the names of every track, also when its job failed', async () => {
    await fixer.revertRun('run', {});
    assert.deepEqual(heard, [NAMES]);

    answers['/api/metadata-fixer/jobs/j1'] = [200, { data: { status: 'error', error: 'half' } }];
    await assert.rejects(fixer.revertRun('run', {}), /half/);
    assert.deepEqual(heard, [NAMES, NAMES]);
});

test('a refused apply announces nothing and reads no rows', async () => {
    answers['/api/metadata-fixer/apply'] = [409, { detail: 'Rekordbox is running' }];
    await assert.rejects(fixer.applyFixes(ITEMS, undefined, {}));
    assert.deepEqual(heard, []);
    assert.deepEqual(seen, ['/api/metadata-fixer/apply']);
});

test('a rollback announces path, bitrate and sample rate of every track', async () => {
    rows = await vite.ssrLoadModule('/src/api/announceRows.js');
    await rows.announceRollback();
    assert.deepEqual(heard, [
        ROWS.map(({ ID, path, Bitrate, SampleRate }) => ({ id: ID, path, Bitrate, SampleRate })),
    ]);
});
