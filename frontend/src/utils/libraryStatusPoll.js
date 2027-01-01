/**
 * How often the app asks GET /api/library/status while no library is loaded, and when an
 * answer counts as news.
 *
 * Pure (timers injectable) so node:test can drive it; main.jsx owns the state.
 */

import {
    LIBRARY_STATUS_IDLE_INTERVAL_MS,
    LIBRARY_STATUS_INTERVAL_MS,
} from '../config/constants.js';

// The backend keeps the last "Loading: <playlist>" text when a load fails half-way. The same
// text for this many answers in a row (1 min at the fast cadence) no longer counts as a load.
export const SAME_LOADING_TEXT_LIMIT = 60;

/** `prev` when `next` says the same in every field, so React has nothing to render. */
export const sameStatus = (prev, next) => {
    if (!prev || !next) return next;
    const keys = Object.keys(next);
    const equal =
        keys.length === Object.keys(prev).length &&
        keys.every((key) => Object.hasOwn(prev, key) && Object.is(prev[key], next[key]));
    return equal ? prev : next;
};

/** Fast while the loading overlay is up or the backend reports a load, else slow. */
export const statusPollDelay = ({ isInitialLoading, loadRunning = false }) =>
    isInitialLoading || loadRunning ? LIBRARY_STATUS_INTERVAL_MS : LIBRARY_STATUS_IDLE_INTERVAL_MS;

/**
 * Only the slow stage rests while the window is hidden. The desktop window starts invisible,
 * and the overlay goes away only through this poll: the fast stage never rests.
 */
export const skipStatusPoll = ({ hidden, delay }) => hidden && delay > LIBRARY_STATUS_INTERVAL_MS;

/**
 * Asks again and again until the returned function is called. `check()` resolves to the
 * status, or to nothing when the request failed. The next round never waits for a slow
 * answer, so one hanging request cannot stop the poll.
 */
export function startStatusPoll({
    check,
    isInitialLoading,
    isHidden = () => document.hidden,
    setTimer = (fn, ms) => setTimeout(fn, ms),
    clearTimer = (id) => clearTimeout(id),
}) {
    let stopped = false;
    let timer = null;
    let loading = false; // the backend says itself that a load or reload runs
    let loadingText = '';
    let repeats = 0;

    const delay = () =>
        statusPollDelay({
            isInitialLoading,
            loadRunning:
                loading || (loadingText.startsWith('Loading') && repeats < SAME_LOADING_TEXT_LIMIT),
        });

    const arm = (ms) => {
        clearTimer(timer);
        timer = setTimer(tick, ms);
    };

    async function tick() {
        const before = delay();
        arm(before);
        if (skipStatusPoll({ hidden: isHidden(), delay: before })) return;
        const status = await check();
        if (stopped || !status) return;
        loading = Boolean(status.loading);
        const text = String(status.loading_current_item ?? '');
        repeats = text === loadingText ? repeats + 1 : 0;
        loadingText = text;
        if (delay() < before) arm(delay()); // a load has begun: do not sit out the slow round
    }

    // The first question comes soon in both stages: right after a mode change or a backend
    // restart the library is often there within a second.
    arm(LIBRARY_STATUS_INTERVAL_MS);
    return () => {
        stopped = true;
        clearTimer(timer);
    };
}
