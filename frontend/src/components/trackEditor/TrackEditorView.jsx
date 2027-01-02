import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { fetchLibraryTracks } from '../../api/api';
import { editLibraryOf } from '../../api/trackEdits';
import { createPlayheadStore } from '../../audio/dawState/playheadStore';
import { TRACK_EDITOR_ZOOM_DEFAULT, TRACK_EDITOR_ZOOM_STEPS } from '../../config/constants';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { announceSoundStart } from '../../utils/soundEvents';
import { useContextMenu } from '../shared/ContextMenu';
import { useToast } from '../ToastContext';
import CueList from './CueList';
import CuePads from './CuePads';
import { buildMarkers } from './cueMarkers';
import { cueMenuItems } from './cueMenus';
import {
    MEMORY_SLOT,
    addCue,
    moveCue,
    newCueId,
    removeCue,
    renameCue,
    resizeCue,
    setActiveLoop,
    setCueSlot,
} from './cueModel';
import EditorHeader from './EditorHeader';
import { stepTime } from './editorKeys';
import {
    canEditCues,
    canEditGrid,
    cueNotice,
    editStatus,
    editorTrackId,
    formatClock,
    gridEntries,
    gridNotice,
    libraryKeyOf,
    libraryStep,
    neighbourIndex,
    openStep,
    refreshRows,
} from './editorModel';
import EditorTrackList, { COLLECTION, OPENED } from './EditorTrackList';
import GridBar from './GridBar';
import {
    bpmAt,
    firstBeatAt,
    gridEnd,
    gridToPosition,
    newGrid,
    scaleGridBpm,
    setGridBpm,
    tempoOf,
} from './gridModel';
import {
    BEAT_LOOP_DEFAULT,
    BEAT_LOOP_LENGTHS,
    NO_LOOP,
    beatLoop,
    hasTempo,
    newCuePosition,
    pointAt,
    resizeLoop,
    setLoopIn,
    setLoopOut,
    stepLength,
} from './loopModel';
import { isEditorList } from './openTrackEditor';
import TrackWaveform from './TrackWaveform';
import TransportBar from './TransportBar';
import { useEarlierEdits } from './useEarlierEdits';
import { useEditedTracks } from './useEditedTracks';
import { useEditing } from './useEditing';
import { useGridHold } from './useGridHold';
import { useLostEdits } from './useLostEdits';
import { useTrackEditorKeys } from './useTrackEditorKeys';
import { useTrackEdits } from './useTrackEdits';

const NO_CUE = { track: '', id: '' };
const NO_BEATS = [];
const GRID_KEY_MS = 10;
const VOLUME_KEY = 'rb_volume';
const readVolume = () => {
    const saved = parseFloat(localStorage.getItem(VOLUME_KEY));
    return Number.isFinite(saved) ? Math.min(1, Math.max(0, saved)) : 1;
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
 * and the track list below. Cues and loops can be set, moved, named and removed, the grid
 * moved, counted anew and given another tempo (cues do not move with it); every change is
 * saved in this app by itself (editorStore.js), never in Rekordbox or on a stick.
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
    // `{ item, index }` of the open row, see openIndex.
    const [openRow, setOpenRow] = useState(null);
    const [autoplay, setAutoplay] = useState(false);
    // Key of the wave that plays, '' while none does.
    const [playingKey, setPlayingKey] = useState('');
    const [seenLibrary, setSeenLibrary] = useState({ last: '', now: '' });
    // { key, duration } of the wave that is ready.
    const [audio, setAudio] = useState(null);
    const [attempt, setAttempt] = useState(0);
    const [zoom, setZoom] = useState(TRACK_EDITOR_ZOOM_DEFAULT);
    const [quantize, setQuantize] = useState(true);
    const [follow, setFollow] = useState(true);
    const [gridOpen, setGridOpen] = useState(false);
    const [metronome, setMetronome] = useState(false);
    const [volume, setVolume] = useState(readVolume);
    // The cue Delete removes, and the loop: each belongs to one track or wave.
    const [selection, setSelection] = useState(NO_CUE);
    // The cue whose name is a text field right now.
    const [renamed, setRenamed] = useState(NO_CUE);
    const [loopState, setLoopState] = useState({ key: '', loop: NO_LOOP });
    const [beatLength, setBeatLength] = useState(BEAT_LOOP_DEFAULT);
    const toast = useToast();
    const [playhead] = useState(() => createPlayheadStore());
    const rootRef = useRef(null);
    const waveRef = useRef(null);

    const trackId = editorTrackId(track);
    const editLibrary = editLibraryOf(libraryStatus);
    const {
        status,
        edits,
        entry,
        gridEntry,
        library,
        editable,
        gridEditable,
        message,
        reload,
        refresh,
    } = useTrackEdits(trackId || null, active, editLibrary);

    const show = useCallback(
        (next, options) => {
            const step = openStep(trackId, next, options);
            setOpenRow(step.openRow);
            if (!step.load) return;
            setTrack(next);
            setAutoplay(step.autoplay);
            setPlayingKey('');
        },
        [trackId]
    );
    const startOver = useCallback(() => {
        setAutoplay(false);
        setPlayingKey('');
        setAttempt((n) => n + 1);
        reload();
    }, [reload]);

    const libraryMode = libraryStatus?.mode;
    const libraryKey = libraryKeyOf(libraryStatus);
    if (libraryKey !== seenLibrary.now) {
        const step = libraryStep(seenLibrary, libraryKey);
        setSeenLibrary({ last: libraryKey || seenLibrary.last, now: libraryKey });
        if (step === 'refresh') refresh();
        if (step === 'replace') {
            startOver();
            // Lists and playlist ids of the old library.
            setOpened((last) => last && { serial: last.serial });
            setSource(COLLECTION);
        }
    }

    if (request && request !== seenRequest) {
        setSeenRequest(request);
        show(request.track, { list: request.tracks });
        if (request.tracks && !isEditorList(request.playlistId)) {
            setOpened((last) => ({
                tracks: request.tracks,
                playlistId: request.playlistId,
                serial: (last?.serial ?? 0) + 1,
            }));
            setSource(OPENED);
        }
    }

    const info = edits?.track;
    // With the path: a renamed file needs a new wave.
    const waveKey = `${trackId}:${attempt}:${info?.path || ''}`;
    const streaming = !!info?.streaming;
    const missing = !!info && !streaming && !info.file_exists;
    const mountWave = status === 'ready' && !streaming && !missing;
    // A wave that is taken away falls silent without an event.
    if (playingKey && !mountWave) setPlayingKey('');
    const playing = playingKey === waveKey;

    // Smart Rename, Batch Comment and merges change rows behind this page.
    const openedSerial = opened?.tracks ? opened.serial : null;
    useEffect(() => {
        let current = true;
        const stop = onLibraryTracksChanged(() => {
            refresh();
            if (openedSerial === null) return;
            fetchLibraryTracks()
                .then((res) => {
                    if (!current) return;
                    setOpened((last) => ({ ...last, tracks: refreshRows(last.tracks, res.data) }));
                })
                .catch((err) => console.error('[TrackEditor] opened list not refreshed', err));
        });
        return () => {
            current = false;
            stop();
        };
    }, [refresh, openedSerial]);

    // By list, not by `edits`: that one is new with every step of a save.
    const items = canEditCues(edits?.cues) ? edits.cues.items : null;
    const markers = useMemo(() => buildMarkers(items), [items]);
    const [gridHold, gridPreview] = useGridHold(waveKey, active);
    const storedBeats = (canEditGrid(edits?.grid) && edits.grid.items) || NO_BEATS;
    const gridBeats = gridPreview?.key === waveKey ? gridPreview.items : storedBeats;
    const gridState = edits?.grid?.state;
    const grid = useMemo(
        () => gridEntries({ state: gridState, items: gridBeats }),
        [gridState, gridBeats]
    );
    const gridTempo = useMemo(() => tempoOf(gridBeats), [gridBeats]);
    const tempoAt = useCallback((time) => bpmAt(gridBeats, time * 1000) / 100, [gridBeats]);

    useLostEdits(library, active);
    const { edited, editedGrids, rows: storedRows } = useEditedTracks(library, libraryKey);
    const damagedRev = (part, marks) =>
        status === 'error' && !part ? (marks.get(trackId)?.rev ?? null) : null;
    const editing = useEditing({
        trackId,
        title: info?.title || track?.Title,
        library,
        active,
        cues: { entry, editable, damagedRev: damagedRev(entry?.part, edited) },
        grid: {
            entry: gridEntry,
            editable: gridEditable,
            damagedRev: damagedRev(gridEntry?.part, editedGrids),
        },
        reload,
    });
    const travel = (direction) => {
        gridHold.release();
        editing[direction]();
    };
    const leftRows = useEarlierEdits(
        {
            library,
            trackId,
            path: info?.path,
            durationS: info?.duration_s,
            free: active && editable && !entry.dirty && entry.part?.source !== 'app',
            change: editing.change,
        },
        storedRows,
        edited
    );
    const selectedId = selection.track === trackId ? selection.id : '';
    const select = (id) => setSelection({ track: trackId, id });
    const canChange = (id) => editable && !!items?.some((c) => c.id === id && !c.readonly);
    if (renamed.id && (renamed.track !== trackId || !canChange(renamed.id))) setRenamed(NO_CUE);
    const cueMenu = useContextMenu();
    const loop = loopState.key === waveKey ? loopState.loop : NO_LOOP;
    const setLoop = (next) => setLoopState({ key: waveKey, loop: next });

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
            setPlayingKey(now ? waveKey : '');
            // Used up by the start; a pause must not leave it to the next track.
            setAutoplay(false);
            if (!now) return;
            announceSoundStart('track-editor');
            onTakeOver?.();
        },
        [onTakeOver, waveKey]
    );
    const openFromList = useCallback(
        (next) => {
            show(next, { list: sorted });
            // Else the bottom Player would start its track again on leaving the page.
            onTakeOver?.();
        },
        [show, sorted, onTakeOver]
    );
    const handleReady = useCallback(
        (seconds) => setAudio({ key: waveKey, duration: seconds }),
        [waveKey]
    );

    const previousRow = neighbourIndex(sorted, trackId, -1, openRow);
    const nextRow = neighbourIndex(sorted, trackId, 1, openRow);
    const goTo = (at) => {
        if (at < 0) return;
        // `autoplay`: the track before this one was still loading.
        show(sorted[at], { list: sorted, play: playing || autoplay });
    };

    const jump = (marker) => {
        select(marker.id);
        waveRef.current?.seek(marker.start);
    };
    // Every new point, while playing too.
    const pointNow = () => pointAt(waveRef.current.getBeats(), waveRef.current.getTime(), quantize);
    const setCue = (slot) => {
        if (!ready) return;
        const cue = { id: newCueId(), slot, ...newCuePosition(loop, pointNow()) };
        if (editing.change((list) => addCue(list, cue, info.duration_s))) select(cue.id);
    };
    const remove = (id) => editing.change((list) => removeCue(list, id));
    const inSlot = (slot) => markers.find((m) => m.slot === slot);
    const clearSlot = (slot) => {
        const hit = inSlot(slot);
        if (hit) remove(hit.id);
    };
    const move = (marker, time) => {
        select(marker.id);
        editing.change((list) => moveCue(list, marker.id, time * 1000, info.duration_s));
    };

    const moveEdge = (marker, edge, time) => {
        select(marker.id);
        editing.change((list) => resizeCue(list, marker.id, edge, time * 1000, info.duration_s));
    };
    const rename = (id) => {
        if (!canChange(id)) return;
        cueMenu.close();
        select(id);
        setRenamed({ track: trackId, id });
    };
    const renaming = renamed.id && {
        id: renamed.id,
        // As stored: the markers carry a trimmed one.
        name: items?.find((c) => c.id === renamed.id)?.name || '',
        onSave: (name) => {
            setRenamed(NO_CUE);
            editing.change((list) => renameCue(list, renamed.id, name, info.duration_s));
        },
        onCancel: () => setRenamed(NO_CUE),
    };
    const openCueMenu = (e, m) => {
        const header = [m.letter, m.name || formatClock(m.start)].filter(Boolean).join('  ');
        if (cueMenu.open(e, m.id, header)) select(m.id);
    };
    const cueMenuOf = (id) => {
        const marker = markers.find((m) => m.id === id);
        if (!marker) return null;
        const put = (edit) => editing.change((list) => edit(list, info.duration_s));
        return cueMenuItems(marker, {
            markers,
            editable,
            actions: {
                jump,
                rename,
                remove,
                toSlot: (cueId, slot) => put((list, s) => setCueSlot(list, cueId, slot, s)),
                setActive: (cueId, on) => put((list, s) => setActiveLoop(list, cueId, on, s)),
            },
        });
    };

    const gridLocked = !gridEditable || !ready;
    const gridEndMs = gridEnd(Number(info?.duration_s) || 0, ready ? audio.duration : 0);
    const shiftBy = (ms) => {
        if (gridLocked || !gridBeats.length) return;
        gridHold.step({
            key: waveKey,
            items: storedBeats,
            ms,
            endMs: gridEndMs,
            change: editing.changeGrid,
        });
    };
    /** `edit(beats, ms, endMs)` of gridModel.js at the playhead. */
    const editGrid = (edit) => {
        if (gridLocked) return false;
        gridHold.release();
        const ms = waveRef.current.getTime() * 1000;
        return editing.changeGrid((beats) => edit(beats, ms, gridEndMs));
    };

    const applyLoop = ({ loop: next, error }) => {
        if (error) toast.error(error);
        else setLoop(next);
        return !error;
    };
    const toggleLoop = () => {
        if (!ready) return;
        if (loop.on) {
            setLoop({ ...loop, on: false });
        } else if (loop.out === null) {
            toast.info('Set the loop start and end first (I, O), or use a beat loop');
        } else {
            if (waveRef.current.getTime() >= loop.out) waveRef.current.seek(loop.in);
            setLoop({ ...loop, on: true });
        }
    };
    const markLoopIn = () => ready && applyLoop(setLoopIn(loop, pointNow()));
    const markLoopOut = () => ready && applyLoop(setLoopOut(loop, pointNow()));
    const startBeatLoop = () => {
        const wave = waveRef.current;
        applyLoop(beatLoop(wave.getBeats(), pointNow(), beatLength, wave.getDuration()));
    };
    const changeStoredLength = (marker, dir) => {
        const wave = waveRef.current;
        const stored = { in: marker.start, out: marker.end, on: false };
        const { loop: next, error } = resizeLoop(wave.getBeats(), stored, dir, wave.getDuration());
        if (error) toast.error(error);
        else if (next !== stored) moveEdge(marker, 'out', next.out);
    };
    // The loop that plays, else the selected stored one, else the one of the page.
    const changeLength = (dir) => {
        const marker = markers.find((m) => m.id === selectedId && m.end !== null);
        if (!loop.on && marker && canChange(marker.id)) {
            changeStoredLength(marker, dir);
            return;
        }
        if (loop.out === null) {
            setBeatLength((n) => stepLength(n, dir));
            return;
        }
        const wave = waveRef.current;
        const next = resizeLoop(wave.getBeats(), loop, dir, wave.getDuration());
        if (applyLoop(next) && BEAT_LOOP_LENGTHS.includes(next.length)) setBeatLength(next.length);
    };

    const zoomBy = (dir) =>
        setZoom((z) => {
            const at = TRACK_EDITOR_ZOOM_STEPS.indexOf(z) + dir;
            return TRACK_EDITOR_ZOOM_STEPS[at] ?? z;
        });
    const changeVolume = (v) => {
        setVolume(v);
        localStorage.setItem(VOLUME_KEY, String(v));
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
            case 'pad': {
                const hit = inSlot(action.slot);
                if (hit) jump(hit);
                else setCue(action.slot);
                break;
            }
            case 'clear':
                clearSlot(action.slot);
                break;
            case 'memory':
                setCue(MEMORY_SLOT);
                break;
            case 'remove':
                if (markers.some((m) => m.id === selectedId)) remove(selectedId);
                break;
            case 'rename':
                rename(selectedId);
                break;
            case 'undo':
                travel('undo');
                break;
            case 'redo':
                travel('redo');
                break;
            case 'gridShift':
                if (gridOpen) shiftBy(action.dir * GRID_KEY_MS);
                break;
            case 'loopIn':
                markLoopIn();
                break;
            case 'loopOut':
                markLoopOut();
                break;
            case 'loop':
                toggleLoop();
                break;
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
                tempoAt={tempoAt}
                markers={markers}
                loop={loop}
                zoom={zoom}
                volume={volume}
                follow={follow}
                quantize={quantize}
                // Its switch is in the grid bar.
                metronome={metronome && gridOpen}
                autoplay={autoplay && active}
                playhead={playhead}
                notice={gridNotice(edits.grid)}
                onPlaying={handlePlaying}
                onReady={handleReady}
                onFollowOff={() => setFollow(false)}
                onLoopOff={() =>
                    setLoopState((last) => ({ ...last, loop: { ...last.loop, on: false } }))
                }
                onJump={jump}
                onMove={move}
                onEdge={moveEdge}
                onZoomTo={setZoom}
                onRetry={startOver}
            />
        );
    } else if (streaming) {
        wave = <WaveMessage text="Streaming track - no local file to show" />;
    } else if (missing) {
        wave = <WaveMessage text={`File not found: ${info.path}`} onRetry={startOver} />;
    } else if (status === 'error') {
        wave = <WaveMessage text={message} onRetry={startOver} />;
    } else {
        wave = <WaveMessage text={message || 'Loading track...'} />;
    }

    const cueText = (none) =>
        status === 'error' ? 'Cues could not be read' : cueNotice(edits?.cues, none);

    return (
        <div ref={rootRef} className="h-full min-h-0 flex flex-col bg-mx-deepest">
            <EditorHeader
                track={track}
                info={info}
                gridBpm={edits?.grid?.source === 'app' ? (gridTempo ?? 0) / 100 : 0}
                status={editStatus({
                    edits,
                    entry,
                    gridEntry,
                    libraryMode,
                    isOpen: !!editLibrary,
                })}
                editing={{ ...editing, undo: () => travel('undo'), redo: () => travel('redo') }}
            />
            {track && (
                <>
                    <div className="flex-1 min-h-[200px] flex flex-col">{wave}</div>
                    {gridOpen && (
                        <GridBar
                            key={waveKey}
                            beats={gridBeats}
                            severalTempos={gridBeats.length > 0 && !gridTempo}
                            tempoAt={tempoAt}
                            trackBpm={Number(info?.bpm) || 0}
                            playhead={playhead}
                            locked={gridLocked}
                            canDiscard={editing.canDiscardGrid}
                            metronome={metronome}
                            onShift={shiftBy}
                            onRelease={gridHold.release}
                            onBpm={(bpm) => editGrid((b, ms, end) => setGridBpm(b, bpm, ms, end))}
                            onScale={(by) => editGrid((b, ms, end) => scaleGridBpm(b, by, ms, end))}
                            onNewGrid={(bpm) => editGrid((_, ms, end) => newGrid(bpm, ms, end))}
                            onToPlayhead={() => editGrid(gridToPosition)}
                            onFirstBeat={() => editGrid(firstBeatAt)}
                            onMetronome={() => setMetronome((on) => !on)}
                            onDiscard={editing.discardGrid}
                        />
                    )}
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
                        gridOpen={gridOpen}
                        zoom={zoom}
                        canZoomOut={zoom > TRACK_EDITOR_ZOOM_STEPS[0]}
                        canZoomIn={zoom < TRACK_EDITOR_ZOOM_STEPS.at(-1)}
                        onPrevious={() => goTo(previousRow)}
                        onNext={() => goTo(nextRow)}
                        onToggle={() => waveRef.current?.toggle()}
                        onVolume={changeVolume}
                        onQuantize={() => setQuantize((q) => !q)}
                        onFollow={() => setFollow((f) => !f)}
                        onGrid={() => setGridOpen((open) => !open)}
                        onZoom={zoomBy}
                        loop={loop}
                        hasBeats={hasTempo(grid)}
                        beatLength={beatLength}
                        locked={!editable}
                        onLoopIn={markLoopIn}
                        onLoopOut={markLoopOut}
                        onLoop={toggleLoop}
                        onBeatLength={setBeatLength}
                        onBeatLoop={startBeatLoop}
                        onResize={changeLength}
                        onMemory={() => setCue(MEMORY_SLOT)}
                    />
                </>
            )}
            {/* One list for both layouts: opening a track keeps its scroll and search. */}
            <div className={`min-h-0 flex ${track ? 'h-[280px] shrink-0' : 'flex-1'}`}>
                {track && (
                    <CuePads
                        markers={markers}
                        beats={grid}
                        notice={cueText('No hot cues')}
                        locked={!editable || !ready}
                        selectedId={selectedId}
                        onJump={jump}
                        onSet={setCue}
                        onClear={clearSlot}
                        renaming={renaming}
                        onRename={rename}
                        onMenu={openCueMenu}
                    />
                )}
                {track && (
                    <CueList
                        markers={markers}
                        notice={cueText('No memory cues')}
                        locked={!editable}
                        selectedId={selectedId}
                        onJump={jump}
                        onRemove={remove}
                        renaming={renaming}
                        onRename={rename}
                        onMenu={openCueMenu}
                    />
                )}
                <EditorTrackList
                    libraryKey={libraryKey}
                    source={source}
                    onSource={setSource}
                    opened={opened}
                    markedId={trackId}
                    markedRow={openRow}
                    edited={edited}
                    editedGrids={editedGrids}
                    leftRows={leftRows}
                    active={active}
                    onOpen={openFromList}
                    onOpenStudio={onOpenStudio}
                    onSorted={setSorted}
                />
            </div>
            {cueMenu.render(cueMenuOf)}
        </div>
    );
};

export default TrackEditorView;
