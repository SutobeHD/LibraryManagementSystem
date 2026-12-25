import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Music } from 'lucide-react';
import api from '../../api/api';
import { createPlayheadStore } from '../../audio/dawState/playheadStore';
import { TRACK_EDITOR_ZOOM_DEFAULT, TRACK_EDITOR_ZOOM_STEPS } from '../../config/constants';
import { announceSoundStart } from '../../utils/soundEvents';
import CueList from './CueList';
import CuePads from './CuePads';
import { buildMarkers } from './cueMarkers';
import { stepTime } from './editorKeys';
import {
    cueNotice,
    editorTrackId,
    gridEntries,
    gridNotice,
    neighbourIndex,
    sourceLabel,
} from './editorModel';
import EditorTrackList, { COLLECTION, OPENED } from './EditorTrackList';
import { isEditorList } from './openTrackEditor';
import TrackWaveform from './TrackWaveform';
import TransportBar from './TransportBar';
import { useTrackEditorKeys } from './useTrackEditorKeys';
import { useTrackEdits } from './useTrackEdits';

const VOLUME_KEY = 'rb_volume';
const readVolume = () => {
    const saved = parseFloat(localStorage.getItem(VOLUME_KEY));
    return Number.isFinite(saved) ? Math.min(1, Math.max(0, saved)) : 1;
};

const Artwork = ({ path }) => {
    const [failed, setFailed] = useState(null);
    if (!path || failed === path) {
        return (
            <div className="w-9 h-9 shrink-0 rounded-mx-sm bg-mx-card border border-line-subtle flex items-center justify-center text-ink-placeholder">
                <Music size={14} />
            </div>
        );
    }
    return (
        <img
            src={`${api.defaults.baseURL || ''}/api/artwork?path=${encodeURIComponent(path)}`}
            alt=""
            onError={() => setFailed(path)}
            className="w-9 h-9 shrink-0 rounded-mx-sm object-cover"
        />
    );
};

const Header = ({ track, info, status }) => {
    if (!track) {
        return (
            <header className="h-12 shrink-0 px-[10px] flex items-center gap-3 bg-mx-shell border-b border-line-subtle">
                <h1 className="text-[14px] font-semibold text-ink-primary">Track-Editor</h1>
                <span className="text-[12px] text-ink-secondary">
                    Double-click a track to see its cues, loops and beatgrid
                </span>
            </header>
        );
    }
    const bpm = Number(info?.bpm ?? track.BPM) || 0;
    const key = info?.key || track.Key;
    return (
        <header className="h-12 shrink-0 px-[10px] flex items-center gap-3 bg-mx-shell border-b border-line-subtle">
            <Artwork path={track.Artwork} />
            <div className="min-w-0">
                <h1 className="text-[14px] font-semibold text-ink-primary truncate">
                    {info?.title || track.Title}
                </h1>
                <p className="text-[12px] text-ink-secondary truncate">
                    {info?.artist || track.Artist}
                </p>
            </div>
            <span className="flex-1" />
            {bpm > 0 && (
                <span className="flex items-baseline gap-1.5">
                    <span className="text-[10px] uppercase text-ink-muted">BPM</span>
                    <span className="font-mono text-[13px] text-amber2">{bpm.toFixed(2)}</span>
                </span>
            )}
            {key && (
                <span className="px-1.5 py-0.5 rounded-mx-xs border border-line bg-mx-card text-[10px] font-bold text-ink-primary">
                    {key}
                </span>
            )}
            <span className="text-[11px] text-ink-muted whitespace-nowrap">{status}</span>
        </header>
    );
};

/** Fills the place of overview and wave while there is nothing to play. */
const WaveMessage = ({ text, onRetry }) => (
    <div className="flex-1 min-h-0 flex items-center justify-center gap-3 px-6 bg-mx-deepest text-[12px] text-ink-secondary">
        <span className="break-all">{text}</span>
        {onRetry && (
            <button
                type="button"
                onClick={onRetry}
                className="h-[26px] px-3 rounded-mx-sm border border-line text-[11px] text-ink-primary hover:bg-mx-hover"
            >
                Retry
            </button>
        )}
    </div>
);

/**
 * Track-Editor page: one library track with its Rekordbox cues, loops and beatgrid,
 * and the track list below. Read-only: it plays, shows and jumps.
 *
 * `request` is the last `{ track, tracks, playlistId }` of openTrackEditor; the page
 * stays mounted, so `active` stops its sound and its keys while another tab is open.
 * `onTakeOver` clears the bottom Player when a track is opened or starts here.
 */
const TrackEditorView = ({ request, active = true, libraryStatus, onOpenStudio, onTakeOver }) => {
    const [seenRequest, setSeenRequest] = useState(null);
    const [track, setTrack] = useState(null);
    const [source, setSource] = useState(COLLECTION);
    const [opened, setOpened] = useState(null);
    const [sorted, setSorted] = useState([]);
    const [row, setRow] = useState(-1);
    const [autoplay, setAutoplay] = useState(false);
    const [playing, setPlaying] = useState(false);
    // { key, duration } of the wave that is ready.
    const [audio, setAudio] = useState(null);
    const [attempt, setAttempt] = useState(0);
    const [zoom, setZoom] = useState(TRACK_EDITOR_ZOOM_DEFAULT);
    const [quantize, setQuantize] = useState(true);
    const [follow, setFollow] = useState(true);
    const [volume, setVolume] = useState(readVolume);
    const [playhead] = useState(() => createPlayheadStore());
    const rootRef = useRef(null);
    const waveRef = useRef(null);

    const show = useCallback((next, { play = false, at = -1 } = {}) => {
        setTrack(next);
        setRow(at);
        setAutoplay(play);
        setPlaying(false);
    }, []);

    if (request && request !== seenRequest) {
        setSeenRequest(request);
        if (editorTrackId(request.track) !== editorTrackId(track)) show(request.track);
        if (request.tracks && !isEditorList(request.playlistId)) {
            setOpened((last) => ({
                tracks: request.tracks,
                playlistId: request.playlistId,
                serial: (last?.serial ?? 0) + 1,
            }));
            setSource(OPENED);
        }
    }

    const trackId = editorTrackId(track);
    const waveKey = `${trackId}:${attempt}`;
    const { status, edits, message, reload } = useTrackEdits(trackId || null, active);
    const info = edits?.track;
    const streaming = !!info?.streaming;
    const missing = !!info && !streaming && !info.file_exists;
    const mountWave = status === 'ready' && !streaming && !missing;

    const libraryMode = libraryStatus?.mode;
    const libraryKey = libraryStatus?.loaded ? String(libraryMode || 'loaded') : '';

    // Opened before a library was there: ask again once it is.
    const failedRef = useRef(false);
    useEffect(() => {
        failedRef.current = status === 'error';
    }, [status]);
    useEffect(() => {
        if (libraryKey && failedRef.current) reload();
    }, [libraryKey, reload]);

    const markers = useMemo(
        () => (edits?.cues?.state === 'ok' ? buildMarkers(edits.cues.items) : []),
        [edits]
    );
    const grid = useMemo(() => gridEntries(edits?.grid), [edits]);

    const ready = audio?.key === waveKey;
    const duration = ready ? audio.duration : Number(info?.duration_s) || 0;

    useEffect(() => {
        playhead.setTime(0);
    }, [waveKey, playhead]);

    // Leaving the page pauses it, also a track that is still loading.
    useEffect(() => {
        if (active) return;
        setAutoplay(false);
        waveRef.current?.pause();
    }, [active]);

    const handlePlaying = useCallback(
        (now) => {
            setPlaying(now);
            if (!now) return;
            announceSoundStart('track-editor');
            onTakeOver?.();
        },
        [onTakeOver]
    );
    const openFromList = useCallback(
        (next) => {
            show(next);
            // Else the bottom Player would start its track again on leaving the page.
            onTakeOver?.();
        },
        [show, onTakeOver]
    );
    const handleReady = useCallback(
        (seconds) => setAudio({ key: waveKey, duration: seconds }),
        [waveKey]
    );

    const previousRow = neighbourIndex(sorted, trackId, -1, row);
    const nextRow = neighbourIndex(sorted, trackId, 1, row);
    const goTo = (at) => {
        if (at < 0) return;
        const next = sorted[at];
        // A playlist can hold the same track twice in a row: nothing to load again.
        if (editorTrackId(next) === trackId) setRow(at);
        else show(next, { play: playing, at });
    };

    const jump = useCallback((marker) => waveRef.current?.seek(marker.start), []);
    const zoomBy = (dir) =>
        setZoom((z) => {
            const at = TRACK_EDITOR_ZOOM_STEPS.indexOf(z) + dir;
            return TRACK_EDITOR_ZOOM_STEPS[at] ?? z;
        });
    const changeVolume = (v) => {
        setVolume(v);
        localStorage.setItem(VOLUME_KEY, String(v));
    };
    const retry = () => {
        setAutoplay(false);
        setAttempt((n) => n + 1);
        reload();
    };

    const handleKey = (action) => {
        const wave = waveRef.current;
        switch (action.type) {
            case 'toggle':
                wave?.toggle();
                break;
            case 'step':
                if (ready)
                    wave?.seek(
                        stepTime({
                            ...action,
                            time: wave.getTime(),
                            beats: wave.getBeats(),
                            duration: wave.getDuration(),
                            playing,
                        })
                    );
                break;
            case 'jump': {
                const hit = markers.find((m) => m.slot === action.slot);
                if (hit) jump(hit);
                break;
            }
            case 'track':
                goTo(action.dir < 0 ? previousRow : nextRow);
                break;
            case 'zoom':
                zoomBy(action.dir);
                break;
            case 'quantize':
                setQuantize((q) => !q);
                break;
            default:
        }
    };
    useTrackEditorKeys({ enabled: active && !!track, rootRef, onAction: handleKey });

    let wave = null;
    if (mountWave) {
        wave = (
            <TrackWaveform
                key={waveKey}
                ref={waveRef}
                path={info.path}
                grid={grid}
                bpm={Number(info.bpm) || 0}
                markers={markers}
                zoom={zoom}
                volume={volume}
                follow={follow}
                quantize={quantize}
                autoplay={autoplay && active}
                playhead={playhead}
                notice={gridNotice(edits.grid)}
                onPlaying={handlePlaying}
                onReady={handleReady}
                onFollowOff={() => setFollow(false)}
                onRetry={retry}
            />
        );
    } else if (streaming) {
        wave = <WaveMessage text="Streaming track - no local file to show" />;
    } else if (missing) {
        wave = <WaveMessage text={`File not found: ${info.path}`} onRetry={retry} />;
    } else if (status === 'error') {
        wave = <WaveMessage text={message} onRetry={retry} />;
    } else {
        wave = <WaveMessage text={message || 'Loading track...'} />;
    }

    const cueText = (none) =>
        status === 'error' ? 'Cues could not be read' : cueNotice(edits?.cues, none);

    return (
        <div ref={rootRef} className="h-full min-h-0 flex flex-col bg-mx-deepest">
            <Header track={track} info={info} status={sourceLabel(edits, libraryMode)} />
            {track && (
                <>
                    <div className="flex-1 min-h-[200px] flex flex-col">{wave}</div>
                    <TransportBar
                        playhead={playhead}
                        duration={duration}
                        playing={playing}
                        ready={ready}
                        hasPrevious={previousRow >= 0}
                        hasNext={nextRow >= 0}
                        volume={volume}
                        quantize={quantize}
                        follow={follow}
                        zoom={zoom}
                        canZoomOut={zoom > TRACK_EDITOR_ZOOM_STEPS[0]}
                        canZoomIn={zoom < TRACK_EDITOR_ZOOM_STEPS.at(-1)}
                        onPrevious={() => goTo(previousRow)}
                        onNext={() => goTo(nextRow)}
                        onToggle={() => waveRef.current?.toggle()}
                        onVolume={changeVolume}
                        onQuantize={() => setQuantize((q) => !q)}
                        onFollow={() => setFollow((f) => !f)}
                        onZoom={zoomBy}
                    />
                </>
            )}
            {/* One list for both layouts: opening a track keeps its scroll and search. */}
            <div className={`min-h-0 flex ${track ? 'h-[280px] shrink-0' : 'flex-1'}`}>
                {track && (
                    <CuePads markers={markers} notice={cueText('No hot cues')} onJump={jump} />
                )}
                {track && (
                    <CueList markers={markers} notice={cueText('No memory cues')} onJump={jump} />
                )}
                <EditorTrackList
                    libraryKey={libraryKey}
                    source={source}
                    onSource={setSource}
                    opened={opened}
                    markedId={trackId}
                    onOpen={openFromList}
                    onOpenStudio={onOpenStudio}
                    onSorted={setSorted}
                />
            </div>
        </div>
    );
};

export default TrackEditorView;
