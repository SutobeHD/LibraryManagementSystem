/**
 * node --test frontend/src/api/apiSessionRestart.test.js
 *
 * The real axios instance of api.js against a small HTTP server whose session token
 * changes like that of a restarted backend. Vite loads the module (extensionless
 * imports, import.meta.env); no server port of Vite is opened.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { after, before, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

// Loaded before `window` exists: with one, its styles would look for a document.
import 'react-hot-toast';
import { createServer as createVite } from 'vite';

const RESTARTED = 'lms:backend-restarted';
const root = fileURLToPath(new URL('../../', import.meta.url));

const backend = { token: 'first', published: 'first', seen: [], answers: {} };
let http, vite, api, authStore, restoreLibrary, watchLibraryRestore, withPageCount;

const server = createServer((req, res) => {
    const chunks = [];
    req.on('data', (chunk) => chunks.push(chunk));
    req.on('end', () => {
        const ok = req.headers.authorization === `Bearer ${backend.token}`;
        backend.seen.push({ url: req.url, ok, body: Buffer.concat(chunks).toString() });
        res.writeHead(ok ? 200 : 401, { 'Content-Type': 'application/json' });
        const answer = backend.answers[req.url] ?? [{ task_id: 't1' }];
        res.end(JSON.stringify(ok ? answer : { detail: 'Unauthorized' }));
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
    ({ restoreLibrary, watchLibraryRestore, withPageCount } = await vite.ssrLoadModule(
        '/src/api/restoreLibrary.js'
    ));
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
    backend.answers = {};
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

test('a mode or load that answers 200 with status "error" stops the resend', async () => {
    const STATUS = '/api/library/status';
    const MODE = '/api/library/mode';
    const LOAD = '/api/library/load';
    const CHANGE = '/api/track/1';
    const ok = { status: 'success' };
    const error = { status: 'error', reason: 'missing' };
    const xml = { mode: 'xml', path: 'D:/sets/mine.xml' };
    const live = { mode: 'live', path: 'master.db' };
    // [UI state, backend mode after the restart, mode answer, load answer, urls after the 401]
    const cases = [
        [xml, 'live', ok, error, [STATUS, MODE, LOAD]],
        [xml, 'live', error, ok, [STATUS, MODE]],
        [xml, 'xml', ok, error, [STATUS, LOAD]],
        [live, 'xml', error, ok, [STATUS, MODE]],
        [xml, 'live', ok, ok, [STATUS, MODE, LOAD, CHANGE]],
        [live, 'live', error, error, [STATUS, CHANGE]],
    ];
    const logged = console.error;
    console.error = () => {};
    try {
        for (const [i, [ui, mode, modeAnswer, loadAnswer, urls]] of cases.entries()) {
            restart(`library-${i}`);
            backend.seen = [];
            backend.answers = { [STATUS]: { mode }, [MODE]: modeAnswer, [LOAD]: loadAnswer };
            const listener = (event) => event.detail.waitFor(restoreLibrary(api, ui));
            window.addEventListener(RESTARTED, listener);
            const result = await api.post(CHANGE, { Comment: 'x' }).catch((err) => err.response);
            window.removeEventListener(RESTARTED, listener);
            assert.deepEqual(
                backend.seen.map((r) => r.url),
                [CHANGE, ...urls],
                `case ${i}`
            );
            assert.equal(result.status, urls.includes(CHANGE) ? 200 : 401, `case ${i}`);
        }
    } finally {
        console.error = logged;
    }
});

test('a restore opens the file itself, names the cause and knows a file that never was', async () => {
    const seen = [];
    let load = { status: 'error', reason: 'missing', message: 'There is no library file.' };
    const fake = {
        get: async () => ({ data: { mode: 'live' } }),
        post: async (url, body, config) => {
            seen.push([url, body, config.timeout]);
            return { data: url.endsWith('/load') ? load : { status: 'success' } };
        },
    };
    const xml = { mode: 'xml', path: 'D:/sets/mine.xml' };
    const causes = [];
    const onError = (cause) => causes.push(cause);
    const logged = console.error;
    console.error = () => {};
    try {
        assert.equal(await restoreLibrary(fake, { ...xml, wasOpen: false, onError }), true);
        assert.deepEqual(seen, [
            ['/api/library/mode', { mode: 'xml', load: false }, 300_000],
            ['/api/library/load', { path: xml.path }, 300_000],
        ]);
        assert.deepEqual(causes, []);
        assert.equal(await restoreLibrary(fake, { ...xml, wasOpen: true, onError }), false);
        load = { status: 'error', reason: 'damaged', message: 'Broken.', file: 'mine.xml' };
        assert.equal(await restoreLibrary(fake, { ...xml, wasOpen: false, onError }), false);
        assert.deepEqual(causes, ['There is no library file.', 'Broken. (mine.xml)']);
    } finally {
        console.error = logged;
    }

    seen.length = 0;
    fake.get = async () => ({ data: { mode: 'xml' } });
    assert.equal(await restoreLibrary(fake, { mode: 'live', path: 'master.db' }), true);
    assert.deepEqual(seen, [['/api/library/mode', { mode: 'live', load: true }, 300_000]]);
});

test('a status asked for or answered during a restore is not for the page', async () => {
    let release;
    const fake = {
        get: () => new Promise((resolve) => (release = () => resolve({ data: { mode: 'live' } }))),
    };
    const askedBefore = watchLibraryRestore();
    assert.equal(askedBefore(), true);
    const restore = restoreLibrary(fake, { mode: 'live', path: 'master.db' });
    const askedDuring = watchLibraryRestore();
    assert.equal(askedBefore(), false);
    assert.equal(askedDuring(), false);
    release();
    assert.equal(await restore, true);
    assert.equal(askedBefore(), false);
    assert.equal(askedDuring(), false);
    assert.equal(watchLibraryRestore()(), true);
});

test('the poll during a restore never shows the page another library', async () => {
    const load = (path) => vite.ssrLoadModule(path);
    const { libraryKeyOf } = await load('/src/components/trackEditor/editorModel.js');
    const { sameStatus } = await load('/src/utils/libraryStatusPoll.js');
    const { isForeignMode, isStatusFinal, nextLibraryStatus } = await load(
        '/src/utils/libraryStatus.js'
    );
    const main = readFileSync(new URL('../main.jsx', import.meta.url), 'utf8');
    const [, code] = main.match(
        /\n {4}const checkLibraryStatus = useCallback\((async \(\) => \{[^]*?\n {4}\}), \[\]\);/
    );

    const mine = { loaded: true, loading: false, mode: 'xml', path: 'mine.xml', replaced: 0 };
    const booted = { ...mine, mode: 'live', path: 'master.db' }; // what a fresh backend opens
    let backend = booted;
    let page = mine;
    let overlay = true;
    const appModeRef = { current: 'xml' };
    const keys = [];
    const setLibraryStatus = (next) => {
        page = next(page);
        keys.push(libraryKeyOf(page));
    };
    const deps = {
        api: { get: async () => ({ data: backend }) },
        watchLibraryRestore,
        withPageCount,
        setLibraryStatus,
        sameStatus,
        nextLibraryStatus,
        isForeignMode,
        isStatusFinal,
        appModeRef,
        setIsInitialLoading: (value) => (overlay = value),
    };
    const check = new Function(...Object.keys(deps), `return ${code}`)(...Object.values(deps));

    const fake = {
        get: deps.api.get,
        post: async (url) => {
            assert.equal((await check()).mode, backend.mode); // the poll asks in between
            backend = url.endsWith('/load') ? mine : { ...booted, mode: 'xml', path: 'old.xml' };
            await check();
            return { data: { status: 'success' } };
        },
    };
    setLibraryStatus((prev) => ({ ...prev, loaded: false })); // what the hook does first
    assert.equal(await restoreLibrary(fake, mine), true);
    await check();
    assert.deepEqual(keys, ['', libraryKeyOf(mine)]);

    // Restarted from outside, asked before the first refused request: open or still loading.
    for (const shown of [mine, { ...mine, loaded: false, loading: true }]) {
        page = shown;
        overlay = true;
        keys.length = 0;
        backend = booted;
        await check();
        assert.equal(page, shown);
        assert.deepEqual([keys, overlay], [[], true]);
    }
    // A switch made in the app sets its mode first; another file of the same mode is news.
    appModeRef.current = 'live';
    await check();
    assert.equal(keys.at(-1), libraryKeyOf(booted));
    appModeRef.current = 'xml';
    backend = { ...mine, path: 'imported.xml' };
    await check();
    assert.equal(keys.at(-1), libraryKeyOf(backend));
});

test('an imported XML file is the same library after a restart, the next import is not', async () => {
    const { libraryKeyOf } = await vite.ssrLoadModule('/src/components/trackEditor/editorModel.js');
    const xml = { loaded: true, mode: 'xml', path: 'rekordbox.xml' };
    const restart = async (raw) => {
        const fake = {
            get: async () => ({ data: { ...xml, replaced: raw } }),
            post: async () => ({ data: { status: 'success' } }),
        };
        assert.equal(await restoreLibrary(fake, { mode: 'xml', path: xml.path }), true);
    };
    const key = (raw) => libraryKeyOf(withPageCount({ ...xml, replaced: raw }));

    await restart(0);
    const before = key(0);
    const imported = key(1);
    assert.notEqual(imported, before);
    await restart(0);
    assert.equal(key(0), imported);
    await restart(0); // twice in a row, and a new token without a new process
    await restart(0);
    assert.equal(key(0), imported);
    const again = key(1);
    assert.ok(![before, imported].includes(again));
    await restart(1);
    assert.equal(key(1), again);
});

test('useBackendLifecycle hands the result of restoreLibrary to the recovery', () => {
    const source = readFileSync(
        new URL('../hooks/useBackendLifecycle.jsx', import.meta.url),
        'utf8'
    );
    assert.match(
        source,
        /const restored = await restoreLibrary\(api, \{ mode, path, wasOpen, onError \}\);/
    );
    // A path the status holds for the other mode must not be opened in this one.
    assert.match(
        source,
        /const shown = statusRef\.current\?\.mode === mode \? statusRef\.current : null;/
    );
    assert.match(source, /if \(!restored\) \{\s*toast\.error\(/);
    assert.match(source, /return restored;/);
    assert.match(source, /event\.detail\.waitFor\(reloadLibrary\(\)\)/);
});
