/**
 * React side of the longer-versions store (utils/extendedStore.js): one store for the app.
 */
import { useSyncExternalStore } from 'react';

import {
    fetchExtendedBadges,
    fetchExtendedStatus,
    startExtendedScan,
    stopExtendedScan,
} from '../api/extendedFinder';
import { EXTENDED_MAX_POLL_FAILURES, EXTENDED_POLL_MS } from '../config/constants';
import { createExtendedStore } from '../utils/extendedStore';
import { log } from '../utils/log';

export const extendedStore = createExtendedStore({
    api: {
        fetchBadges: fetchExtendedBadges,
        fetchStatus: fetchExtendedStatus,
        startScan: startExtendedScan,
        stopScan: stopExtendedScan,
    },
    pollMs: EXTENDED_POLL_MS,
    maxPollFailures: EXTENDED_MAX_POLL_FAILURES,
    // Quiet on purpose: a missing mark is no reason to interrupt the user.
    onError: (what, err) => log.warn(`[extended] ${what} failed`, err),
});

/** `{ badges, job, stopping, version }` */
export const useExtendedState = () =>
    useSyncExternalStore(extendedStore.subscribe, extendedStore.getState);

/** 'high' | 'medium' | 'confirmed' | null. Only the rows whose mark changed render again. */
export const useExtBadge = (trackId) =>
    useSyncExternalStore(extendedStore.subscribe, () => extendedStore.getBadge(trackId));
