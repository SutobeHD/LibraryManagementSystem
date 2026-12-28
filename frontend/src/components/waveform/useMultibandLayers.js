// Owns the slave WaveSurfers that render the LOW/MID/HIGH bands from precomputed peaks.
import { useEffect, useRef } from 'react';
import { log } from '../../utils/log';
import { createFrameLoop, followPlayer } from './frameLoop.js';

// RGB: strong but not neon — screen blending brightens them. 3Band: classic Rekordbox
// Blue (Low) + Amber (Mid) + White (High).
const BAND_COLORS = {
    rgb: {
        low: 'rgba(210, 0, 0, 1.0)',
        mid: 'rgba(0, 190, 0, 1.0)',
        high: 'rgba(0, 80, 255, 1.0)',
    },
    '3band': {
        low: 'rgba(0, 100, 255, 1.0)',
        mid: 'rgba(255, 160, 0, 1.0)',
        high: 'rgba(255, 255, 255, 1.0)',
    },
};

const MASTER_VISIBLE = {
    waveColor: 'rgba(59, 130, 246, 0.8)',
    progressColor: 'rgba(59, 130, 246, 0.8)',
    cursorColor: 'rgba(255, 255, 255, 0.5)',
};
// Master stays on top for interaction + cursor, its own waveform is hidden under the bands.
const MASTER_HIDDEN = {
    waveColor: 'transparent',
    progressColor: 'transparent',
    cursorColor: 'rgba(255, 255, 255, 0.5)',
};

const SLAVE_OPTIONS = {
    height: 128,
    cursorColor: 'transparent',
    interact: false,
    hideScrollbar: true,
    autoScroll: false,
    autoCenter: false,
    fillParent: false,
    barWidth: undefined,
};

// Owns the slave WaveSurfer instances that render the LOW/MID/HIGH bands, plus the frame loop
// that keeps their scroll & time aligned with the master wavesurfer. The loop runs only while the
// master plays and the view is `active`; a paused master costs one frame per change.
//
// `bandPeaks` = { low, mid, high: Float32Array, duration } — precomputed envelopes (backend
// /api/audio/waveform). Slaves render them directly via load('', peaks, duration): no audio
// fetch, no decode. While peaks are pending the slaves are torn down (no stale bands from the
// previous track); with `bandsUnavailable` (or mode 'blue') the master shows its own waveform.
export default function useMultibandLayers({
    wavesurfer,
    waveLowRef,
    waveMidRef,
    waveHighRef,
    visualMode,
    bandPeaks,
    bandsUnavailable,
    zoom,
    active = true,
}) {
    const wsLow = useRef(null);
    const wsMid = useRef(null);
    const wsHigh = useRef(null);
    const masterHiddenRef = useRef(false);
    const zoomRef = useRef(zoom);
    const activeRef = useRef(active);
    const followerRef = useRef(null);

    // Hidden view: no frames. Shown again: one sync, and the loop if it plays.
    useEffect(() => {
        activeRef.current = active;
        followerRef.current?.update();
    }, [active]);

    // Sync zoom to slaves when state changes (declared first so zoomRef is fresh below)
    useEffect(() => {
        zoomRef.current = zoom;
        [wsLow, wsMid, wsHigh].forEach((ws) => {
            if (ws.current && !ws.current.isDestroyed && ws.current.getDecodedData()) {
                ws.current.zoom(zoom);
            }
        });
    }, [zoom]);

    useEffect(() => {
        const master = wavesurfer.current;
        if (!master) return;

        const cleanupSlaves = () => {
            wsLow.current?.destroy();
            wsLow.current = null;
            wsMid.current?.destroy();
            wsMid.current = null;
            wsHigh.current?.destroy();
            wsHigh.current = null;
        };
        // setOptions() re-renders the whole master waveform — only call it on an actual change.
        const setMasterHidden = (hidden) => {
            if (masterHiddenRef.current === hidden) return;
            masterHiddenRef.current = hidden;
            master.setOptions(hidden ? MASTER_HIDDEN : MASTER_VISIBLE);
        };

        const colors = BAND_COLORS[visualMode];
        if (!colors || bandsUnavailable) {
            cleanupSlaves();
            setMasterHidden(false);
            return;
        }
        if (!bandPeaks || !waveLowRef.current || !waveMidRef.current || !waveHighRef.current) {
            cleanupSlaves();
            return;
        }

        let cancelled = false;
        let follower = null;

        const initLayers = async () => {
            const WaveSurfer = (await import('wavesurfer.js')).default;
            if (cancelled || master.isDestroyed) return;
            cleanupSlaves();
            setMasterHidden(true);

            // Aligns time + scroll of the slaves with the master.
            const syncSlaves = () => {
                const m = wavesurfer.current;
                if (!m || m.isDestroyed) return;
                const scrollEl = m.getWrapper()?.parentElement;
                const dur = m.getDuration();
                if (!scrollEl || !(dur > 0)) return;
                const time = m.getCurrentTime();

                // Smooth centering only during playback — a paused view stays where the user put it
                if (m.isPlaying()) {
                    const totalWidth = scrollEl.scrollWidth;
                    const containerWidth = scrollEl.clientWidth;
                    const targetScroll = (time / dur) * totalWidth - containerWidth / 2;
                    scrollEl.scrollLeft = Math.max(
                        0,
                        Math.min(targetScroll, totalWidth - containerWidth)
                    );
                }

                const scroll = scrollEl.scrollLeft;
                [wsLow, wsMid, wsHigh].forEach((ws) => {
                    if (!ws.current || ws.current.isDestroyed) return;
                    if (Math.abs(ws.current.getCurrentTime() - time) > 0.05) {
                        ws.current.setTime(time);
                    }
                    const childScroll = ws.current.getWrapper()?.parentElement;
                    if (childScroll && childScroll.scrollLeft !== scroll) {
                        childScroll.scrollLeft = scroll;
                    }
                });
            };
            const loop = createFrameLoop({
                step: syncSlaves,
                request: (callback) => requestAnimationFrame(callback),
                cancel: (id) => cancelAnimationFrame(id),
            });

            const make = (container, color, peaks) => {
                const ws = WaveSurfer.create({
                    ...SLAVE_OPTIONS,
                    minPxPerSec: zoomRef.current,
                    container,
                    waveColor: color,
                    progressColor: color,
                });
                // A slave (re)draws on its own: first render, zoom, container resize. Only then
                // does it have the width to take over the master's scroll position.
                ws.on('redrawcomplete', () => {
                    if (!cancelled && activeRef.current) loop.once();
                });
                ws.load('', [peaks], bandPeaks.duration).catch((e) =>
                    log.warn('[useMultibandLayers] band render failed', e)
                );
                return ws;
            };
            wsLow.current = make(waveLowRef.current, colors.low, bandPeaks.low);
            wsMid.current = make(waveMidRef.current, colors.mid, bandPeaks.mid);
            wsHigh.current = make(waveHighRef.current, colors.high, bandPeaks.high);

            follower = followPlayer(master, loop, () => activeRef.current);
            followerRef.current = follower;
        };

        initLayers();

        return () => {
            cancelled = true;
            follower?.dispose();
            followerRef.current = null;
            cleanupSlaves();
        };
    }, [visualMode, bandPeaks, bandsUnavailable, wavesurfer, waveLowRef, waveMidRef, waveHighRef]);
}
