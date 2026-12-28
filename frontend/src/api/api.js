import axios from 'axios';
import toast from 'react-hot-toast';

import {
    ANALYSIS_DEPTHS,
    ANALYSIS_DEPTH_DEFAULT,
    SC_REFRESH_TIMEOUT_MS,
} from '../config/constants';
import {
    getSessionToken,
    isAuthBootstrapFailed,
    isStaleAuthHeader,
    setBootstrapFailed,
    setBootstrapPromise,
    setSessionToken,
} from '../store/authStore';
import { SC_EXPIRED, SESSION_DEAD, classifyRefreshError } from './scRefreshClassification';
import { createSessionRecovery, isSessionRejection } from './sessionRecovery';
import { adoptToken, readCurrentToken } from './sessionToken';

// ─── EC2: Runtime detection of Tauri context ───────────────────────────────────
// Tauri injects window.__TAURI_INTERNALS__ before the page loads.
// In browser-preview/dev-server mode we use an empty baseURL and rely on Vite's proxy.
const isTauri = !!(window.__TAURI_INTERNALS__ || window.__TAURI_METADATA__ || window.__TAURI__);

// EC1/EC2: No trailing slash on baseURL; all route paths start with '/'
const API_BASE_URL = isTauri ? import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000' : ''; // empty string → browser uses Vite proxy (see vite.config.js)

// ─── Axios Instance ────────────────────────────────────────────────────────────
const api = axios.create({
    baseURL: API_BASE_URL,
    timeout: 10_000, // EC8: 10 s hard timeout on every request
    withCredentials: false, // Bearer-in-header only; no cookie-auth transport
});

// Re-export the auth-store helpers under the legacy api.js names so
// existing callers keep working without an import-path migration.
export { getSessionToken, setSessionToken };

// ─── SECURITY: Bootstrap the session token ────────────────────────────────────
// Phase 1 of the API auth-hardening flow (see
// docs/research/implement/draftplan_security-api-auth-hardening.md):
//   - Tauri context  → ``invoke('get_session_token')`` with a retry loop
//     for the stdout-reader race window. After 5 s with no token we
//     surface a "Starting backend..." toast so the user knows we're
//     still waiting; total budget 30 s (60 attempts × 500 ms).
//   - Browser-dev    → ``fetch('/dev-token')`` which the vite
//     dev-middleware serves from %APPDATA%/MusicLibraryManager/.session-token.
// Both paths set ``_sessionToken`` (via the auth store). Failure flips
// ``_authBootstrapFailed`` so mutation UI can disable itself; we ALSO
// surface a non-dismissable toast.

const TAURI_BOOTSTRAP_INTERVAL_MS = 500;
const TAURI_BOOTSTRAP_MAX_ATTEMPTS = 60; // 60 × 500 ms = 30 s
const TAURI_BOOTSTRAP_LONG_WAIT_MS = 5_000; // toast after 5 s

async function _bootstrapFromTauri() {
    const { invoke } = await import('@tauri-apps/api/core');
    let longWaitToast = null;
    const longWaitTimer = setTimeout(() => {
        longWaitToast = toast.loading('Starting backend...');
    }, TAURI_BOOTSTRAP_LONG_WAIT_MS);

    try {
        for (let attempt = 0; attempt < TAURI_BOOTSTRAP_MAX_ATTEMPTS; attempt++) {
            try {
                const token = await invoke('get_session_token');
                if (token && typeof token === 'string') {
                    setSessionToken(token);
                    return token;
                }
            } catch (err) {
                // ``Err("token-not-ready")`` is expected during the
                // first ~50 ms while the Rust supervisor is still
                // tailing the sidecar's stdout for the LMS_TOKEN= line.
                if (err && String(err).indexOf('token-not-ready') === -1) {
                    console.error('[API] get_session_token IPC error:', err);
                }
            }
            await new Promise((resolve) => setTimeout(resolve, TAURI_BOOTSTRAP_INTERVAL_MS));
        }
        throw new Error('Tauri IPC get_session_token: 30 s timeout');
    } finally {
        clearTimeout(longWaitTimer);
        if (longWaitToast) toast.dismiss(longWaitToast);
    }
}

async function _bootstrapFromDevMiddleware() {
    const resp = await fetch('/dev-token', { credentials: 'omit' });
    if (!resp.ok) {
        throw new Error(`/dev-token HTTP ${resp.status}`);
    }
    const token = (await resp.text()).trim();
    if (!token) {
        throw new Error('/dev-token returned an empty body');
    }
    setSessionToken(token);
    return token;
}

async function _bootstrap() {
    try {
        if (isTauri) {
            return await _bootstrapFromTauri();
        }
        return await _bootstrapFromDevMiddleware();
    } catch (err) {
        console.error('[API] Authentication bootstrap failed:', err);
        setBootstrapFailed(true);
        toast.error('Authentication bootstrap failed. Restart the app.', {
            duration: Infinity,
            id: 'auth-bootstrap-failed',
        });
        throw err;
    }
}

// Top-level promise so callers can ``await ready()`` if they want to
// gate first-use on a known-good token. Axios calls do this implicitly
// in the request interceptor below.
const _bootstrapPromise = _bootstrap().catch((err) => {
    // Swallow at top level so the promise doesn't pop an unhandled
    // rejection warning; the interceptor still awaits and propagates.
    return Promise.reject(err);
});
setBootstrapPromise(_bootstrapPromise);

/** Await this from anywhere if you need the bootstrap to be done. */
export function ready() {
    return _bootstrapPromise;
}

// ─── SoundCloud consent surface (in-app window vs. OS browser) ─────────────
// `sc_auth_mode` lives in settings.json ('gui' │ 'browser'); 'gui' is the
// default so verification stays inside the app. Cached after the first read —
// SettingsView pushes the new value through setScAuthMode() on save.
const SC_AUTH_MODE_DEFAULT = 'gui';
let _scAuthMode = null;

/** Overwrite the cached consent-surface mode (called by SettingsView on save). */
export function setScAuthMode(mode) {
    _scAuthMode = mode === 'browser' ? 'browser' : SC_AUTH_MODE_DEFAULT;
    return _scAuthMode;
}

/** Resolve the consent surface: cached value, else settings.json, else 'gui'. */
export async function getScAuthMode() {
    if (_scAuthMode) return _scAuthMode;
    try {
        const res = await api.get('/api/settings');
        return setScAuthMode(res.data?.sc_auth_mode);
    } catch {
        return SC_AUTH_MODE_DEFAULT; // don't cache a failed read
    }
}

// ─── Analysis depth (settings key `analysis_depth`) ───────────────────────
// Cached after the first read; SettingsView pushes the saved value through
// setAnalysisDepth(). The per-run dialog (components/analysisDepth.js) reads it.
let _analysisDepth = null;

/** Overwrite the cached depth (called by SettingsView on save). */
export function setAnalysisDepth(depth) {
    _analysisDepth = ANALYSIS_DEPTHS.includes(depth) ? depth : ANALYSIS_DEPTH_DEFAULT;
    return _analysisDepth;
}

/** Resolve the depth: cached value, else settings.json, else the default. */
export async function getAnalysisDepth() {
    if (_analysisDepth) return _analysisDepth;
    try {
        const res = await api.get('/api/settings');
        return setAnalysisDepth(res.data?.analysis_depth);
    } catch {
        return ANALYSIS_DEPTH_DEFAULT; // don't cache a failed read
    }
}

/**
 * Run the native SoundCloud OAuth flow on the user's configured surface.
 * Resolves to `{access_token, refresh_token, expires_in}`. Desktop-only — throws
 * in browser-dev mode.
 */
export async function scLogin() {
    if (!isTauri) throw new Error('SoundCloud login is only available in the desktop app.');
    const mode = await getScAuthMode();
    // Dynamically imported so browser-preview mode never touches Tauri IPC.
    const { invoke } = await import('@tauri-apps/api/core');
    return invoke('login_to_soundcloud', { mode });
}

/**
 * The `POST /api/soundcloud/auth-token` body for one `scLogin()` result.
 *
 * The refresh token is the half that makes the login survive a restart, so all
 * three fields travel. A string argument is a Tauri binary from before the struct
 * landed (`tauri dev` keeps the old binary across a Vite reload) — treated as an
 * access token with no refresh half instead of posting `undefined`.
 */
export function scAuthTokenBody(tokens) {
    if (typeof tokens === 'string') return { token: tokens };
    return {
        token: tokens?.access_token ?? '',
        refresh_token: tokens?.refresh_token ?? null,
        expires_in: tokens?.expires_in ?? null,
    };
}

// ─── EC15: Token-refresh state ────────────────────────────────────────────────
// Prevents an infinite refresh loop if the refresh request itself fails.
// Pattern: queue all 401-waiting requests, drain them after one refresh.
let _isRefreshing = false; // true while a refresh is in flight
let _refreshSubscribers = []; // resolve/reject callbacks queued during refresh
let _refreshFailCount = 0; // consecutive refresh failures
const MAX_REFRESH_FAILS = 2; // stop trying after this many failures

/** Add a callback that will be called once the token has been refreshed. */
function _subscribeRefresh(callback) {
    _refreshSubscribers.push(callback);
}

/** Drain the subscriber queue after a successful (or failed) refresh. */
function _drainRefreshQueue(newToken, error) {
    _refreshSubscribers.forEach((cb) => cb(newToken, error));
    _refreshSubscribers = [];
}

// The backend renews the SoundCloud session from the stored refresh token. It is a
// plain HTTP call, so it also works in browser-dev, where there is no Tauri IPC.
const SC_REFRESH_URL = '/api/soundcloud/refresh';

/** Ask the backend to renew the SC session. No token is sent or returned. */
async function _silentScRefresh() {
    // _skipAuthRetry: this request must never re-enter the 401 handler below,
    // or a rejected refresh would call itself.
    await api.post(SC_REFRESH_URL, null, {
        _skipAuthRetry: true,
        timeout: SC_REFRESH_TIMEOUT_MS,
    });
}

/** Re-authenticate the SoundCloud session.
 *
 *  Silent backend refresh first; `classifyRefreshError` decides what a failure meant
 *  and only `SC_EXPIRED` runs the interactive Tauri login. Resolves with no value —
 *  the token lives in the backend keyring and never reaches the renderer. A rejection
 *  carries the verdict on `_refreshOutcome` (same object the queued subscribers get)
 *  so the interceptor can tell the three outcomes apart without re-classifying: the
 *  re-consent failure below is not an axios error and would classify as transient. */
async function _refreshScToken() {
    // EC15: Only one refresh in flight at a time.
    if (_isRefreshing) {
        // Return a promise that resolves when the in-flight refresh finishes.
        return new Promise((resolve, reject) => {
            _subscribeRefresh((token, err) => {
                if (err) reject(err);
                else resolve(token);
            });
        });
    }

    _isRefreshing = true;
    try {
        await _silentScRefresh();
    } catch (err) {
        const outcome = classifyRefreshError(err);
        if (outcome !== SC_EXPIRED) {
            // 503 / network / client timeout, or a require_session 401 from our own
            // stale SESSION_TOKEN after a sidecar restart. The stored SC login is
            // intact in every one of those cases, so this is not an auth failure —
            // deliberately not counted against the refresh-loop guard. Tagging is
            // object-only: module scope is strict mode, so a primitive rejection
            // would throw here, and an untagged one reads as transient anyway.
            if (err && typeof err === 'object') err._refreshOutcome = outcome;
            _isRefreshing = false;
            _drainRefreshQueue(null, err);
            throw err;
        }
        try {
            // Refresh token rejected or absent → the user has to consent again.
            if (!isTauri) {
                throw new Error('SoundCloud sign-in is only available in the desktop app.');
            }
            const tokens = await scLogin();
            await api.post('/api/soundcloud/auth-token', scAuthTokenBody(tokens), {
                _skipAuthRetry: true,
            });
        } catch (loginErr) {
            _refreshFailCount++;
            _isRefreshing = false;
            // Only here is the stored login actually gone: the backend answered
            // auth_expired (keyring already cleared) and re-consent then failed.
            // `invoke()` can reject with a bare string, so wrap it — the flag has to
            // survive to the interceptor, and it travels to the queued subscribers
            // on the same object.
            const expiredErr =
                loginErr && typeof loginErr === 'object' ? loginErr : new Error(String(loginErr));
            expiredErr._refreshOutcome = SC_EXPIRED;
            _drainRefreshQueue(null, expiredErr);
            throw expiredErr;
        }
    }
    _refreshFailCount = 0;
    _isRefreshing = false;
    _drainRefreshQueue(null, null);
}

// ─── REQUEST INTERCEPTOR ──────────────────────────────────────────────────────
api.interceptors.request.use(
    async (config) => {
        // Block on the bootstrap promise the first time through so any
        // call that fires before the IPC handshake / dev-token fetch
        // resolves still carries the Bearer header. After the first
        // await this is a microtask away from instant.
        try {
            await _bootstrapPromise;
        } catch (_err) {
            // Bootstrap failed → let the request go without auth so the
            // backend's 401 path fires consistently; the toast from
            // _bootstrap() already alerted the user.
        }
        const token = getSessionToken();
        if (token) {
            config.headers['Authorization'] = `Bearer ${token}`;
        }
        return config;
    },
    (error) => Promise.reject(error)
);

const recoverSession = createSessionRecovery({
    readToken: readCurrentToken,
    getToken: getSessionToken,
    adopt: adoptToken,
});

// ─── RESPONSE INTERCEPTOR ─────────────────────────────────────────────────────
api.interceptors.response.use(
    // ── Happy path ──────────────────────────────────────────────────────────
    (response) => response,

    // ── Error path ──────────────────────────────────────────────────────────
    async (error) => {
        const originalRequest = error.config;

        // EC6: Network abort / no response at all
        if (!error.response) {
            const isCancelled = axios.isCancel(error);
            if (!isCancelled) {
                console.error('[API] Network error / unreachable backend:', error.message);
            }
            return Promise.reject(error);
        }

        const { status } = error.response;

        // Our own bearer was refused: the backend was restarted from outside this page.
        // Take its new token and resend once. Also for _skipAuthRetry requests (the SC
        // refresh itself), and before the latch below, so a later restart lifts it.
        if (isSessionRejection(error) && !originalRequest._sessionRetried) {
            originalRequest._sessionRetried = true;
            let resend;
            try {
                resend = await recoverSession(originalRequest.headers?.Authorization);
            } catch (recoverErr) {
                console.error('[API] Not resent after the backend restart:', recoverErr);
                return Promise.reject(error);
            }
            if (resend) return api(originalRequest);
        }

        // EC7/EC15: 401 Unauthorized → attempt silent token refresh once.
        // _skipAuthRetry marks the refresh/login calls themselves: retrying those
        // here would recurse.
        if (status === 401 && !originalRequest._retried && !originalRequest._skipAuthRetry) {
            // Sent before a backend restart swapped the session token
            // (api/backendRestart.js): resend it with the new one.
            if (isStaleAuthHeader(originalRequest.headers?.Authorization)) {
                originalRequest._retried = true;
                return api(originalRequest);
            }

            // A SESSION_TOKEN that is still refused here is dead: the running backend
            // has no newer one (recoverSession above asked), so every later 401 would
            // buy the same failed refresh POST plus a log line.
            // MAX_REFRESH_FAILS does not cover this — it only counts failed
            // re-consents — so the flag set below is the latch. Escape is the app
            // restart the toast asks for, or a backend restart (it resets the latch).
            if (isAuthBootstrapFailed()) {
                return Promise.reject(error);
            }

            // EC15: Bail out if we've already failed MAX_REFRESH_FAILS times —
            // this breaks the infinite refresh loop.
            if (_refreshFailCount >= MAX_REFRESH_FAILS) {
                console.error('[API] Refresh loop threshold reached. Clearing SC session.');
                _refreshFailCount = 0;
                // Emit a custom DOM event so the UI can show the login screen.
                window.dispatchEvent(new CustomEvent('sc:auth-expired'));
                return Promise.reject(error);
            }

            originalRequest._retried = true; // guard: retry this request only once

            try {
                await _refreshScToken();
                // Re-send the original request now that the token is fresh.
                return api(originalRequest);
            } catch (refreshErr) {
                const outcome = refreshErr?._refreshOutcome;
                if (outcome === SESSION_DEAD) {
                    // Our own bearer is dead (sidecar restarted → new SESSION_TOKEN),
                    // which has nothing to do with SoundCloud. Same remedy and same
                    // toast id as a failed bootstrap, so the two can't stack up.
                    console.error('[API] Backend session token rejected — restart the app.');
                    setBootstrapFailed(true);
                    toast.error('Backend session expired. Restart the app.', {
                        duration: Infinity,
                        id: 'auth-bootstrap-failed',
                    });
                    return Promise.reject(error);
                }
                if (outcome !== SC_EXPIRED) {
                    // Renewal could not run: SoundCloud unreachable, network drop,
                    // timeout, 429. The stored login is untouched, so claiming
                    // "signed out" here would be a lie.
                    console.warn('[API] SoundCloud session renewal unavailable — try again.');
                    return Promise.reject(error);
                }
                // Genuinely signed out of SoundCloud → propagate the original 401
                window.dispatchEvent(new CustomEvent('sc:auth-expired'));
                return Promise.reject(error);
            }
        }

        // EC4/EC10: Pydantic validation error — FastAPI returns 422 with field-level detail.
        // Log the structured errors so they're visible in the browser DevTools console.
        if (status === 422) {
            const errs = error.response.data?.errors ?? [];
            console.error(
                `[API] Validation error on ${originalRequest?.url}:`,
                errs.length
                    ? errs.map((e) => `${e.field.join('.')} → ${e.message}`).join(', ')
                    : error.response.data
            );
        }

        // EC10: 400 Bad Request — log the backend-provided reason so it's immediately visible.
        if (status === 400) {
            console.error(
                `[API] 400 Bad Request on ${originalRequest?.url}:`,
                error.response.data?.detail ?? error.response.data
            );
        }

        // EC4: SoundCloud API rate limit surfaced from backend as 429
        if (status === 429) {
            console.warn('[API] Rate limited (429). Retry after cooldown.');
        }

        // EC5: SoundCloud is down (502/503 from our backend proxying a 500 SC error)
        if (status >= 500) {
            console.error(`[API] Server error ${status}:`, error.response.data?.detail);
        }

        return Promise.reject(error);
    }
);

// ─── AbortController helpers ──────────────────────────────────────────────────

/** Create a manually-cancellable token (use in useEffect cleanup). */
export function createCancelToken() {
    const controller = new AbortController();
    return { signal: controller.signal, cancel: () => controller.abort() };
}

/** Cancellable GET — returns {promise, cancel}. */
export function cancellableGet(url, config = {}) {
    const controller = new AbortController();
    const promise = api.get(url, { ...config, signal: controller.signal });
    return { promise, cancel: () => controller.abort() };
}

/** Cancellable POST — returns {promise, cancel}. */
export function cancellablePost(url, data, config = {}) {
    const controller = new AbortController();
    const promise = api.post(url, data, { ...config, signal: controller.signal });
    return { promise, cancel: () => controller.abort() };
}

// ─── Library track list ───────────────────────────────────────────────────────

/**
 * Every library track without beatGrid, Cues, positionMarks and phrases
 * (`light=true`, app/main.py `_LIGHT_DROP_FIELDS`). The full list is ~140 MB
 * for 4760 tracks and overruns the 10 s timeout; light is ~3 MB. No list view
 * reads those fields — a view that needs them loads the one track.
 */
export function fetchLibraryTracks(config = {}) {
    return api.get('/api/library/tracks', {
        ...config,
        params: { ...config.params, light: true },
    });
}

/**
 * Rekordbox beat grid of one track, `[{ time (s), bpm, beat }]` — a saved
 * editor grid wins over the library's. `[]` when the track has none. The
 * editors load it per track because the light list leaves `beatGrid` out.
 */
export async function fetchTrackBeatGrid(trackId, config = {}) {
    const res = await api.get(`/api/track/${encodeURIComponent(trackId)}/beatgrid`, config);
    return Array.isArray(res.data) ? res.data : [];
}

// ─── Rekordbox XML export ─────────────────────────────────────────────────────

// The route answers 400 for these and for control characters instead of
// stripping them (app/main.py `_ILLEGAL_FILENAME_CHARS`); a reserved device
// name would not open on Windows.
const XML_FILENAME_ILLEGAL = /[<>:"/\\|?*]/g;
const XML_FILENAME_RESERVED = /^(con|prn|aux|nul|com\d|lpt\d)$/i;
// The route builds the file synchronously: the whole 5041-track library
// (265 MB XML) took 12-20 s on 2026-11-25, past the 10 s default, so the
// toast said "failed" while the backend went on writing the file.
const XML_EXPORT_TIMEOUT_MS = 300_000;

function xmlExportFilename(name) {
    const base = Array.from(String(name || ''), (ch) => (ch < ' ' ? '_' : ch))
        .join('')
        .replace(XML_FILENAME_ILLEGAL, '_')
        .trim()
        .replace(/[. ]+$/, '');
    if (!base) return 'rekordbox_export.xml';
    return `${XML_FILENAME_RESERVED.test(base) ? `${base}_` : base}.xml`;
}

/**
 * Write Rekordbox XML into the backend's `exports/` folder (`POST /api/rekordbox/export`).
 * `node` = a playlist-tree node (playlist, smart playlist, or folder with its subtree),
 * written as `<node name>.xml`; without it the whole library goes to
 * `rekordbox_export.xml` with every playlist. Resolves to the route's body:
 * `{path, exported, skipped_streaming, playlist, playlists, message}`.
 */
export async function exportRekordboxXml(node = null) {
    if (node) {
        const res = await api.post(
            '/api/rekordbox/export',
            { playlist_id: String(node.ID), filename: xmlExportFilename(node.Name) },
            { timeout: XML_EXPORT_TIMEOUT_MS }
        );
        return res.data;
    }
    const res = await api.post(
        '/api/rekordbox/export',
        { whole_library: true },
        { timeout: XML_EXPORT_TIMEOUT_MS }
    );
    return res.data;
}

/** One-line toast text for an `exportRekordboxXml` result. */
export function rekordboxXmlExportSummary(data) {
    const count = (n, what) => `${n} ${what}${n === 1 ? '' : 's'}`;
    let text = `Exported ${count(data.exported, 'track')}`;
    if (data.playlists > 0) text += ` and ${count(data.playlists, 'playlist')}`;
    text += ` as Rekordbox XML: ${data.path}`;
    if (data.skipped_streaming > 0) {
        text += ` (${count(data.skipped_streaming, 'streaming track')} without a local file skipped)`;
    }
    return text;
}

export default api;
export { API_BASE_URL };
