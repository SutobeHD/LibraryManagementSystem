/**
 * What the app knows about longer versions, once for every view: the EXT marks (track ID →
 * 'high' | 'medium' | 'confirmed') and the SoundCloud search. The search goes on in the backend while the
 * user changes views, so its progress is polled here and not in a component.
 *
 * `api`: { fetchBadges, fetchStatus, startScan, stopScan }. `timers` exists for tests.
 */
import { isRunning } from './extendedVersions.js';

const NO_BADGES = {};

export const createExtendedStore = ({
    api,
    pollMs,
    maxPollFailures,
    onError = () => {},
    timers = { set: (fn, ms) => setTimeout(fn, ms), clear: (id) => clearTimeout(id) },
}) => {
    // `version` goes up whenever the list of longer versions may have changed.
    let state = { badges: NO_BADGES, job: null, stopping: false, version: 0 };
    const listeners = new Set();
    let timer = null;
    let failures = 0;
    let loading = null; // the badge request under way
    let again = false; // something changed while it was
    let library = 0; // goes up when the library is closed: older answers are void
    let starts = 0; // goes up with every search started here, same reason

    const set = (patch) => {
        state = { ...state, ...patch };
        listeners.forEach((listener) => listener());
    };

    const readBadges = async () => {
        do {
            again = false;
            const asked = library;
            try {
                const badges = await api.fetchBadges();
                if (!again && asked === library) set({ badges });
            } catch (err) {
                onError('badges', err); // the old marks stay, the next change tries again
            }
        } while (again);
    };

    /** The hits changed: read the marks again and tell the views. One request at a time. */
    const changed = () => {
        set({ version: state.version + 1 });
        if (loading) again = true;
        else {
            loading = readBadges().finally(() => {
                loading = null;
            });
        }
        return loading;
    };

    const clearBadges = () => {
        again = false;
        library += 1;
        set({ badges: NO_BADGES });
    };

    const schedule = () => {
        timers.clear(timer);
        timer = timers.set(poll, pollMs);
    };

    const take = (job) => {
        const ended = isRunning(state.job) && !isRunning(job);
        // A restarted backend knows no search: the one shown has broken off.
        const next = job ?? (ended ? { ...state.job, state: 'failed' } : null);
        failures = 0;
        set({ job: next, stopping: isRunning(next) && state.stopping });
        if (isRunning(next)) schedule();
        if (ended) changed();
    };

    async function poll() {
        const asked = starts;
        try {
            const job = await api.fetchStatus();
            if (asked === starts) take(job);
        } catch (err) {
            if (asked !== starts) return;
            failures += 1;
            onError('status', err);
            if (!isRunning(state.job)) return;
            if (failures >= maxPollFailures) take(null);
            else schedule();
        }
    }

    return {
        subscribe: (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        getState: () => state,
        getBadge: (id) => state.badges[id] ?? null,
        changed,
        clearBadges,
        /** Picks up a search that already runs (after a reload of the window). */
        refreshJob: poll,
        /** Throws when the backend refuses, e.g. 409 while another search runs. */
        start: async (body) => {
            const job = await api.startScan(body);
            starts += 1;
            set({ stopping: false });
            // Started and ended between two answers: `take` must still see the end.
            if (!isRunning(state.job)) set({ job: { ...job, state: 'running' } });
            take(job);
        },
        stop: async () => {
            set({ stopping: true });
            try {
                await api.stopScan();
            } catch (err) {
                set({ stopping: false });
                throw err;
            }
        },
    };
};
