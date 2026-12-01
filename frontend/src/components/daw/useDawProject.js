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
    fetchProjectXml,
    parseRbep,
    projectFromDawState,
    saveRbepFile,
    stateFromRbepTrack,
} from '../../audio/RbepSerializer';
import AudioBandAnalyzer from '../../utils/AudioBandAnalyzer';
import { promptModal } from '../PromptModal';
import { TOAST_DURATION_LONG_MS } from '../../config/constants';

// app/rbep_parser.py DEFAULT_PRJ_DIR, relative to the app root /api/file/write resolves
// against: the folder /api/projects/rbep/list shows in the DAW browser.
const RBEP_PROJECT_DIR = 'archive/data/prj';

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

    const handleOpen = useCallback(() => {
        if (fileInputRef.current) {
            fileInputRef.current.click();
        }
    }, []);

    // Hydrates the DAW from .rbep text: a picked file or a project from the DAW browser.
    const openProjectXml = useCallback(
        async (xmlString, fileName) => {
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
                    filepath: null, // We don't know the full path from browser input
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
        const state = stateRef.current;
        try {
            // Prompt for name if missing or untitiled
            let projectName = state.project.name || 'Untitled Project';
            if (!state.project.name || state.project.name === 'Untitled Project') {
                const name = await promptModal({
                    title: 'Save project',
                    message: 'Enter project name:',
                    defaultValue: projectName,
                });
                if (!name) return; // User cancelled
                projectName = name;
                dispatch({
                    type: 'SET_PROJECT',
                    payload: { name: projectName, dirty: true },
                });
            }

            const project = projectFromDawState(state);
            // An opened file is saved as a copy in the project folder, never over the original.
            const fileName = projectName.replace(/[<>:"/\\|?*]/g, '_').trim() || 'Untitled Project';
            const filepath = state.project.filepath || `${RBEP_PROJECT_DIR}/${fileName}.rbep`;

            // Update project object with new name/path before saving
            project.header = { ...project.header, name: projectName };

            await saveRbepFile(project, filepath);
            dispatch({ type: 'MARK_CLEAN' });
            dispatch({
                type: 'SET_PROJECT',
                payload: { name: projectName, filepath, dirty: false },
            });
            toast.success('Project saved');
        } catch (err) {
            console.error(err);
            toast.error(`Save failed: ${err.message}`);
        }
    }, [dispatch]);

    // A project from the DAW browser's list ({ name, filename }): the browser has no path to
    // hand a file picker, so the file comes from the project folder through the backend.
    const handleOpenProject = useCallback(
        async (prj) => {
            try {
                const xmlString = await fetchProjectXml(prj.name);
                await openProjectXml(xmlString, prj.filename || `${prj.name}.rbep`);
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
