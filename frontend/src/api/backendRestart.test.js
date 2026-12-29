/**
 * waitForBackend and the session token: a page opened before the backend runs
 * must send its first calls with the token of the backend that came up, not with
 * the one it read at module load. Loads the real api.js; only the network is fake.
 * node --test frontend/src/api/backendRestart.test.js
 */
import { register } from 'node:module';
import { beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';

// Resolves Vite's extensionless imports.
register(new URL('../audio/dawState/dawReducer.test.resolver-impl.mjs', import.meta.url));

// `_goober` is the style element of the toast library; preset, so it needs no DOM.
globalThis.window = Object.assign(new EventTarget(), {
    _goober: { parentNode: {}, firstChild: { data: '' } },
});

// The token file (served by Vite as /dev-token) and the backend behind the proxy.
const world = { file: 'old', running: '', onHealth: () => {}, calls: [] };

globalThis.fetch = async (url) => {
    assert.equal(url, '/dev-token');
    return {
        ok: Boolean(world.file),
        status: world.file ? 200 : 503,
        text: async () => world.file,
    };
};

const { default: api, ready } = await import('./api.js');
const { waitForBackend } = await import('./backendRestart.js');
const { getSessionToken, isAuthBootstrapFailed, setBootstrapFailed, setSessionToken } =
    await import('../store/authStore.js');

api.defaults.adapter = async (config) => {
    let status = 200;
    if (config.url === '/api/system/health') {
        world.onHealth();
        if (!world.running) status = 500; // Vite's proxy without a backend
    } else {
        if (config.headers.Authorization !== `Bearer ${world.running}`) status = 401;
        world.calls.push(`${config.url} ${status}`);
    }
    const response = { status, data: {}, headers: {}, config };
    if (status === 200) return response;
    throw Object.assign(new Error(`HTTP ${status}`), { config, response });
};

// The backend is down for the first health probe, then starts and writes `token`.
function startAfterFirstProbe(token) {
    let probes = 0;
    world.onHealth = () => {
        probes += 1;
        if (probes === 2) world.file = world.running = token;
    };
}

beforeEach(() => {
    world.running = '';
    world.calls = [];
});

test('page opened with the token file of the previous run: the mode call gets through', async () => {
    await ready();
    assert.equal(getSessionToken(), 'old');
    startAfterFirstProbe('new');

    assert.equal(await waitForBackend(), true);
    await api.post('/api/library/mode', { mode: 'live' });
    await api.post('/api/library/unload');

    assert.deepEqual(world.calls, ['/api/library/mode 200', '/api/library/unload 200']);
});

test('page opened without a token file: token and failed-bootstrap latch recover', async () => {
    world.file = '';
    setSessionToken('');
    setBootstrapFailed(true);
    startAfterFirstProbe('first');

    assert.equal(await waitForBackend(), true);

    assert.equal(getSessionToken(), 'first');
    assert.equal(isAuthBootstrapFailed(), false);
});

test('no token to read: the one the page has stays', async () => {
    world.file = '';
    world.running = 'kept';
    world.onHealth = () => {};
    setSessionToken('kept');

    assert.equal(await waitForBackend(), true);

    assert.equal(getSessionToken(), 'kept');
});
