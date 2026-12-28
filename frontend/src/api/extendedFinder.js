/**
 * Longer versions of the own tracks — `/api/extended/*` (app/extended_finder/routes.py).
 *
 * The GETs never go online. `startExtendedScan` searches SoundCloud in the background;
 * `decideExtended` only marks a hit, nothing is downloaded.
 */
import api from './api';
import { EXTENDED_LIST_TIMEOUT_MS, EXTENDED_PAGE_MAX } from '../config/constants';
import { fetchAllItems } from '../utils/extendedVersions';

const slow = { timeout: EXTENDED_LIST_TIMEOUT_MS };

const fetchPage = (params) =>
    api.get('/api/extended/candidates', { ...slow, params }).then((r) => r.data);

/** Every track with a longer version, also when that takes several requests. */
export const fetchExtendedList = (params = {}) =>
    fetchAllItems((page) => fetchPage({ ...params, ...page }), EXTENDED_PAGE_MAX);

/** One track with all its hits, dismissed ones included; `item.hits` may be empty. */
export const fetchExtendedTrack = (trackId) =>
    fetchPage({ track_id: String(trackId), include_dismissed: true }).then((data) => ({
        item: data.items[0],
        soundcloud: data.soundcloud,
    }));

export const fetchExtendedBadges = () =>
    api.get('/api/extended/badges', slow).then((r) => r.data.badges);

export const fetchExtendedStatus = () => api.get('/api/extended/status').then((r) => r.data.job);

export const startExtendedScan = (body = {}) =>
    api.post('/api/extended/scan', body).then((r) => r.data);

export const stopExtendedScan = () => api.post('/api/extended/stop').then((r) => r.data);

/** `decision`: 'accept' | 'dismiss'; `undo` takes the earlier answer back. */
export const decideExtended = (trackId, hit, decision, undo = false) =>
    api
        .post(
            `/api/extended/${decision}`,
            { track_id: String(trackId), source: hit.source, source_id: hit.source_id, undo },
            slow
        )
        .then((r) => r.data);

/** The library row of a hit, for the player. */
export const fetchLibraryRow = (trackId) =>
    api.get(`/api/track/${encodeURIComponent(trackId)}`).then((r) => r.data);
