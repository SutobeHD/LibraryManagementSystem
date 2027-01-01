/**
 * Loads a list again when the backend did not answer in time.
 *
 * Right after a start the backend reads beat grids for minutes, and a list request can run
 * into its timeout then. A view asks once per opened library, so without another try it
 * would stay empty ("0 TRACKS") although the library is open.
 */
import {
    LIBRARY_LIST_ATTEMPTS,
    LIBRARY_LIST_RETRY_DELAY_MS,
    LIBRARY_LIST_TIMEOUT_MS,
} from '../config/constants.js';

/** No answer (timeout, connection lost) or a server error; a 4xx stays the same next time. */
const canRetry = (err) => {
    if (err?.code === 'ERR_CANCELED') return false;
    const status = err?.response?.status;
    return status === undefined || status >= 500;
};

/**
 * @param {(config: {timeout: number}) => Promise<any>} load starts one request; the config
 *   goes to axios
 * @param {object} [options]
 * @param {() => boolean} [options.isCurrent] false once nobody waits for the answer any more
 *   (view closed, other library, newer request)
 * @param {(ms: number) => Promise<void>} [options.sleep] injectable for tests
 * @returns {Promise<any>} the answer, or `null` when it is not wanted any more
 * @throws the last error once every attempt failed
 */
export async function loadWithRetry(load, { isCurrent = () => true, sleep } = {}) {
    const wait = sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    for (let attempt = 1; ; attempt += 1) {
        try {
            const res = await load({ timeout: LIBRARY_LIST_TIMEOUT_MS });
            return isCurrent() ? res : null;
        } catch (err) {
            if (!isCurrent()) return null;
            if (attempt >= LIBRARY_LIST_ATTEMPTS || !canRetry(err)) throw err;
        }
        await wait(LIBRARY_LIST_RETRY_DELAY_MS);
        if (!isCurrent()) return null;
    }
}

/** Like `loadWithRetry`, for a route that answers with a list; anything else is a failure. */
export async function loadListWithRetry(load, options) {
    const res = await loadWithRetry(load, options);
    if (res === null) return null;
    if (!Array.isArray(res.data)) throw new Error('unexpected answer from the backend');
    return res.data;
}
