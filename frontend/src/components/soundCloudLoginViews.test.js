/**
 * node --test frontend/src/components/soundCloudLoginViews.test.js
 *
 * A login, also one through the account chip, reaches the open SoundCloud views. The real
 * views in the real React (each called as a hook, so its children are not rendered), with a
 * fake Tauri login window and a fake axios adapter.
 */

import assert from 'node:assert/strict';
import { after, afterEach, before, beforeEach, test } from 'node:test';
import { fileURLToPath } from 'node:url';

import { AxiosError } from 'axios';
// Loaded before `window` exists: with one, its styles would look for a document.
import 'react-hot-toast';
import { createServer as createVite } from 'vite';

const PLAYLISTS = '/api/soundcloud/playlists';
const AUTH_STATUS = '/api/soundcloud/auth-status';
const AUTH_TOKEN = '/api/soundcloud/auth-token';
const TOKENS = { access_token: 'a', refresh_token: 'r', expires_in: 3600 };
const MINE = { id: 7, title: 'My playlist', track_count: 1, tracks: [] };

let mountHook, settle, vite, SyncView, DownloadView;
let signedIn, statusFails, sent, view;
const logged = { error: console.error, warn: console.warn };

const answerFor = (url) => {
    if (url === AUTH_TOKEN) signedIn = true;
    if (url === PLAYLISTS && !signedIn) return [401, { detail: 'auth_expired' }];
    if (url === PLAYLISTS) return [200, { playlists: [MINE], likes: null }];
    if (url === AUTH_STATUS && statusFails) return [500, {}];
    if (url === AUTH_STATUS) {
        return [200, { data: { authenticated: signedIn, refreshable: signedIn } }];
    }
    // The stored login is gone, so it cannot be renewed
    if (url === '/api/soundcloud/refresh') return [401, { detail: 'auth_expired' }];
    return [200, {}];
};

const adapter = async (config) => {
    sent.push(config.url);
    const [status, data] = answerFor(config.url);
    const response = { status, data, headers: {}, config };
    if (status < 400) return response;
    throw new AxiosError(`status ${status}`, 'ERR', config, null, response);
};

const elements = (node) => {
    if (Array.isArray(node)) return node.flatMap(elements);
    if (!node?.props) return [];
    return [node, ...elements(node.props.children)];
};
const textOf = (node) => {
    if (Array.isArray(node)) return node.map(textOf).join('');
    if (node?.props) return textOf(node.props.children);
    return ['string', 'number'].includes(typeof node) ? String(node) : '';
};
const loginButton = () =>
    elements(view.current).find((el) => el.props.onClick?.name === 'handleLogin');
const open = async (component) => {
    view = mountHook(() => component({}));
    await settle();
};
const requestsFor = (url) => sent.filter((u) => u === url).length;
/** What the chip does after its login: the tokens are stored, then the event. */
const loginThroughTheChip = async () => {
    signedIn = true;
    window.dispatchEvent(new CustomEvent('sc:auth-changed'));
    await settle();
};

before(async () => {
    ({ mountHook, settle } = await import('../utils/reactHook.test.helper.mjs'));
    window.__TAURI_INTERNALS__ = {
        invoke: async (command) => (command === 'login_to_soundcloud' ? TOKENS : 'session-token'),
    };
    console.error = console.warn = () => {};
    vite = await createVite({
        root: fileURLToPath(new URL('../../', import.meta.url)),
        configFile: false,
        appType: 'custom',
        logLevel: 'error',
        optimizeDeps: { noDiscovery: true },
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    });
    const { default: api } = await vite.ssrLoadModule('/src/api/api.js');
    api.defaults.adapter = adapter;
    SyncView = (await vite.ssrLoadModule('/src/components/SoundCloudSyncView.jsx')).default;
    DownloadView = (await vite.ssrLoadModule('/src/components/SoundCloudView.jsx')).default;
});

beforeEach(() => {
    signedIn = statusFails = false;
    sent = [];
});

afterEach(() => view.unmount());

after(async () => {
    Object.assign(console, logged);
    await vite?.close();
});

test('sync view: a login through the chip replaces the login screen with the playlists', async () => {
    await open(SyncView);
    assert.ok(loginButton(), 'the login screen');
    await loginThroughTheChip();
    assert.equal(loginButton(), undefined);
    assert.equal(requestsFor(PLAYLISTS), 2);
});

test('sync view: its own login loads the playlists, once', async () => {
    await open(SyncView);
    const before = requestsFor(PLAYLISTS);
    await loginButton().props.onClick();
    await settle();
    assert.equal(loginButton(), undefined);
    assert.equal(requestsFor(PLAYLISTS), before + 1);
});

test('download view: a login through the chip shows as signed in', async () => {
    await open(DownloadView);
    const signedOut = textOf(view.current);
    await loginThroughTheChip();
    assert.notEqual(textOf(view.current), signedOut);
    assert.equal(requestsFor(AUTH_STATUS), 2);
});

test('download view: signed in also when the status cannot be read after the login', async () => {
    await open(DownloadView);
    const signedOut = textOf(view.current);
    statusFails = true;
    await loginThroughTheChip();
    assert.notEqual(textOf(view.current), signedOut);
});

test('a closed view no longer reacts to a login', async () => {
    await open(SyncView);
    view.unmount();
    const before = sent.length;
    await loginThroughTheChip();
    assert.equal(sent.length, before);
});
