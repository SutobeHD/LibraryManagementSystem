/**
 * transportReducer — playhead, BPM, zoom/scroll, snap-grid, edit-mode,
 * project metadata, and audio-source actions.
 *
 * Owns playback transport state (playhead, isPlaying, dead-reckoning
 * sync, loop range), tempo (BPM, tempo maps, grid offset), view state
 * (zoom, scroll, waveform style, snap, active tool), and the
 * non-region "shell" actions (project meta, track meta, source
 * buffer, peaks). These were grouped together because none of them
 * touch regions/cues/loops/selection/history.
 */

/**
 * Transport-domain reducer. Returns `state` unchanged for actions it
 * doesn't own — the barrel composes this with the other sub-reducers.
 *
 * @param {Object} state
 * @param {Object} action
 * @returns {Object}
 */
export function transportReducer(state, action) {
    switch (action.type) {
        // ── Project ──────────────────────────
        case 'SET_PROJECT':
            return { ...state, project: { ...state.project, ...action.payload } };

        // A save answers for the state it wrote (`written`). By then another track or project
        // can be open, or this one renamed: giving it the file would make its next save write
        // over what was just saved. What was edited meanwhile is not in the file either.
        case 'PROJECT_SAVED': {
            const { written, name, filepath } = action.payload;
            if (
                state.trackMeta !== written.trackMeta ||
                state.project.name !== written.project.name
            ) {
                return state;
            }
            const dirty = state.project !== written.project && state.project.dirty;
            return { ...state, project: { ...state.project, name, filepath, dirty } };
        }

        case 'SET_TRACK_META':
            return { ...state, trackMeta: { ...state.trackMeta, ...action.payload } };

        case 'MARK_DIRTY':
            return { ...state, project: { ...state.project, dirty: true } };

        case 'MARK_CLEAN':
            return { ...state, project: { ...state.project, dirty: false } };

        // ── Audio ────────────────────────────
        case 'SET_SOURCE_BUFFER':
            return {
                ...state,
                sourceBuffer: action.payload.buffer,
                totalDuration: action.payload.buffer?.duration || 0,
            };

        case 'SET_BAND_PEAKS':
            return { ...state, bandPeaks: action.payload };

        case 'SET_FALLBACK_PEAKS':
            return { ...state, fallbackPeaks: action.payload };

        // ── Tempo ────────────────────────────
        case 'SET_BPM':
            return { ...state, bpm: action.payload };

        // A manual grid shift belongs to the grid it shifted — a new track's
        // Rekordbox grid starts unshifted.
        case 'SET_TEMPO_MAP':
            return { ...state, tempoMap: action.payload, gridOffsetSec: 0 };

        case 'SET_MASTER_TEMPO_MAP':
            return { ...state, masterTempoMap: action.payload };

        // ── Transport ────────────────────────
        // SET_PLAYHEAD / SET_SCROLL_X return `state` itself when the value
        // is unchanged so React bails out of the re-render. The timeline's
        // auto-follow re-sends scrollX several times per second during
        // playback, often with the same value (view not moving yet).
        case 'SET_PLAYHEAD': {
            const playhead = Math.max(0, action.payload);
            return playhead === state.playhead ? state : { ...state, playhead };
        }

        case 'SET_PLAYING':
            return { ...state, isPlaying: action.payload };

        // ── Dead Reckoning ───────────────────
        case 'SET_DEAD_RECKONING_SYNC':
            return { ...state, deadReckoning: { ...state.deadReckoning, ...action.payload } };

        case 'TOGGLE_LOOP':
            return { ...state, loopEnabled: !state.loopEnabled };

        case 'SET_LOOP_RANGE':
            return {
                ...state,
                loopStart: action.payload.start,
                loopEnd: action.payload.end,
                loopEnabled: true,
            };

        // ── View ─────────────────────────────
        case 'SET_ZOOM':
            return { ...state, zoom: Math.max(10, Math.min(2000, action.payload)) };

        case 'SET_SCROLL_X': {
            const scrollX = Math.max(-200, action.payload);
            return scrollX === state.scrollX ? state : { ...state, scrollX };
        }

        case 'SET_WAVEFORM_STYLE':
            return { ...state, waveformStyle: action.payload };

        case 'SHIFT_GRID': {
            const delta = action.payload; // seconds
            return {
                ...state,
                gridOffsetSec: (state.gridOffsetSec || 0) + delta,
                project: { ...state.project, dirty: true },
            };
        }

        case 'ADJUST_BPM': {
            const delta = action.payload; // bpm
            return {
                ...state,
                bpm: Math.max(1, (state.bpm || 120) + delta),
                project: { ...state.project, dirty: true },
            };
        }

        case 'TOGGLE_SNAP':
            return { ...state, snapEnabled: !state.snapEnabled };

        case 'SET_SNAP_DIVISION':
            return { ...state, snapDivision: action.payload };

        case 'SET_SLIP_MODE':
            return { ...state, slipMode: action.payload };

        case 'SET_TOOL':
            return { ...state, activeTool: action.payload };

        default:
            return state;
    }
}
