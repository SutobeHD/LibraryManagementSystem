/**
 * The state behind the SoundCloud account chip (main.jsx), apart from React and axios.
 *
 * "Signed out" comes only from the sc:auth-expired event of api.js: it is sent before the
 * request fails, and only when the stored login is really gone. A failed request alone,
 * also a 401 whose renewal could not run, says nothing about the login.
 */

export const SC_CHECKING = 'checking'; // no answer yet
export const SC_SIGNED_IN = 'signed-in';
export const SC_SIGNED_OUT = 'signed-out'; // nobody was signed in since the page opened
export const SC_LOGIN_EXPIRED = 'login-expired'; // somebody was
export const SC_UNAVAILABLE = 'unavailable'; // busy or not reachable, `user` stays

/**
 * @param {object} deps
 * @param {() => Promise<object|undefined>} deps.fetchUser - the account, rejects on an error
 * @param {() => Promise<void>} deps.signIn - the login window, then the tokens to the backend
 * @param {() => void} deps.onSignedIn - has to lead to `changed()` while the chip is there
 * @param {(err: unknown) => void} deps.onSignInFailed
 */
export function createScAccount({ fetchUser, signIn, onSignedIn, onSignInFailed }) {
    let state = { status: SC_CHECKING, user: null, loggingIn: false };
    let wasSignedIn = false;
    let lastLoad = 0;
    let expiries = 0;
    const listeners = new Set();

    const set = (patch) => {
        state = { ...state, ...patch };
        listeners.forEach((listener) => listener());
    };
    const isSignedOut = () => state.status === SC_SIGNED_OUT || state.status === SC_LOGIN_EXPIRED;

    /** Somebody signed in, so "signed out" is no longer true, also when /me does not answer now. */
    const markSignedIn = () => {
        wasSignedIn = true;
        if (isSignedOut()) set({ status: SC_CHECKING });
    };

    const load = async () => {
        const id = ++lastLoad;
        const expiriesBefore = expiries;
        const user = await fetchUser().catch(() => null);
        if (id !== lastLoad) return; // a newer load answers
        if (user) {
            wasSignedIn = true;
            set({ status: SC_SIGNED_IN, user });
        } else if (expiries === expiriesBefore && !isSignedOut()) {
            set({ status: SC_UNAVAILABLE });
        }
    };

    return {
        getState: () => state,
        subscribe: (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        load,
        /** sc:auth-changed */
        changed: () => {
            markSignedIn();
            return load();
        },
        /** sc:auth-expired: the stored login is gone. */
        expired: () => {
            expiries++;
            set({ status: wasSignedIn ? SC_LOGIN_EXPIRED : SC_SIGNED_OUT, user: null });
        },
        logIn: async () => {
            if (state.loggingIn) return;
            set({ loggingIn: true });
            try {
                await signIn();
            } catch (err) {
                onSignInFailed(err);
                return;
            } finally {
                set({ loggingIn: false });
            }
            markSignedIn(); // the chip may be gone by now, then nobody calls `changed()`
            onSignedIn();
        },
    };
}
