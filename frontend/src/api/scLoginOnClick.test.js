/**
 * node --test frontend/src/api/scLoginOnClick.test.js
 *
 * The real api.js as the desktop app runs it (fake Tauri IPC, fake axios adapter): a dead
 * SoundCloud login never opens the login window, and the account chip shows what is true.
 */

import assert from 'node:assert/strict';
import { after, before, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { AxiosError } from 'axios';
// Loaded before `window` exists: with one, its styles would look for a document.
import 'react-hot-toast';
import { createServer as createVite } from 'vite';

const ME = '/api/soundcloud/me';
const PLAYLISTS = '/api/soundcloud/playlists';
const REFRESH = '/api/soundcloud/refresh';
const AUTH_TOKEN = '/api/soundcloud/auth-token';
const LOGIN = 'login_to_soundcloud';
const NO_ANSWER = { status: 0 };
const EXPIRED = { status: 401, data: { detail: 'auth_expired' } };
const BUSY = { status: 503, data: { status: 'unavailable', detail: 'SoundCloud unreachable' } };
const USER = { status: 200, data: { status: 'success', user: { username: 'lmstest' } } };
const TOKENS = { access_token: 'a', refresh_token: 'r', expires_in: 3600 };

let vite, api, scLogin, scAuthTokenBody;
let answers, sent, ipc, expiredEvents, login;
const logged = { error: console.error, warn: console.warn };

async function adapter(config) {
    sent.push(config.url);
    const answer = await (answers[config.url] ?? { status: 200, data: {} });
    if (answer === NO_ANSWER) throw new AxiosError('Network Error', 'ERR_NETWORK', config);
    const response = { ...answer, headers: {}, config };
    if (answer.status < 400) return response;
    throw new AxiosError(`status ${answer.status}`, 'ERR', config, null, response);
}

const settled = () => new Promise((resolve) => setImmediate(resolve));
const signInAsTheButtonsDo = async () => api.post(AUTH_TOKEN, scAuthTokenBody(await scLogin()));

before(async () => {
    globalThis.window = new EventTarget();
    window.__TAURI_INTERNALS__ = {
        invoke: async (command) => {
            ipc.push(command);
            return command === LOGIN ? login() : 'session-token';
        },
    };
    window.addEventListener('sc:auth-expired', () => expiredEvents++);
    ipc = [];
    console.error = console.warn = () => {};
    vite = await createVite({
        root: fileURLToPath(new URL('../../', import.meta.url)),
        configFile: false,
        appType: 'custom',
        logLevel: 'error',
        optimizeDeps: { noDiscovery: true },
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    });
    ({ default: api, scLogin, scAuthTokenBody } = await vite.ssrLoadModule('/src/api/api.js'));
    api.defaults.adapter = adapter;
});

after(async () => {
    Object.assign(console, logged);
    await vite?.close();
});

beforeEach(async () => {
    login = async () => TOKENS;
    answers = {};
    sent = [];
    await signInAsTheButtonsDo(); // every test starts with a fresh login
    ipc = [];
    sent = [];
    expiredEvents = 0;
});

const isOwn401 = (url) => (err) => err.response.status === 401 && err.config.url === url;

test('a dead login never opens the login window, every waiting request gets its 401', async () => {
    let release;
    answers = {
        [ME]: EXPIRED,
        [PLAYLISTS]: EXPIRED,
        [REFRESH]: new Promise((resolve) => (release = () => resolve(EXPIRED))),
    };
    const first = assert.rejects(api.get(ME), isOwn401(ME));
    const waiting = assert.rejects(api.get(PLAYLISTS), isOwn401(PLAYLISTS));
    await settled();
    assert.deepEqual(sent, [ME, PLAYLISTS, REFRESH]);
    release();
    await Promise.all([first, waiting]);

    assert.deepEqual(ipc, []);
    assert.equal(expiredEvents, 2);
    assert.deepEqual(sent, [ME, PLAYLISTS, REFRESH]); // nothing resent, no token posted
});

test('a login through a button sets the failure counter to 0', async () => {
    answers = { [ME]: EXPIRED, [REFRESH]: EXPIRED };
    login = async () => {
        throw 'closed by the user';
    };
    const refreshTried = async () => {
        sent = [];
        await assert.rejects(api.get(ME), isOwn401(ME));
        return sent.includes(REFRESH);
    };
    assert.deepEqual([await refreshTried(), await refreshTried()], [true, true]);
    assert.equal(await refreshTried(), false); // the loop guard still works

    assert.deepEqual([await refreshTried(), await refreshTried()], [true, true]);
    login = async () => TOKENS;
    await signInAsTheButtonsDo();
    assert.equal(await refreshTried(), true);
});

test('the chip: signed in, busy, expired, and never "expired" without an earlier user', async () => {
    const { createScAccount } = await vite.ssrLoadModule('/src/utils/scAccount.js');
    const fetchUser = async () => (await api.get(ME)).data.user;
    // [answer of /me, answer of the refresh, chip with a known user, chip without one]
    const cases = [
        [USER, EXPIRED, 'signed-in lmstest', 'signed-in lmstest'],
        [EXPIRED, EXPIRED, 'login-expired -', 'signed-out -'],
        [EXPIRED, BUSY, 'unavailable lmstest', 'unavailable -'],
        [{ status: 429, data: {} }, EXPIRED, 'unavailable lmstest', 'unavailable -'],
        [{ status: 500, data: {} }, EXPIRED, 'unavailable lmstest', 'unavailable -'],
        [NO_ANSWER, EXPIRED, 'unavailable lmstest', 'unavailable -'],
    ];
    for (const [me, refresh, withUser, withoutUser] of cases) {
        for (const known of [true, false]) {
            await signInAsTheButtonsDo();
            const account = createScAccount({ fetchUser });
            window.addEventListener('sc:auth-expired', account.expired);
            answers = { [ME]: USER };
            if (known) await account.load();
            answers = { [ME]: me, [REFRESH]: refresh };
            await account.load();
            window.removeEventListener('sc:auth-expired', account.expired);
            const { status, user } = account.getState();
            assert.equal(
                `${status} ${user?.username ?? '-'}`,
                known ? withUser : withoutUser,
                `/me ${me.status}, refresh ${refresh.status}, known ${known}`
            );
        }
    }
});

test('a login that ends after the chip is gone is not "expired" when the chip returns', async () => {
    const { createScAccount } = await vite.ssrLoadModule('/src/utils/scAccount.js');
    const account = createScAccount({
        fetchUser: async () => (await api.get(ME)).data.user,
        signIn: signInAsTheButtonsDo,
        onSignedIn: () => {}, // nobody listens to sc:auth-changed
    });
    account.expired();
    await account.logIn();
    answers = { [ME]: { status: 429, data: {} } };
    await account.load(); // the chip is back
    assert.equal(account.getState().status, 'unavailable');
});
