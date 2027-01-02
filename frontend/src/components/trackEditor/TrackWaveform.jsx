import React, {
    forwardRef,
    useCallback,
    useEffect,
    useImperativeHandle,
    useMemo,
    useRef,
    useState,
    useSyncExternalStore,
} from 'react';
import computeBeats from '../waveform/computeBeats';
import useWaveSurfer from '../waveform/useWaveSurfer';
import WaveformCanvas from '../waveform/WaveformCanvas';
import { TRACK_EDITOR_ZOOM_STEPS } from '../../config/constants';
import { log } from '../../utils/log';
import { drawMarkers, namesThatFit } from './cueMarkers';
import { engineOut, leavesLoop, loopEdgeAt, nearestBeat } from './loopModel';
import { createMetronome } from './metronome';
import { anchorScroll, wheelNotch, zoomStep } from './wheelZoom';

const OVERVIEW_PX = 48;
// Detail container border; the scrollbar is measured once it is there.
const FRAME_PX = 1;
const SCROLLBAR_PX = 17;
const MIN_WAVE_PX = 80;
const RESIZE_SETTLE_MS = 80;
const JUMP_S = 0.25;
const LOOP_ON = 'rgba(232, 164, 42, 0.22)';
const LOOP_OFF = 'rgba(232, 164, 42, 0.08)';
const NOOP = () => {};

const latestRef = (ref, value) => {
    ref.current = value;
};

/**
 * Overview and main wave of one track, on the engine of the Ranking wave
 * (useWaveSurfer + WaveformCanvas) without its editing. Mount it with a `key` per
 * track: a switch destroys the player, its buffer and its AudioContext.
 *
 * `tempoAt(seconds)` is the BPM of the grid there, `bpm` the one of a track without.
 * `metronome` clicks on the beats while it plays.
 * `loop` (loopModel.js) repeats while it is on; every jump out of it, also one made here,
 * switches it off and calls `onLoopOff`. `onJump(marker)` is a click on a cue's handle,
 * `onMove(marker, time)` the release of a drag, `onEdge(marker, 'in' | 'out', time)` that of
 * a loop edge. `onZoomTo(zoom)` asks for another zoom: Ctrl+wheel, around the pointer.
 */
const TrackWaveform = forwardRef(function TrackWaveform(
    {
        path,
        grid,
        bpm,
        tempoAt,
        markers,
        loop,
        zoom,
        volume,
        follow,
        quantize,
        metronome,
        autoplay,
        playhead,
        notice,
        onPlaying,
        onReady,
        onFollowOff,
        onLoopOff,
        onJump,
        onMove,
        onEdge,
        onZoomTo,
        onRetry,
    },
    ref
) {
    const wavesurfer = useRef(null);
    const overviewWs = useRef(null);
    const waveformRef = useRef(null);
    const overviewRef = useRef(null);
    const beatCanvasRef = useRef(null);
    const waveLowRef = useRef(null);
    const waveMidRef = useRef(null);
    const waveHighRef = useRef(null);
    const originalBufferRef = useRef(null);
    const isMountedRef = useRef(true);
    const autoplayRef = useRef(autoplay);
    const isQuantizedRef = useRef(quantize);
    const beatsRef = useRef([]);
    const loopInRef = useRef(null);
    const loopOutRef = useRef(null);
    const isLoopingRef = useRef(false);
    const onPlayPauseRef = useRef(null);
    const followRef = useRef(follow);
    const zoomRef = useRef(zoom);
    // The zoom asked for, ahead of `zoom` while the wheel turns on.
    const wantedZoomRef = useRef(zoom);
    // `{ time, x, zoom }`: where that time has to be once the wave is drawn at `zoom`.
    const anchorRef = useRef(null);
    const callbacksRef = useRef({});
    const boxRef = useRef(null);
    const viewportRef = useRef(null);
    const drawnRef = useRef(null);
    const loopRef = useRef(loop);
    const draggingRef = useRef(false);
    const metronomeRef = useRef(null);
    // Before every jump: the engine would else pull it back into the loop.
    const leaveLoop = useCallback((time) => {
        if (!isLoopingRef.current || !leavesLoop(loopRef.current, time)) return;
        isLoopingRef.current = false;
        callbacksRef.current.onLoopOff?.();
    }, []);

    // The hook applies a zoom prop at once, and wavesurfer throws while nothing is
    // loaded: it only gets the first value, later ones are applied below.
    const [firstZoom] = useState(zoom);
    const [fullTrack] = useState(() => ({ path }));
    const [duration, setDuration] = useState(0);
    const [loading, setLoading] = useState(true);
    const [ready, setReady] = useState(false);
    const [error, setError] = useState('');
    // The hook reports load errors as toasts; here they stay on the wave.
    const errorSink = useMemo(() => ({ error: setError }), []);

    const beats = useMemo(
        // Without a real grid computeBeats would invent an even one.
        () => (grid.length ? computeBeats(grid, bpm || grid[0].bpm, duration) : []),
        [grid, bpm, duration]
    );

    // How many lines fit. In whole BPM: a grid that follows a drummer has another tempo at
    // every beat, and each new number draws all lines again.
    const tempo = useSyncExternalStore(playhead.subscribe, () =>
        Math.round(tempoAt(playhead.getTime()))
    );

    useEffect(() => {
        latestRef(beatsRef, beats);
        latestRef(isQuantizedRef, quantize);
        latestRef(followRef, follow);
        latestRef(onPlayPauseRef, (now) => {
            // An autoplay starts before the volume effect below has run.
            if (now) wavesurfer.current?.setVolume(volume);
            onPlaying(now);
        });
        latestRef(callbacksRef, {
            onReady,
            onFollowOff,
            onLoopOff,
            onJump,
            onMove,
            onEdge,
            onZoomTo,
        });
    });

    useEffect(() => {
        latestRef(loopRef, loop);
        latestRef(loopInRef, loop.in);
        latestRef(loopOutRef, loop.out === null ? null : engineOut(loop, duration));
        latestRef(isLoopingRef, loop.on);
    }, [loop, duration]);

    // Declared before useWaveSurfer: its cleanup drops the instances, so they are
    // picked up here first and emptied after it. wavesurfer closes neither the
    // AudioContext nor its canvases, and a page that switches tracks piles them up.
    useEffect(() => {
        isMountedRef.current = true;
        return () => {
            isMountedRef.current = false;
            const ws = wavesurfer.current;
            if (!ws) return;
            const player = ws.getMediaElement();
            const canvases = [ws, overviewWs.current]
                .filter(Boolean)
                .flatMap((w) => [...w.getWrapper().querySelectorAll('canvas')]);
            setTimeout(() => {
                canvases.forEach((c) => {
                    c.width = 0;
                });
                if (!player.audioContext) return;
                player.buffer = null;
                player.bufferNode = null;
                player.audioContext
                    .close()
                    .catch((e) => log.debug('[TrackEditor] AudioContext close failed', e));
            }, 0);
            originalBufferRef.current = null;
        };
    }, []);

    useWaveSurfer({
        wavesurfer,
        overviewWs,
        waveformRef,
        overviewRef,
        originalBufferRef,
        isMountedRef,
        isPlayingExternalRef: autoplayRef,
        isQuantizedRef,
        beatsRef,
        loopInRef,
        loopOutRef,
        isLoopingRef,
        onPlayPauseRef,
        fullTrack,
        blobUrl: null,
        streaming: false,
        isVisible: true,
        simpleMode: false,
        zoom: firstZoom,
        isPlaying: undefined,
        isPlayingExternal: undefined,
        revokeAllBlobUrls: NOOP,
        setDuration,
        setLoading,
        setBufferReady: setReady,
        setCurrentTime: playhead.setTime,
        setSelectionStart: NOOP,
        setZoom: NOOP,
        setInternalPlaying: NOOP,
        setLoopIn: NOOP,
        setLoopOut: NOOP,
        setIsLooping: NOOP,
        setCuts: NOOP,
        setHotCues: NOOP,
        setHistory: NOOP,
        setHistoryIdx: NOOP,
        setClipboard: NOOP,
        toast: errorSink,
    });

    useImperativeHandle(ref, () => {
        // Nothing to play or seek in before the track is decoded.
        const loaded = () => (wavesurfer.current?.getDecodedData() ? wavesurfer.current : null);
        return {
            toggle: () => {
                const ws = loaded();
                if (!ws) return;
                if (ws.isPlaying()) ws.pause();
                else ws.play().catch((e) => log.warn('[TrackEditor] play failed', e));
            },
            // Also takes back an autoplay the running load would still do.
            pause: () => {
                autoplayRef.current = false;
                loaded()?.pause();
            },
            seek: (time) => {
                const ws = loaded();
                if (!ws) return;
                leaveLoop(time);
                ws.setTime(time);
            },
            getTime: () => loaded()?.getCurrentTime() ?? 0,
            getBeats: () => beatsRef.current,
            getDuration: () => loaded()?.getDuration() ?? 0,
        };
    }, [leaveLoop]);

    // The wave is decoded: follow the playhead, show the visible part in the overview.
    useEffect(() => {
        const ws = wavesurfer.current;
        const overview = overviewWs.current;
        if (!ready || !ws || !overview) return undefined;
        const scrollEl = ws.getWrapper().parentElement;
        const total = ws.getDuration();
        const xOf = (time) => (time / total) * scrollEl.scrollWidth;
        const centre = (time) => ws.setScroll(Math.max(0, xOf(time) - scrollEl.clientWidth / 2));

        const showViewport = () => {
            const frame = viewportRef.current;
            if (!frame || !scrollEl.scrollWidth) return;
            const share = scrollEl.clientWidth / scrollEl.scrollWidth;
            frame.style.left = `${(scrollEl.scrollLeft / scrollEl.scrollWidth) * 100}%`;
            frame.style.width = `${Math.min(1, share) * 100}%`;
        };
        let last = ws.getCurrentTime();
        const stops = [
            ws.on('audioprocess', (time) => {
                last = time;
                if (followRef.current && !draggingRef.current) centre(time);
            }),
            // Every jump, also one on the paused overview, which the hook leaves out.
            ws.on('seeking', (time) => {
                // The WebAudio player never reports a seek as finished, so wavesurfer can
                // repeat the event on every frame of the playback that follows.
                const jumped = !ws.isPlaying() || Math.abs(time - last) > JUMP_S;
                last = time;
                if (!jumped) return;
                playhead.setTime(time);
                if (overview.getDuration() > 0) overview.seekTo(Math.min(1, time / total));
                const x = xOf(time) - scrollEl.scrollLeft;
                if (x < 0 || x > scrollEl.clientWidth) centre(time);
            }),
            ws.on('zoom', showViewport),
            // Clicks on both waves, after the hook has moved the playhead.
            ws.on('interaction', () => leaveLoop(ws.getCurrentTime())),
            overview.on('click', () => leaveLoop(ws.getCurrentTime())),
        ];

        // Fits the wave into the space the page leaves; the hook fixes it at 280 px.
        let settle = null;
        let applied = 0;
        const fit = () => {
            const bar = scrollEl.offsetHeight - scrollEl.clientHeight || SCROLLBAR_PX;
            const height = Math.max(
                MIN_WAVE_PX,
                boxRef.current.clientHeight - OVERVIEW_PX - FRAME_PX - bar
            );
            // A hidden page has no height.
            if (boxRef.current.clientHeight && height !== applied) {
                applied = height;
                ws.setOptions({
                    height,
                    minPxPerSec: zoomRef.current,
                    hideScrollbar: false,
                    // The hook's cyan is the colour of hot cue B.
                    cursorColor: '#ffffff',
                });
            }
            showViewport();
        };
        fit();
        fit();
        const resize = new ResizeObserver(() => {
            clearTimeout(settle);
            settle = setTimeout(fit, RESIZE_SETTLE_MS);
        });
        resize.observe(boxRef.current);
        scrollEl.addEventListener('scroll', showViewport, { passive: true });
        callbacksRef.current.onReady?.(total);
        return () => {
            clearTimeout(settle);
            resize.disconnect();
            scrollEl.removeEventListener('scroll', showViewport);
            stops.forEach((stop) => stop());
        };
    }, [ready, playhead, leaveLoop]);

    useEffect(() => {
        if (ready) wavesurfer.current?.setVolume(volume);
    }, [ready, volume]);

    useEffect(() => {
        if (!ready || !metronome) return undefined;
        const clicks = createMetronome({
            player: wavesurfer.current.getMediaElement(),
            getBeats: () => beatsRef.current,
            getEnd: () => (isLoopingRef.current ? (loopOutRef.current ?? Infinity) : Infinity),
        });
        metronomeRef.current = clicks;
        return () => {
            metronomeRef.current = null;
            clicks.stop();
        };
    }, [ready, metronome]);

    useEffect(() => {
        metronomeRef.current?.update();
    }, [beats, loop]);

    useEffect(() => {
        latestRef(wantedZoomRef, zoom);
        const ws = wavesurfer.current;
        if (!ready || !ws || zoomRef.current === zoom) return;
        zoomRef.current = zoom;
        // Keeps the cursor where it is, so the scroll can only be set behind it.
        ws.zoom(zoom);
        const anchor = anchorRef.current;
        latestRef(anchorRef, null);
        if (anchor?.zoom !== zoom) return;
        const { scrollWidth } = ws.getWrapper().parentElement;
        ws.setScroll(anchorScroll(anchor, ws.getDuration(), scrollWidth));
    }, [ready, zoom]);

    // Only after `ready`: a region of an unloaded wave lands at 0.
    useEffect(() => {
        const ws = wavesurfer.current;
        const regions = ws?.plugins.find((p) => p.getRegions);
        if (!ready || !regions) return undefined;
        const drawn = drawMarkers(regions, markers, {
            timeAt: (clientX) => {
                const box = ws.getWrapper().getBoundingClientRect();
                return ((clientX - box.left) / box.width) * ws.getDuration();
            },
            snap: (time, free) => {
                const at =
                    isQuantizedRef.current && !free ? nearestBeat(beatsRef.current, time) : time;
                return Math.min(Math.max(0, at), ws.getDuration());
            },
            onStart: () => latestRef(draggingRef, true),
            onEnd: () => latestRef(draggingRef, false),
            onJump: (m) => callbacksRef.current.onJump?.(m),
            onMove: (m, time) => callbacksRef.current.onMove?.(m, time),
            duration: ws.getDuration(),
            snapEdge: (m, edge, time, free) =>
                loopEdgeAt(
                    beatsRef.current,
                    edge === 'in'
                        ? { edge, start: m.start, other: m.end }
                        : { edge, start: m.end, other: m.start },
                    time,
                    { free: free || !isQuantizedRef.current, duration: ws.getDuration() }
                ),
            onEdge: (m, edge, time) => callbacksRef.current.onEdge?.(m, edge, time),
        });
        drawnRef.current = drawn;
        return () => {
            drawnRef.current = null;
            drawn.clear();
        };
    }, [ready, markers]);

    const { in: loopIn, out: loopOut, on: loopOn } = loop;
    useEffect(() => {
        const regions = wavesurfer.current?.plugins.find((p) => p.getRegions);
        if (!ready || !regions || loopIn === null) return undefined;
        const region = regions.addRegion({
            start: loopIn,
            end: loopOut ?? loopIn,
            color: loopOn || loopOut === null ? LOOP_ON : LOOP_OFF,
            drag: false,
            resize: false,
        });
        if (region.element) region.element.style.pointerEvents = 'none';
        return () => region.remove();
    }, [ready, loopIn, loopOut, loopOn]);

    useEffect(() => {
        drawnRef.current?.showNames(namesThatFit(markers, zoom));
    }, [ready, markers, zoom]);

    // WaveformCanvas leaves the old lines when a grid goes away.
    useEffect(() => {
        const canvas = beatCanvasRef.current;
        if (canvas && !beats.length) canvas.width = 0;
    }, [beats]);

    // React's own wheel listener is passive and could not keep the page still.
    useEffect(() => {
        const box = boxRef.current;
        let turned = 0;
        const zoomAt = (ws, e) => {
            const notch = wheelNotch(turned, e);
            turned = notch.sum;
            const next = zoomStep(TRACK_EDITOR_ZOOM_STEPS, wantedZoomRef.current, notch.dir);
            if (!notch.dir || next === wantedZoomRef.current) return;
            const scrollEl = ws.getWrapper().parentElement;
            const x = e.clientX - scrollEl.getBoundingClientRect().left;
            const time = ((scrollEl.scrollLeft + x) / scrollEl.scrollWidth) * ws.getDuration();
            anchorRef.current = { time, x, zoom: next };
            wantedZoomRef.current = next;
            // Else it would centre the playhead again.
            callbacksRef.current.onFollowOff?.();
            callbacksRef.current.onZoomTo?.(next);
        };
        const onWheel = (e) => {
            const ws = wavesurfer.current;
            // Else the whole page would be zoomed.
            if (e.ctrlKey) e.preventDefault();
            if (!ws?.getDecodedData()) return;
            if (e.ctrlKey) {
                const y = e.clientY - box.getBoundingClientRect().top;
                if (y >= OVERVIEW_PX && !draggingRef.current) zoomAt(ws, e);
                return;
            }
            e.preventDefault();
            callbacksRef.current.onFollowOff?.();
            ws.setScroll(Math.max(0, ws.getScroll() + (e.deltaY || e.deltaX)));
        };
        box.addEventListener('wheel', onWheel, { passive: false });
        return () => box.removeEventListener('wheel', onWheel);
    }, []);

    return (
        <div
            ref={boxRef}
            className="relative flex-1 min-h-0 flex flex-col overflow-hidden [&_.rb-overview-container]:!m-0 [&_.rb-overview-container]:!rounded-none [&_.rb-overview-container]:shrink-0 [&>div:first-child]:min-h-0"
        >
            <WaveformCanvas
                waveformRef={waveformRef}
                overviewRef={overviewRef}
                beatCanvasRef={beatCanvasRef}
                waveLowRef={waveLowRef}
                waveMidRef={waveMidRef}
                waveHighRef={waveHighRef}
                wavesurfer={wavesurfer}
                visualMode="plain"
                streaming={false}
                loading={loading && !error}
                isDragOver={false}
                beats={beats}
                duration={duration}
                bpm={tempo || bpm || 0}
                zoom={zoom}
            >
                {notice && !error && (
                    <div className="absolute right-2 top-1 z-[46] px-2 py-0.5 text-[11px] text-ink-secondary bg-mx-shell/80 rounded-mx-xs pointer-events-none">
                        {notice}
                    </div>
                )}
                {error && (
                    <div
                        role="alert"
                        className="absolute inset-0 z-[60] flex items-center justify-center gap-3 bg-mx-deepest text-[12px] text-bad"
                    >
                        <span>{error}</span>
                        <button
                            type="button"
                            onClick={onRetry}
                            className="h-[26px] px-3 rounded-mx-sm border border-line text-[11px] text-ink-primary hover:bg-mx-hover"
                        >
                            Retry
                        </button>
                    </div>
                )}
            </WaveformCanvas>
            {/* Cues and the visible part of the main wave, over the overview. */}
            <div
                className="absolute inset-x-0 top-0 z-10 pointer-events-none overflow-hidden"
                style={{ height: OVERVIEW_PX }}
            >
                {ready &&
                    duration > 0 &&
                    markers.map((m) => (
                        <div
                            key={m.id}
                            className="absolute top-0 h-2 w-[2px]"
                            style={{
                                left: `${(m.start / duration) * 100}%`,
                                background: m.color,
                            }}
                        />
                    ))}
                <div
                    ref={viewportRef}
                    className="absolute inset-y-0 border border-white/40 bg-white/5"
                />
            </div>
        </div>
    );
});

export default TrackWaveform;
