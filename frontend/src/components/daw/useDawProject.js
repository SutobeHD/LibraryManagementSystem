/**
 * useDawProject — Project persistence hook for the DJ Edit DAW
 *
 * Owns:
 *   • File input ref used by the hidden <input type="file" />
 *   • `skipNextAutoLoad` ref so the activeTrack effect can be bypassed when
 *     a .rbep project has already hydrated regions + audio.
 *   • Open / save / file-select handlers and the buildProjectFromState helper.
 *
 * Exposes handlers consumed by the toolbar and keyboard shortcuts:
 *   handleSave, handleOpen, handleFileSelect, handleOpenProject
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
import { promptModal } from '../PromptModal';
import { TOAST_DURATION_LONG_MS } from '../../config/constants';
import { ownFileName, saveProject } from './projectSave';

// state.project.filepath: the project's own file in the project folder ('<name>.rbep'),
// '' until its first save. Save writes over that file only; see projectSave.js.
export default function useDawProject({ state, dispatch, setActiveTrack }) {
    const fileInputRef = useRef(null);

    // handleSave reads the latest state through this ref: depending on
    // `state` directly gave it a new identity on every reducer update,
    // which re-rendered the memoised toolbar and re-bound the keyboard
    // shortcuts several times per second during playback.
    const stateRef = useRef(state);
    useEffect(() => {
        stateRef.current = state;
    }, [state]);

    // Set to true when handleFileSelect has loaded a .rbep project — tells the
    // activeTrack loadTrack useEffect to skip re-initializing the regions/audio,
    // so it doesn't overwrite the 9 parsed regions with a single default region.
    const skipNextAutoLoad = useRef(false);
    // A second Ctrl+S while the first save runs would find the first one's file and ask
    // for another name.
    const savingRef = useRef(false);

    const handleOpen = useCallback(() => {
        if (fileInputRef.current) {
            fileInputRef.current.click();
        }
    }, []);

    // Hydrates the DAW from .rbep text: a picked file or a project from the DAW browser.
    // `ownFile`: the file's name in the project folder (a listed project saves back over it);
    // '' for a picked file, which is saved as a new project.
    const openProjectXml = useCallback(
        async (xmlString, fileName, ownFile = '') => {
            let audioPath = '';
            try {
                toast.loading('Opening project...', { id: 'daw-open' });

                // Parse the XML content directly
                const project = parseRbep(xmlString);

                if (!project.tracks || project.tracks.length === 0) {
                    toast.error('No tracks in project', { id: 'daw-open' });
                    return;
                }

                const trackData = project.tracks[0];
                audioPath = trackData.song.filepath || trackData.song.Location;

                if (!audioPath) {
                    toast.error('Project track missing audio path', { id: 'daw-open' });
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

                dispatch({ type: 'HYDRATE', payload: newState });
                // Prevent the activeTrack useEffect from re-initializing audio + regions.
                // Without this flag, the useEffect would replace the 9 parsed regions
                // with a single default region spanning the full source (= original song).
                skipNextAutoLoad.current = true;
                setActiveTrack(newState.trackMeta);
                toast.success(`Opened: ${projectName}`, { id: 'daw-open' });
            } catch (err) {
                console.error(err);
                if (err.message.includes('fetch')) {
                    // If fetch failed, it might be backend or path issue
                    toast.error(`Failed to load: ${err.message} (${audioPath || 'Unknown Path'})`, {
                        id: 'daw-open',
                        duration: TOAST_DURATION_LONG_MS,
                    });
                } else {
                    toast.error(`Failed to open project: ${err.message}`, {
                        id: 'daw-open',
                        duration: TOAST_DURATION_LONG_MS,
                    });
                }
            }
        },
        [dispatch, setActiveTrack]
    );

    const handleFileSelect = useCallback(
        async (e) => {
            const file = e.target.files[0];
            if (!file) return;

            // Reset input value to allow re-selecting same file
            e.target.value = null;

            const reader = new FileReader();
            reader.onload = (ev) => openProjectXml(ev.target.result, file.name);
            reader.readAsText(file);
        },
        [openProjectXml]
    );

    const handleSave = useCallback(async () => {
        if (savingRef.current) return;
        savingRef.current = true;
        const state = stateRef.current;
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
            if (!saved) return; // cancelled
            dispatch({
                type: 'SET_PROJECT',
                payload: { name: saved.name, filepath: `${saved.fileName}.rbep`, dirty: false },
            });
            toast.success(`Project saved: ${saved.fileName}`);
        } catch (err) {
            console.error('[useDawProject] save failed', err);
            toast.error(`Save failed: ${err.response?.data?.detail || err.message}`);
        } finally {
            savingRef.current = false;
        }
    }, [dispatch]);

    // A project from the DAW browser's list ({ name, filename }): the browser has no path to
    // hand a file picker, so the file comes from the project folder through the backend.
    const handleOpenProject = useCallback(
        async (prj) => {
            try {
                const xmlString = await fetchProjectXml(prj.name);
                const fileName = prj.filename || `${prj.name}.rbep`;
                await openProjectXml(xmlString, fileName, fileName);
            } catch (err) {
                console.error('[useDawProject] open from project list failed', err);
                toast.error(`Failed to open project: ${err.message}`, {
                    id: 'daw-open',
                    duration: TOAST_DURATION_LONG_MS,
                });
            }
        },
        [openProjectXml]
    );

    return {
        fileInputRef,
        skipNextAutoLoad,
        handleSave,
        handleOpen,
        handleFileSelect,
        handleOpenProject,
    };
}
