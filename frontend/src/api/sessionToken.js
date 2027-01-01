// Where the session token of the running backend comes from, and what the UI does
// when it changes. Used by api.js (a 401 after a restart from outside) and by
// backendRestart.js (a restart the UI asked for). Must not import api.js.

import toast from 'react-hot-toast';

import { getSessionToken, setBootstrapFailed, setSessionToken } from '../store/authStore';

// DOM event on window after the UI switched to a restarted backend. A listener that
// first has to put the backend back into the UI's state passes its promise to
// `event.detail.waitFor`; it resolves to `false` when that failed.
export const BACKEND_RESTARTED_EVENT = 'lms:backend-restarted';
// Toast id of the "backend stopped" hint; a successful restart closes it.
export const BACKEND_EXITED_TOAST_ID = 'backend-exited';

export function isTauriWindow() {
    return !!(window.__TAURI_INTERNALS__ || window.__TAURI_METADATA__ || window.__TAURI__);
}

export async function invokeTauri(command) {
    const { invoke } = await import('@tauri-apps/api/core');
    return invoke(command);
}

// The token of the backend that runs now, or '' while there is none yet.
export async function readCurrentToken() {
    try {
        if (isTauriWindow()) return String((await invokeTauri('get_session_token')) || '');
        const resp = await fetch('/dev-token', { credentials: 'omit' });
        return resp.ok ? (await resp.text()).trim() : '';
    } catch {
        // token-not-ready / backend still starting: the caller asks again.
        return '';
    }
}

/** Requests carry `token` from now on; the "session expired" latch and its toast go. No event. */
export function switchToToken(token) {
    setSessionToken(token);
    setBootstrapFailed(false);
    toast.dismiss('auth-bootstrap-failed');
}

/**
 * Use `token` from now on, lift the "session expired" latch and tell the App.
 * Resolves once every listener is done, rejects if one could not restore its state.
 */
export async function adoptToken(token) {
    const known = token === getSessionToken();
    switchToToken(token);
    toast.dismiss(BACKEND_EXITED_TOAST_ID);
    if (known) return; // a 401 during the restart already switched the UI over
    const waits = [];
    window.dispatchEvent(
        new CustomEvent(BACKEND_RESTARTED_EVENT, {
            detail: { waitFor: (promise) => waits.push(promise) },
        })
    );
    if ((await Promise.all(waits)).includes(false)) {
        throw new Error('The library did not reload after the backend restart.');
    }
}
