import { useCallback, useEffect, useState } from 'react';
import api from '../../api/api';
import { TRACK_EDITOR_POLL_MS } from '../../config/constants';
import { isSettled, needsPoll } from './editorModel.js';

const IDLE = { id: null, status: 'loading', edits: null, message: '' };

/**
 * Cues, loops and grid of one track (`GET /api/track-edits/{id}`), asked again every
 * 3 s while the backend still loads them. `status` is 'loading' | 'ready' | 'error';
 * a library that is only starting up (503) stays 'loading' and says so in `message`.
 * `reload` starts over; `refresh` asks again and shows the old answer until the new one
 * is there, so a playing track plays on.
 */
export function useTrackEdits(trackId, active) {
    const [state, setState] = useState(IDLE);
    const [attempt, setAttempt] = useState(0);
    const reload = useCallback(() => {
        setState(IDLE);
        setAttempt((n) => n + 1);
    }, []);
    const refresh = useCallback(() => setAttempt((n) => n + 1), []);

    const current = state.id === trackId ? state : IDLE;
    // A settled answer is not asked for again when the page is shown again.
    const settled = isSettled(current, attempt);

    useEffect(() => {
        if (!trackId || !active || settled) return undefined;
        const controller = new AbortController();
        let timer = null;
        const ask = async () => {
            try {
                const res = await api.get(`/api/track-edits/${encodeURIComponent(trackId)}`, {
                    signal: controller.signal,
                });
                setState({
                    id: trackId,
                    attempt,
                    status: 'ready',
                    edits: res.data,
                    message: '',
                });
                if (needsPoll(res.data)) timer = setTimeout(ask, TRACK_EDITOR_POLL_MS);
            } catch (err) {
                if (controller.signal.aborted) return;
                const detail = err.response?.data?.detail;
                if (err.response?.status === 503 && detail !== 'no library is loaded') {
                    setState((last) =>
                        last.id === trackId && last.edits
                            ? last
                            : {
                                  id: trackId,
                                  attempt,
                                  status: 'loading',
                                  edits: null,
                                  message: 'Library is loading...',
                              }
                    );
                    timer = setTimeout(ask, TRACK_EDITOR_POLL_MS);
                    return;
                }
                console.error('[TrackEditor] cues and beatgrid not loaded', err);
                const reason = typeof detail === 'string' ? detail : err.message;
                setState({
                    id: trackId,
                    attempt,
                    status: 'error',
                    edits: null,
                    message: `Track could not be read: ${reason}`,
                });
            }
        };
        ask();
        return () => {
            controller.abort();
            clearTimeout(timer);
        };
        // `settled` ends the polling by itself: `ask` sets no timer then.
    }, [trackId, active, settled, attempt]);

    return { ...current, reload, refresh };
}
