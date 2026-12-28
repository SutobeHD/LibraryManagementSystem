// Data of the "Ähnliche Tracks" panel: the ranked list of one seed track and the sound scan
// (back-fill) it depends on. The list reloads by itself when the scan has new results.
import { useCallback, useEffect, useRef, useState } from 'react';

import api from '../../api/api';
import {
    SIMILAR_RESULT_LIMIT,
    SIMILAR_TIMEOUT_MS,
    TRACK_VECTOR_BACKFILL_ENDPOINT,
} from '../../config/constants';
import { useTaskPolling } from '../../hooks/useTaskPolling';
import { isScanRunning, needsReload, viewState } from './similarModel';

const NOTHING = { data: null, error: null, queriedAt: 0, storedAtQuery: 0 };

export function useSimilarTracks(seedId) {
    const [answer, setAnswer] = useState(NOTHING);
    const { data: scan, refresh: refreshScan } = useTaskPolling(TRACK_VECTOR_BACKFILL_ENDPOINT, {
        isActive: isScanRunning,
    });
    const scanRef = useRef(scan);
    scanRef.current = scan;
    // A slow answer for the previous seed must not replace the current one.
    const requestNo = useRef(0);

    const search = useCallback(
        async ({ quiet = false } = {}) => {
            const no = (requestNo.current += 1);
            const asked = { queriedAt: Date.now(), storedAtQuery: scanRef.current?.stored || 0 };
            if (!quiet) setAnswer(NOTHING);
            let next;
            try {
                const res = await api.get('/api/similar/local', {
                    params: { seed_track_id: seedId, limit: SIMILAR_RESULT_LIMIT },
                    timeout: SIMILAR_TIMEOUT_MS,
                });
                next = { data: res.data, error: null, ...asked };
            } catch (error) {
                next = { data: null, error, ...asked };
            }
            if (no === requestNo.current) setAnswer(next);
        },
        [seedId]
    );

    useEffect(() => {
        search();
        return () => {
            requestNo.current += 1;
        };
    }, [search]);

    const view = viewState(answer);
    const { queriedAt, storedAtQuery } = answer;
    useEffect(() => {
        if (needsReload({ status: scan, kind: view.kind, queriedAt, storedAtQuery })) {
            search({ quiet: true });
        }
    }, [scan, view.kind, queriedAt, storedAtQuery, search]);

    /** Scans the whole library, or only `trackIds`. Rejects with the axios error. */
    const startScan = useCallback(
        async (trackIds) => {
            try {
                await api.post(
                    TRACK_VECTOR_BACKFILL_ENDPOINT,
                    trackIds ? { track_ids: trackIds } : {}
                );
            } finally {
                refreshScan();
            }
        },
        [refreshScan]
    );

    const stopScan = useCallback(async () => {
        try {
            await api.post(`${TRACK_VECTOR_BACKFILL_ENDPOINT}/cancel`);
        } finally {
            refreshScan();
        }
    }, [refreshScan]);

    return { view, answer: answer.data, scan, search, startScan, stopScan };
}
