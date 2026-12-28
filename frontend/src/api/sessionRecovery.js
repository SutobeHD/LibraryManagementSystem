/**
 * sessionRecovery — carry on after the backend was restarted from outside the UI.
 *
 * Every backend start writes a new session token (app/auth.py), so an open page that
 * did not restart the backend itself still sends the old one and `require_session`
 * answers 401. Before giving the session up, the axios interceptor (api.js) asks here
 * for the token of the backend that runs now and resends the request with it.
 *
 * No axios, DOM or toast in here, so the rules are testable in plain node; the real
 * token source and store come in through `createSessionRecovery` (see sessionToken.js).
 */

const HTTP_UNAUTHORIZED = 401;
/** What `require_session` answers (app/auth.py). SoundCloud 401s say `auth_expired`. */
export const SESSION_REJECTED_DETAIL = 'Unauthorized';

/** True when our own bearer was refused, false for a SoundCloud 401 or any other error. */
export function isSessionRejection(error) {
    const response = error?.response;
    return (
        response?.status === HTTP_UNAUTHORIZED && response.data?.detail === SESSION_REJECTED_DETAIL
    );
}

const bearer = (token) => (token ? `Bearer ${token}` : '');

/**
 * @param {object} deps
 * @param {() => Promise<string>} deps.readToken - token of the running backend, '' if none.
 * @param {() => string} deps.getToken - token the UI uses now.
 * @param {(token: string) => Promise<void>} deps.adopt - switch the UI to a new token;
 *   resolves once the backend is back in the UI's library mode, rejects if that failed.
 * @returns {(sentHeader?: string) => Promise<boolean>} Called with the Authorization
 *   header of a refused request. `true`: resend it. `false`: there is no newer token.
 *   Rejects when `adopt` did: a resend could then write to the wrong library.
 */
export function createSessionRecovery({ readToken, getToken, adopt }) {
    let running = null; // { replacing: header value being replaced, done: Promise<boolean> }

    const run = async () => {
        const token = await readToken();
        if (!token || token === getToken()) return false;
        await adopt(token);
        return true;
    };

    return async function recoverSession(sentHeader = '') {
        if (running) {
            // Requests with the old token share the one run. `adopt` itself sends
            // requests with the new token; waiting here would block them on themselves.
            return sentHeader === running.replacing ? running.done : false;
        }
        const current = bearer(getToken());
        if (sentHeader !== current) return true; // sent before the token was replaced
        const done = run().finally(() => {
            running = null;
        });
        running = { replacing: current, done };
        return done;
    };
}
