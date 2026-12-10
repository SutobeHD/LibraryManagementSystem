/**
 * Quality audit A-D — `/api/quality/*` (app/quality_audit/routes.py).
 *
 * Split out of api.js like metadata-fixer's client: the view is the only caller.
 * Mutations (scan, stop, override) carry the session bearer via the shared axios
 * instance; the spectrogram comes back as a blob because an <img> cannot send it
 * (the GET itself needs no session, but the blob keeps one code path).
 */
import api from './api';
import { QUALITY_PAGE_MAX } from '../config/constants';
import { fetchRowPages } from './qualityPages';

export const fetchQualityReport = (params = {}) =>
    api.get('/api/quality/report', { params }).then((r) => r.data);

// The first `count` rows of the filtered report, in pages of at most QUALITY_PAGE_MAX.
export const fetchQualityRows = (params, count) =>
    fetchRowPages((page) => fetchQualityReport({ ...params, ...page }), count, QUALITY_PAGE_MAX);

export const fetchQualityPlan = () => api.get('/api/quality/plan').then((r) => r.data);

export const fetchQualityStatus = () => api.get('/api/quality/status').then((r) => r.data);

export const startQualityScan = (body = {}) =>
    api.post('/api/quality/scan', body).then((r) => r.data);

export const stopQualityScan = () => api.post('/api/quality/stop').then((r) => r.data);

export const fetchQualityTrack = (id) =>
    api.get(`/api/quality/track/${encodeURIComponent(id)}`).then((r) => r.data);

export const setQualityOverride = (id, tier, note = '') =>
    api
        .post(`/api/quality/track/${encodeURIComponent(id)}/override`, { tier, note })
        .then((r) => r.data);

export const fetchSpectrogramBlob = (id, config = {}) =>
    api
        .get(`/api/quality/track/${encodeURIComponent(id)}/spectrogram.png`, {
            responseType: 'blob',
            ...config,
        })
        .then((r) => r.data);
