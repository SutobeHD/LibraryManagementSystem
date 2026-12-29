/**
 * DjEditDaw — Root container for the DJ Edit DAW.
 *
 * Responsibilities (slim — heavy lifting lives in helpers under daw/):
 *   • Owns DAW state via useReducer(extendedReducer, …)
 *   • Loads / decodes / analyses audio for an active track
 *   • Owns the live playhead store (usePlayheadClock): playback ticks
 *     bypass the reducer, `state.playhead` is the parked cursor only
 *   • Wires transport / editing handlers used by both the toolbar and the
 *     keyboard-shortcut hook (split / ripple-delete / play / stop / jump-to /
 *     export / auto-cue)
 *   • Delegates project persistence to useDawProject,
 *     key-event handlers to useDawKeyhandlers, and keyboard binding +
 *     configurable shortcut loading to useDawShortcuts (`active`: the editor
 *     is the visible view; it stays mounted, hidden, after its first visit).
 *   • Renders <DawLayout> with the panel children wired up.
 */
import React, { useState, useReducer, useCallback, useEffect, useRef, lazy } from 'react';
import toast from 'react-hot-toast';

// Engine imports
import { createInitialState, dawReducer, snapToGrid } from '../../audio/DawState';
import { gridAnchorSec } from '../../audio/beatGrid';
import { autoCueMarkers } from '../../audio/trackCues';
import * as DawEngine from '../../audio/DawEngine';

// UI imports
import DawToolbar from './DawToolbar';
import DawTimeline from './DawTimeline';
import DawControlStrip from './DawControlStrip';
import DawBrowser from './DawBrowser';
import WaveformOverview from './WaveformOverview';
import ExportModal from './ExportModal';
import DawLayout from './DawLayout';
import useDawProject from './useDawProject';
import useDawKeyhandlers from './useDawKeyhandlers';
import useDawShortcuts from './useDawShortcuts';
import useTrackLoader from './useTrackLoader';
import { usePlayheadClock } from './usePlayheadClock';
import useLoadedRow from '../../hooks/useLoadedRow';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { log } from '../../utils/log';
import { onOtherSoundStart } from '../../utils/soundEvents';
import { refreshTrack } from '../../utils/trackRefresh';

const DawScrollbar = lazy(() => import('./DawScrollbar'));

// ─── EXTENDED REDUCER ──────────────────────────────────────────────────────────

function extendedReducer(state, action) {
    // Handle palette clips (not in core reducer)
    if (action.type === 'SET_PALETTE_CLIPS') {
        return { ...state, paletteClips: action.payload };
    }
    return dawReducer(state, action);
}

// ─── MAIN COMPONENT ────────────────────────────────────────────────────────────

const DjEditDaw = ({
    track: initialTrack,
    active = true,
    libraryKey = '',
    droppedPicks = 0,
    onTrackTaken,
}) => {
    log.info('[DjEditDaw] Mounting with track:', initialTrack);
    const [state, dispatch] = useReducer(extendedReducer, null, () => createInitialState());

    // Diagnostic hook — exposes the live DAW state on `window.__dawState`
    // so the user can dump regions/clipboard from DevTools when debugging
    // visual-vs-audio mismatches. Read-only; mutations are not reflected.
    // Assigned in an effect (not during render) and cleared on unmount so
    // the global does not pin the decoded AudioBuffer after the DAW closes.
    useEffect(() => {
        window.__dawState = state;
        window.__dawDispatch = dispatch;
    }, [state]);
    useEffect(
        () => () => {
            delete window.__dawState;
            delete window.__dawDispatch;
        },
        []
    );
    const [showExport, setShowExport] = useState(false);
    const [activeTrack, setActiveTrack] = useState(initialTrack);
    const [isLibraryCollapsed, setIsLibraryCollapsed] = useState(false);
    const hasInitialized = useRef(false);
    // When set (to a timeline-time number), the next regions-changed effect
    // will resume playback from that position with the freshly-mutated
    // regions array. Used by paste/duplicate to make audio reflect new
    // regions immediately instead of after the user manually re-pressing
    // play. Cleared once consumed.
    const pendingResumeAt = useRef(null);

    // ─── PROJECT PERSISTENCE (open / save / file dialog) ─────────────────
    const {
        fileInputRef,
        skipNextAutoLoad,
        loads,
        handleSave,
        handleOpen,
        handleFileSelect,
        handleOpenProject,
        pickTrack,
        mayReplace,
        keepOpenTrack,
        asking,
    } = useDawProject({ state, dispatch, setActiveTrack, active, droppedPicks });

    // A pick in another view. The same track with a new path (Smart Rename) is not a new
    // selection: loading it again would throw the unsaved edit away.
    const pickedTrack = useLoadedRow(initialTrack, true);
    // A pick is handed back once it is decided (loaded or refused), so picking the same row
    // again is a new pick.
    useEffect(() => {
        if (pickedTrack) pickTrack(pickedTrack).then(() => onTrackTaken?.(pickedTrack));
    }, [pickedTrack]);

    // Smart Rename moved the open file: export and save need its new path.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => {
                const { filepath } = refreshTrack(state.trackMeta, changes);
                if (filepath !== state.trackMeta.filepath) {
                    dispatch({ type: 'SET_TRACK_META', payload: { filepath } });
                }
                // Picked, but its audio is still loading: from the new path.
                const id = activeTrack?.TrackID || activeTrack?.ID || activeTrack?.id;
                const moved = refreshTrack(activeTrack, changes);
                if (
                    moved?.path !== activeTrack?.path &&
                    String(id) !== String(state.trackMeta.id)
                ) {
                    setActiveTrack(moved);
                }
            }),
        [state.trackMeta, activeTrack]
    );

    // ── LIFECYCLE CLEANUP ──
    useEffect(() => {
        return () => {
            log.info('[DjEditDaw] Unmounting, disposing DawEngine...');
            DawEngine.dispose();
        };
    }, []);

    // ── LOAD TRACK (audio decode + tempo map + waveform peaks) ──
    useTrackLoader({
        activeTrack,
        dispatch,
        skipNextAutoLoad,
        loads,
        mayReplace,
        keepOpenTrack,
        hasInitialized,
    });

    // ── LIVE PLAYHEAD (outside the reducer) ──
    // Playback ticks go to this store, not to dispatch — the memoised DAW
    // children only re-render on discrete changes. The canvas reads
    // DawEngine directly; TimeChip / overview line subscribe to the store.
    const playheadStore = usePlayheadClock({
        isPlaying: state.isPlaying,
        playhead: state.playhead,
    });

    // Playback stopped or ran out: park the reducer playhead where the
    // audio was, so the next play resumes there.
    const finishPlayback = useCallback(() => {
        dispatch({ type: 'SET_PLAYHEAD', payload: playheadStore.getTime() });
        dispatch({ type: 'SET_PLAYING', payload: false });
    }, [playheadStore]);

    // ─── RESUME PLAYBACK AFTER MID-PLAYBACK PASTE / DUPLICATE ─────
    // The keyboard handler stops Web Audio + sets pendingResumeAt before
    // dispatching PASTE_INSERT or DUPLICATE_SELECTION. This effect then
    // fires after React commits the new regions array and re-schedules
    // playback with the fresh regions, starting from the captured time.
    // Without it, the audio engine would keep playing the source.start()
    // calls it had queued before the mutation — the user's reported
    // "audio von davor" symptom.
    useEffect(() => {
        const resumeAt = pendingResumeAt.current;
        if (resumeAt == null) return;
        pendingResumeAt.current = null;
        if (!state.sourceBuffer) return;
        DawEngine.playRegions(
            state.regions,
            state.sourceBuffer,
            resumeAt,
            state.loopEnabled ? state.loopEnd : null,
            finishPlayback
        );
        dispatch({ type: 'SET_PLAYING', payload: true });
    }, [state.regions]);

    // ── AUTO CUE ──
    const handleAutoCue = useCallback(() => {
        if (!state.sourceBuffer) {
            toast.error('Load a track first');
            return;
        }
        const { total, missing } = autoCueMarkers(state);
        if (total === 0) {
            toast.error('No downbeat found for 16-bar markers');
            return;
        }
        if (missing.length === 0) {
            toast('The 16-bar markers are already set');
            return;
        }
        dispatch({ type: 'PUSH_UNDO', payload: 'Auto-Cue' });
        for (const cue of missing) dispatch({ type: 'ADD_MEMORY_CUE', payload: cue });
        toast.success(`Added ${missing.length} memory cues at 16-bar intervals`);
    }, [
        state.sourceBuffer,
        state.tempoMap,
        state.bpm,
        state.gridOffsetSec,
        state.regions,
        state.totalDuration,
        state.memoryCues,
    ]);

    // ── TRANSPORT CONTROLS ──
    const handlePlay = useCallback(async () => {
        // EC6: race-condition guard — block play if buffer not yet decoded
        if (!state.sourceBuffer) {
            toast.error('Track still loading — please wait...', {
                id: 'play-guard',
                duration: 2000,
            });
            return;
        }

        await DawEngine.resumeContext();
        dispatch({ type: 'SET_PLAYING', payload: true });

        DawEngine.playRegions(
            state.regions,
            state.sourceBuffer,
            state.playhead,
            state.loopEnabled ? state.loopEnd : null,
            finishPlayback
        );
    }, [
        state.regions,
        state.sourceBuffer,
        state.playhead,
        state.loopEnabled,
        state.loopEnd,
        finishPlayback,
    ]);

    const handleStop = useCallback(() => {
        // Capture before stopPlayback(): a stopped engine reports its start
        // offset, not the position it stopped at.
        playheadStore.setTime(playheadStore.getLiveTime());
        DawEngine.stopPlayback();
        finishPlayback();
    }, [playheadStore, finishPlayback]);

    // The Track-Editor started: one sound at a time.
    useEffect(() => {
        if (!state.isPlaying) return undefined;
        return onOtherSoundStart('studio', handleStop);
    }, [state.isPlaying, handleStop]);

    const handleJumpTo = useCallback(
        (time) => {
            const wasPlaying = state.isPlaying;
            if (wasPlaying) {
                DawEngine.stopPlayback();
                playheadStore.setTime(time);
            }
            dispatch({ type: 'SET_PLAYHEAD', payload: time });
            if (wasPlaying) {
                // Restart playback from new position
                setTimeout(() => {
                    DawEngine.playRegions(
                        state.regions,
                        state.sourceBuffer,
                        time,
                        null,
                        finishPlayback
                    );
                }, 50);
            }
        },
        [state.isPlaying, state.regions, state.sourceBuffer, playheadStore, finishPlayback]
    );

    const handleLoadTrack = useCallback((track) => pickTrack(track, { reload: true }), [pickTrack]);

    const handleExport = useCallback(() => {
        if (!state.sourceBuffer || state.regions.length === 0) {
            toast.error('Nothing to export');
            return;
        }
        setShowExport(true);
    }, [state.sourceBuffer, state.regions]);

    // ── EDITING ACTIONS ──
    const handleSplit = useCallback(() => {
        // Snap playhead for split if enabled
        let splitTime = playheadStore.getLiveTime();
        if (state.snapEnabled && !state.slipMode && state.bpm > 0) {
            const firstBeatSec = gridAnchorSec(state.tempoMap) + (state.gridOffsetSec || 0);
            splitTime = snapToGrid(splitTime, state.bpm, state.snapDivision, firstBeatSec);
        }

        // Find region at playhead
        const region = state.regions.find(
            (r) => splitTime > r.timelineStart && splitTime < r.timelineStart + r.duration
        );
        if (!region) {
            toast.error('No region at playhead');
            return;
        }

        dispatch({ type: 'PUSH_UNDO', payload: 'Split' });
        dispatch({
            type: 'SPLIT_REGION_AT',
            payload: { regionId: region.id, splitTime },
        });
        toast.success('Region split', { duration: 1500 });
    }, [
        state.regions,
        playheadStore,
        state.snapEnabled,
        state.slipMode,
        state.bpm,
        state.snapDivision,
        state.tempoMap,
        state.gridOffsetSec,
    ]);

    const handleRippleDelete = useCallback(() => {
        if (state.selectedRegionIds.size === 0) {
            toast.error('No region selected');
            return;
        }

        dispatch({ type: 'PUSH_UNDO', payload: 'Ripple Delete' });
        for (const id of state.selectedRegionIds) {
            dispatch({ type: 'RIPPLE_DELETE', payload: id });
        }
        toast.success('Deleted', { duration: 1500 });
    }, [state.selectedRegionIds]);

    // ── REGION CLICK ──
    const handleRegionClick = useCallback((region, e) => {
        if (e.ctrlKey || e.metaKey) {
            dispatch({ type: 'TOGGLE_SELECT_REGION', payload: region.id });
        } else {
            dispatch({ type: 'SELECT_REGION', payload: region.id });
        }
    }, []);

    // ─── KEYBOARD SHORTCUTS ───────────────────────────────────────────────
    const {
        handlers: keyHandlers,
        onShiftDown,
        onShiftUp,
        onHotcue,
    } = useDawKeyhandlers({
        state,
        dispatch,
        playheadStore,
        pendingResumeAt,
        handlePlay,
        handleStop,
        handleSplit,
        handleRippleDelete,
        handleSave,
        handleOpen,
        handleJumpTo,
    });
    useDawShortcuts({
        active: active && !asking, // keys must not edit behind the "Unsaved changes" question
        handlers: keyHandlers,
        onShiftDown,
        onShiftUp,
        onHotcue,
    });

    // Stable callbacks + sliced props below: inline lambdas or the whole
    // `state` object would defeat React.memo on every reducer update.
    const openExport = useCallback(() => setShowExport(true), []);
    const closeExport = useCallback(() => setShowExport(false), []);
    const toggleLibrary = useCallback(() => setIsLibraryCollapsed((prev) => !prev), []);
    const firstBeatSec = gridAnchorSec(state.tempoMap) + (state.gridOffsetSec || 0);

    // ── RENDER ──
    try {
        return (
            <DawLayout
                activeTrack={activeTrack}
                isLibraryCollapsed={isLibraryCollapsed}
                onOpen={handleOpen}
                toolbar={
                    <DawToolbar
                        project={state.project}
                        trackMeta={state.trackMeta}
                        bpm={state.bpm}
                        snapEnabled={state.snapEnabled}
                        dispatch={dispatch}
                        onSave={handleSave}
                        onOpen={handleOpen}
                        onExport={handleExport}
                        onSplit={handleSplit}
                        onRippleDelete={handleRippleDelete}
                        onAutoCue={handleAutoCue}
                    />
                }
                overview={
                    <WaveformOverview
                        fallbackPeaks={state.fallbackPeaks}
                        bandPeaks={state.bandPeaks}
                        totalDuration={state.totalDuration}
                        zoom={state.zoom}
                        scrollX={state.scrollX}
                        playheadStore={playheadStore}
                        dispatch={dispatch}
                    />
                }
                timeline={
                    <DawTimeline
                        active={active}
                        state={state}
                        dispatch={dispatch}
                        onRegionClick={handleRegionClick}
                    />
                }
                scrollbar={
                    <DawScrollbar
                        totalDuration={state.totalDuration}
                        zoom={state.zoom}
                        scrollX={state.scrollX}
                        dispatch={dispatch}
                    />
                }
                controlStrip={
                    <DawControlStrip
                        dispatch={dispatch}
                        playheadStore={playheadStore}
                        isPlaying={state.isPlaying}
                        bpm={state.bpm}
                        totalDuration={state.totalDuration}
                        zoom={state.zoom}
                        snapEnabled={state.snapEnabled}
                        snapDivision={state.snapDivision}
                        loopEnabled={state.loopEnabled}
                        hotCues={state.hotCues}
                        memoryCues={state.memoryCues}
                        loops={state.loops}
                        activeLoopIndex={state.activeLoopIndex}
                        canUndo={state.undoStack.length > 0}
                        canRedo={state.redoStack.length > 0}
                        hasSelection={state.selectedRegionIds?.size > 0}
                        clipboardEmpty={state.clipboard?.length === 0}
                        waveformStyle={state.waveformStyle}
                        firstBeatSec={firstBeatSec}
                        onPlay={handlePlay}
                        onStop={handleStop}
                        onSplit={handleSplit}
                        onRippleDelete={handleRippleDelete}
                        onJumpTo={handleJumpTo}
                        onExport={openExport}
                    />
                }
                browser={
                    <DawBrowser
                        libraryKey={libraryKey}
                        onLoadTrack={handleLoadTrack}
                        onOpenProject={handleOpenProject}
                        projectFile={state.project.filepath}
                        isCollapsed={isLibraryCollapsed}
                        onToggleCollapse={toggleLibrary}
                    />
                }
                exportModal={showExport && <ExportModal state={state} onClose={closeExport} />}
                fileInput={
                    <input
                        type="file"
                        ref={fileInputRef}
                        onChange={handleFileSelect}
                        accept=".rbep"
                        className="hidden"
                    />
                }
            />
        );
    } catch (err) {
        console.error('[DjEditDaw] Render Error:', err);
        return (
            <div className="flex items-center justify-center h-full text-red-500 bg-mx-deepest">
                <div className="text-center">
                    <h3 className="font-bold text-xl">DAW Render Error</h3>
                    <pre className="text-xs mt-2 text-left bg-black/50 p-4 rounded">
                        {err.message}
                    </pre>
                </div>
            </div>
        );
    }
};

export default DjEditDaw;
