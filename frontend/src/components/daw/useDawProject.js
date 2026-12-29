/**
 * useDawProject — Project persistence hook for the DJ Edit DAW
 *
 * Owns:
 *   • File input ref used by the hidden <input type="file" />
 *   • `skipNextAutoLoad` ref so the activeTrack effect can be bypassed when
 *     a .rbep project has already hydrated regions + audio.
 *   • The guard for unsaved edits (useUnsavedGuard) in front of every way in.
 *   • `loads` ref: the order of overlapping loads, shared with useTrackLoader.
 *   • Open / save / file-select handlers. What a project file holds comes from
 *     RbepSerializer (stateFromRbepTrack, projectFromDawState).
 *
 * Exposes handlers consumed by the toolbar and keyboard shortcuts:
 *   handleSave, handleOpen, handleFileSelect, handleOpenProject, pickTrack
 *
 * The hook does NOT manage <input> rendering — the container is still
 * responsible for mounting the hidden file input and wiring fileInputRef.
 */
import { useCallback, useEffect, useRef } from 'react';
import toast from 'react-hot-toast';

import * as DawEngine from '../../audio/DawEngine';
import { createInitialState } from '../../audio/DawState';
import {
    fetchProjectNames,
    fetchProjectXml,
    parseRbep,
    projectFromDawState,
    saveRbepProject,
    stateFromRbepTrack,
} from '../../audio/RbepSerializer';
import AudioBandAnalyzer from '../../utils/AudioBandAnalyzer';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { refreshTrack } from '../../utils/trackRefresh';
import { promptModal } from '../PromptModal';
import { TOAST_DURATION_LONG_MS } from '../../config/constants';
import { ownFileName, saveProject } from './projectSave';
import useUnsavedGuard from './useUnsavedGuard';

// state.project.filepath: the project's own file in the project folder ('<name>.rbep'),
// '' until its first save. Save writes over that file only; see projectSave.js.
export default function useDawProject({
    state,
    dispatch,
    setActiveTrack,
    active = true,
    droppedPicks = 0,
}) {
    const fileInputRef = useRef(null);

    // handleSave reads the latest state through this ref: depending on
    // `state` directly gave it a new identity on every reducer update,
    // which re-rendered the memoised toolbar and re-bound the keyboard
    // shortcuts several times per second during playback.
    const stateRef = useRef(state);
    useEffect(() => {
        stateRef.current = state;
    }, [state]);

    // The activeTrack whose audio and regions are in the editor already (a .rbep project, or
    // what stayed open when a load was refused) — tells the loadTrack useEffect to skip it,
    // so it doesn't overwrite the 9 parsed regions with a single default region.
    const skipNextAutoLoad = useRef(null);
    // Loads overlap: audio decodes for seconds while the list stays clickable. Each load takes
    // the next number when it is picked; a result older than the one shown is dropped, so the
    // last pick wins and two loads never mix (one project's regions under another's file).
    const loads = useRef({ requested: 0, shown: 0 });
    // The running save. A second Ctrl+S meanwhile gets the same one: it would find the first
    // one's file and ask for another name.
    const savingRef = useRef(null);
    const settled = useRef(null); // see useUnsavedGuard

    const handleOpen = useCallback(() => {
        if (fileInputRef.current) {
            fileInputRef.current.click();
        }
    }, []);

    // True only when the project was written: not when the name prompt is cancelled, the write
    // fails or there is nothing to save.
    const save = useCallback(async () => {
        const state = stateRef.current;
        if (!state.sourceBuffer) {
            toast.error('Nothing to save');
            return false;
        }
        try {
            const project = projectFromDawState(state);
            // A picked file is saved as a copy in the project folder, never over the original.
            const saved = await saveProject({
                own: ownFileName(state.project.filepath),
                name: state.project.name,
                listNames: fetchProjectNames,
                askName: promptModal,
                write: ({ fileName, overwrite }) =>
                    saveRbepProject(project, fileName, { overwrite }),
            });
            if (!saved) return false; // cancelled
            dispatch({
                type: 'PROJECT_SAVED',
                payload: {
                    written: state,
                    name: saved.name,
                    filepath: `${saved.fileName}.rbep`,
                },
            });
            settled.current = state.project;
            toast.success(`Project saved: ${saved.fileName}`);
            return true;
        } catch (err) {
            console.error('[useDawProject] save failed', err);
            toast.error(`Save failed: ${err.response?.data?.detail || err.message}`);
            return false;
        }
    }, [dispatch]);

    const handleSave = useCallback(() => {
        savingRef.current ??= save().finally(() => {
            savingRef.current = null;
        });
        return savingRef.current;
    }, [save]);

    // A load was refused: its track must not stay the active one, or picking it again does
    // nothing. With nothing open there is none: the blank trackMeta would hide the empty state.
    const keepOpenTrack = useCallback(() => {
        const open = stateRef.current.sourceBuffer ? stateRef.current.trackMeta : null;
        skipNextAutoLoad.current = open;
        setActiveTrack(open);
    }, [setActiveTrack]);

    const { asking, startPick, mayReplace, mayLoadTrack } = useUnsavedGuard({
        stateRef,
        active,
        loads,
        settled,
        save: handleSave,
        droppedPicks,
        onKeep: keepOpenTrack,
    });

    // A track from the library view or the DAW browser; `opts` see mayLoadTrack. The answer can
    // take long (Studio hidden): a rename meanwhile must not leave the pick on its old path.
    const pickTrack = useCallback(
        async (track, opts) => {
            let picked = track;
            const stop = onLibraryTracksChanged((changes) => {
                picked = refreshTrack(picked, changes);
            });
            try {
                if (await mayLoadTrack(track, opts)) setActiveTrack(picked);
            } finally {
                stop();
            }
        },
        [mayLoadTrack, setActiveTrack]
    );

    // Hydrates the DAW from .rbep text: a picked file or a project from the DAW browser.
    // `load`: its number in `loads`. `ownFile`: the file's name in the project folder (a listed
    // project saves back over it); '' for a picked file, which is saved as a new project.
    const openProjectXml = useCallback(
        async (xmlString, fileName, load, ownFile = '') => {
            const toastId = `daw-open-${load}`;
            let audioPath = '';
            try {
                toast.loading('Opening project...', { id: toastId });

                // Parse the XML content directly
                const project = parseRbep(xmlString);

                if (!project.tracks || project.tracks.length === 0) {
                    toast.error('No tracks in project', { id: toastId });
                    return;
                }

                const trackData = project.tracks[0];
                audioPath = trackData.song.filepath || trackData.song.Location;

                if (!audioPath) {
                    toast.error('Project track missing audio path', { id: toastId });
                    return;
                }

                // Load audio for the track
                const audioBuffer = await DawEngine.loadAudio(audioPath);

                // Hydrate state: edit length, timeline grid, cues, regions, volume and
                // the file's own grids (written back on save) come from the project.
                const timeline = stateFromRbepTrack(project, trackData, audioBuffer.duration);
                const newState = createInitialState(timeline);

                const projectName =
                    project.info?.name || fileName.replace('.rbep', '') || 'Untitled Project';
                newState.project = {
                    name: projectName,
                    filepath: ownFile,
                    dirty: false,
                    bpm: timeline.bpm,
                    quantize: project.info?.quantize === 'ON',
                };

                // Set Track info — keep `duration` as source-audio length (used for waveform
                // mapping), but the timeline-level totalDuration is the edit length.
                newState.trackMeta = {
                    ...trackData.song,
                    duration: audioBuffer.duration,
                };
                newState.sourceBuffer = audioBuffer;

                // Generate waveform peaks — matches loadTrack path (32k base
                // peaks, multi-resolution LOD). The peak arrays index against
                // the SOURCE audio length (audioBuffer.duration), NOT the
                // edit timeline — this is critical for .rbep projects whose
                // editTimelineEnd can differ from audioBuffer.duration.
                const samplesPerPixel = Math.ceil(audioBuffer.length / 16000);
                const fallback = AudioBandAnalyzer.generatePeaks(audioBuffer, samplesPerPixel);
                newState.fallbackPeaks = fallback;
                try {
                    const bandPeaks = await AudioBandAnalyzer.generateMultiResolutionPeaks(
                        audioBuffer,
                        samplesPerPixel
                    );
                    newState.bandPeaks = bandPeaks;
                } catch (err) {
                    console.warn('[DjEditDaw] Band peaks failed during open, using fallback:', err);
                }

                // Resume context and play (optional)
                await DawEngine.resumeContext();

                if (!(await mayReplace(load, { onWait: () => toast.dismiss(toastId) }))) {
                    toast.dismiss(toastId);
                    return;
                }
                loads.current.shown = load;
                DawEngine.stopPlayback(); // the old project's audio would play on
                dispatch({ type: 'HYDRATE', payload: newState });
                // Prevent the activeTrack useEffect from re-initializing audio + regions.
                // Without this flag, the useEffect would replace the 9 parsed regions
                // with a single default region spanning the full source (= original song).
                skipNextAutoLoad.current = newState.trackMeta;
                setActiveTrack(newState.trackMeta);
                toast.success(`Opened: ${projectName}`, { id: toastId });
            } catch (err) {
                console.error(err);
                if (err.message.includes('fetch')) {
                    // If fetch failed, it might be backend or path issue
                    toast.error(`Failed to load: ${err.message} (${audioPath || 'Unknown Path'})`, {
                        id: toastId,
                        duration: TOAST_DURATION_LONG_MS,
                    });
                } else {
                    toast.error(`Failed to open project: ${err.message}`, {
                        id: toastId,
                        duration: TOAST_DURATION_LONG_MS,
                    });
                }
            }
        },
        [dispatch, setActiveTrack, mayReplace]
    );

    const handleFileSelect = useCallback(
        async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            // Reset input value to allow re-selecting same file
            e.target.value = null;

            const load = startPick();
            if (!(await mayReplace(load))) return;
            const reader = new FileReader();
            reader.onload = (ev) => openProjectXml(ev.target.result, file.name, load);
            reader.readAsText(file);
        },
        [openProjectXml, startPick, mayReplace]
    );

    // A project from the DAW browser's list ({ name, filename }): the browser has no path to
    // hand a file picker, so the file comes from the project folder through the backend.
    const handleOpenProject = useCallback(
        async (prj) => {
            const load = startPick();
            if (!(await mayReplace(load))) return;
            try {
                const xmlString = await fetchProjectXml(prj.name);
                const fileName = prj.filename || `${prj.name}.rbep`;
                await openProjectXml(xmlString, fileName, load, fileName);
            } catch (err) {
                console.error('[useDawProject] open from project list failed', err);
                toast.error(`Failed to open project: ${err.message}`, {
                    duration: TOAST_DURATION_LONG_MS,
                });
            }
        },
        [openProjectXml, startPick, mayReplace]
    );

    return {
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
    };
}
