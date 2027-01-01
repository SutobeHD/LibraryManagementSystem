// Restart the Python backend and move the UI over to the new process.
//
// Desktop app: the Rust supervisor owns the sidecar. `restart_backend` stops it,
// starts a new one and resolves once that one serves; the backend itself answers
// POST /api/system/restart with 409 there. Browser dev (and `tauri dev`, whose
// backend comes from `npm run dev:full`): the route re-execs the backend, which
// writes a new session token; we poll until it shows up and the backend answers.
// Either way the new token replaces the old one in the auth store, the
// "session expired" latch is reset and BACKEND_RESTARTED_EVENT tells the App to
// reload its library state.

import toast from 'react-hot-toast';

import api from './api';
import {
    BACKEND_EXITED_TOAST_ID,
    BACKEND_RESTARTED_EVENT,
    adoptToken,
    invokeTauri,
    isTauriWindow,
    readCurrentToken,
    switchToToken,
} from './sessionToken';
import { getSessionToken, setSessionToken } from '../store/authStore';
import {
    BACKEND_HEALTH_TIMEOUT_MS,
    BACKEND_WAIT_POLL_MS,
    BACKEND_WAIT_TIMEOUT_MS,
    TOAST_DURATION_LONG_MS,
} from '../config/constants';
import { pollUntil } from '../utils/pollUntil';

export { BACKEND_EXITED_TOAST_ID, BACKEND_RESTARTED_EVENT, isTauriWindow };

// Tauri event: the sidecar ended without being asked to (src-tauri/src/main.rs).
export const BACKEND_EXITED_EVENT = 'backend-exited';

const RESTART_TOAST_ID = 'backend-restart';
const NOT_STARTED_BY_APP = 'backend-not-started-by-app';
const WAIT_SECONDS = BACKEND_WAIT_TIMEOUT_MS / 1000;

// Error codes of the Rust command, in words. The Rust side checked that the port
// was free before it started the new backend, so an exit during the start is a
// crash, not a busy port.
const SUPERVISOR_ERRORS = {
    'restart-in-progress': 'A restart is already running.',
    'backend-port-busy':
        'Port 8000 is still taken by another program, so no new backend was started.',
    'backend-exited-during-start':
        'The new backend stopped while starting. The backend log says why.',
    'backend-start-timeout': `The new backend did not answer within ${WAIT_SECONDS} s.`,
};

async function answersHealth() {
    try {
        const res = await api.get('/api/system/health', { timeout: BACKEND_HEALTH_TIMEOUT_MS });
        return res.status === 200;
    } catch {
        // Not listening yet.
        return false;
    }
}

const WAIT = { intervalMs: BACKEND_WAIT_POLL_MS, timeoutMs: BACKEND_WAIT_TIMEOUT_MS };

/**
 * Resolves to `true` once the backend answers `/api/system/health`, `false` after
 * BACKEND_WAIT_TIMEOUT_MS. The desktop sidecar prints its session token seconds
 * before it listens, so a token alone does not mean requests get through.
 *
 * Also takes over the token of the backend that answered: in browser dev the page
 * reads /dev-token at module load, and a page opened before the backend runs got
 * the token file of the previous run (or none).
 */
export async function waitForBackend() {
    if (!(await pollUntil(answersHealth, WAIT))) return false;
    const token = await readCurrentToken();
    if (token && token !== getSessionToken()) switchToToken(token);
    return true;
}

// Desktop app: resolves with the new token once the new sidecar serves.
async function restartViaSupervisor() {
    await invokeTauri('restart_backend');
    const token = await readCurrentToken();
    if (!token) throw new Error('The new backend gave no session token.');
    return token;
}

// Backend without the desktop supervisor: the route re-execs it.
async function restartViaRoute() {
    // The token the running backend wrote; the re-exec'd one writes another.
    const before = (await readCurrentToken()) || getSessionToken();
    await api.post('/api/system/restart');
    const token = await pollUntil(async () => {
        const current = await readCurrentToken();
        return current && current !== before && (await answersHealth()) ? current : null;
    }, WAIT);
    if (!token) throw new Error(`The backend did not come back within ${WAIT_SECONDS} s.`);
    return token;
}

function describeError(err) {
    const detail = err?.response?.data?.detail; // 409 from the route
    if (typeof detail === 'string' && detail) return detail;
    const text = String(err?.message ?? err);
    return SUPERVISOR_ERRORS[text] ?? text;
}

async function runRestart() {
    toast.loading('Restarting backend…', { id: RESTART_TOAST_ID });
    try {
        let token;
        if (isTauriWindow()) {
            try {
                token = await restartViaSupervisor();
            } catch (err) {
                if (!String(err).includes(NOT_STARTED_BY_APP)) throw err;
                token = await restartViaRoute();
            }
        } else {
            token = await restartViaRoute();
        }
        // Not awaited: the library reload shows its own toast when it fails.
        adoptToken(token).catch((err) => console.error('[backendRestart]', err));
        toast.success('Backend restarted.', { id: RESTART_TOAST_ID });
        return true;
    } catch (err) {
        console.error('[backendRestart] restart failed', err);
        toast.error(`Backend restart failed: ${describeError(err)}`, {
            id: RESTART_TOAST_ID,
            duration: TOAST_DURATION_LONG_MS,
        });
        // A sidecar that came up after the wait gave up still printed its token:
        // take it, so the next request does not carry the old one.
        if (isTauriWindow()) {
            const token = await readCurrentToken();
            if (token) setSessionToken(token);
        }
        return false;
    }
}

let inFlight = null;

/**
 * Restart the backend; resolves to `true` once the UI talks to the new process.
 * Shows its own progress and result toasts. A call while one runs joins it.
 */
export function restartBackend() {
    if (!inFlight) {
        inFlight = runRestart().finally(() => {
            inFlight = null;
        });
    }
    return inFlight;
}
