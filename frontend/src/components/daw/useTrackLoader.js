/**
 * useTrackLoader — Effect hook that hydrates DAW state when activeTrack changes.
 *
 * Decodes the audio, builds the tempo map and hands the track to the DAW as one new project:
 * a single region over the whole track, with its Rekordbox cues. Waveform peaks follow
 * (preferring the backend 3-band Butterworth waveform, falling back to client-side
 * BiquadFilter LOD).
 *
 * Skips the auto-load entirely when `skipNextAutoLoad.current` is the active track — set by
 * useDawProject after a .rbep open so the 9 parsed edit regions aren't overwritten by a
 * single default region.
 */
import { useEffect } from 'react';
import toast from 'react-hot-toast';

import * as DawEngine from '../../audio/DawEngine';
import { createEmptyProject } from '../../audio/DawState';
import { buildTempoMap } from '../../audio/RbepSerializer';
import { beatGridToTempoMap } from '../../audio/beatGrid';
import { loadTrackCues } from '../../audio/trackCues';
import AudioBandAnalyzer from '../../utils/AudioBandAnalyzer';
import api, { fetchTrackBeatGrid } from '../../api/api';
import { log } from '../../utils/log';
import { trackFile, trackId as idOfTrack } from './useUnsavedGuard';

/**
 * Convert backend waveform data ({low, mid, high} float arrays 0-1)
 * into the {min, max} peak format that DawTimeline expects.
 * Backend Butterworth 4th-order filters produce higher quality than
 * client-side BiquadFilter.
 */
function convertBackendWaveform(data) {
    const toPeaks = (arr) => arr.map((v) => ({ min: -Math.abs(v), max: Math.abs(v) }));

    return {
        low: toPeaks(data.low),
        mid: toPeaks(data.mid),
        high: toPeaks(data.high),
    };
}

export default function useTrackLoader({
    activeTrack,
    dispatch,
    skipNextAutoLoad,
    loads,
    mayReplace,
    keepOpenTrack,
    hasInitialized,
}) {
    useEffect(() => {
        if (!activeTrack) return undefined;

        // Skip auto-load if the track was just hydrated from a .rbep project file.
        // handleFileSelect has already loaded the audio, parsed 9 edit regions, and
        // dispatched HYDRATE — running loadTrack() here would overwrite those regions
        // with a single default full-track region, making the export equal the original.
        if (skipNextAutoLoad.current === activeTrack) {
            log.debug('[DjEditDaw] Skipping auto-load — already in the editor');
            return undefined;
        }

        let isActiveTrack = true;

        const loadTrack = async () => {
            const load = ++loads.current.requested; // see `loads` in useDawProject
            const toastId = `daw-load-${load}`;
            try {
                DawEngine.getAudioContext();

                const track = activeTrack;
                // /api/library/tracks returns rekordbox tracks with `path`
                // (lowercase). Older .rbep paths used `FilePath`/`filepath`/
                // `Location`. Try all four so library-list double-clicks
                // actually load instead of silently warning.
                const filepath = trackFile(track);
                if (!filepath) {
                    console.warn('[DjEditDaw] No filepath on track:', track);
                    return;
                }

                const trackId = idOfTrack(track);
                const title = track.Title || track.title || '';

                // The Rekordbox grid loads while the audio decodes. The light
                // library list carries no beatGrid, so it is fetched per track.
                const gridPromise = trackId
                    ? fetchTrackBeatGrid(trackId, { timeout: 15000 }).catch((err) => {
                          console.warn(
                              '[DjEditDaw] Beat grid unavailable, using even BPM spacing:',
                              err.message
                          );
                          return [];
                      })
                    : Promise.resolve([]);
                const cuesPromise = loadTrackCues(api, trackId);

                // Load and decode audio
                toast.loading('Loading audio...', { id: toastId });
                const audioBuffer = await DawEngine.loadAudio(filepath);

                const { cues, failed: cuesFailed } = await cuesPromise;

                // Tempo map from the Rekordbox grid; without one, even BPM spacing from 0.
                const gridTempoMap = beatGridToTempoMap(await gridPromise, audioBuffer.duration);
                const bpm = track.BPM || track.bpm || gridTempoMap[0]?.bpm || 128;
                const tempoMap =
                    gridTempoMap.length > 0
                        ? gridTempoMap
                        : buildTempoMap(bpm, 0, audioBuffer.duration * 1000);

                const onWait = () => toast.dismiss(toastId);
                if (!(await mayReplace(load, { onWait, isTrack: true }))) {
                    toast.dismiss(toastId);
                    if (isActiveTrack) keepOpenTrack();
                    return;
                }

                // Peak resolution targets — base count of `targetPeaks` peaks
                // across the full source audio. 16 000 ≈ 40 peaks/sec for a
                // 400s track — 4× the previous 4 000 base while still
                // generating in <5s in a browser via Web Audio OfflineContext.
                // 32k was tried but the BiquadFilter offline rendering of 3
                // band chains over a 408s buffer (~18M samples * 3) hung the
                // main thread for too long. The LOD pyramid below decimates
                // this base into r2/r4 for zoomed-out views.
                const targetPeaks = 16000;
                const samplesPerPixel = Math.ceil(audioBuffer.length / targetPeaks);

                // 1. Always generate mono fallback peaks first (instant, guaranteed)
                let fallbackPeaks = null;
                try {
                    fallbackPeaks = AudioBandAnalyzer.generatePeaks(audioBuffer, samplesPerPixel);
                } catch (err) {
                    console.warn('[DjEditDaw] Fallback peaks failed:', err);
                }

                // One step, starting from an empty project: until here the editor shows (and
                // Save saves) the previous track or project whole, from here on nothing of it.
                loads.current.shown = load;
                DawEngine.stopPlayback();
                const empty = createEmptyProject();
                dispatch({
                    type: 'HYDRATE',
                    payload: {
                        ...empty,
                        project: { ...empty.project, name: `${title || 'Untitled'} (Edit)` },
                        trackMeta: {
                            ...empty.trackMeta,
                            title,
                            artist: track.Artist || track.artist || '',
                            album: track.Album || track.album || '',
                            filepath,
                            id: trackId,
                        },
                        sourceBuffer: audioBuffer,
                        fallbackPeaks,
                        totalDuration: audioBuffer.duration,
                        bpm,
                        tempoMap,
                        ...cues,
                        // Initial region (entire track)
                        regions: [
                            {
                                id: crypto.randomUUID(),
                                sourceFile: filepath,
                                sourceStart: 0,
                                sourceEnd: audioBuffer.duration,
                                sourceDuration: audioBuffer.duration,
                                timelineStart: 0,
                                timelineEnd: audioBuffer.duration,
                                duration: audioBuffer.duration,
                            },
                        ],
                    },
                });

                if (cuesFailed) toast.error('Could not load the cues of this track');
                toast.loading('Analyzing waveform...', { id: toastId });

                // 2. Try backend 3-band waveform (Butterworth, Rekordbox-quality)
                let bandPeaks = null;
                try {
                    // pps (peaks-per-second) — derived from targetPeaks so
                    // backend matches client-side resolution.
                    const pps = Math.max(30, Math.ceil(targetPeaks / audioBuffer.duration));
                    const resp = await api.get('/api/audio/waveform', {
                        params: { path: filepath, pps },
                        timeout: 15000,
                    });
                    if (resp.data?.low?.length > 0) {
                        bandPeaks = convertBackendWaveform(resp.data);
                        // Backend returns single-resolution arrays — wrap into
                        // LOD shape so the renderer's LOD-aware code path
                        // (r1/r2/r4) works. We synthesise r2/r4 by decimating
                        // r1 client-side.
                        bandPeaks.lod = {
                            r1: { low: bandPeaks.low, mid: bandPeaks.mid, high: bandPeaks.high },
                            r2: {
                                low: AudioBandAnalyzer._decimatePeaks(bandPeaks.low, 2),
                                mid: AudioBandAnalyzer._decimatePeaks(bandPeaks.mid, 2),
                                high: AudioBandAnalyzer._decimatePeaks(bandPeaks.high, 2),
                            },
                            r4: {
                                low: AudioBandAnalyzer._decimatePeaks(bandPeaks.low, 4),
                                mid: AudioBandAnalyzer._decimatePeaks(bandPeaks.mid, 4),
                                high: AudioBandAnalyzer._decimatePeaks(bandPeaks.high, 4),
                            },
                        };
                    }
                } catch (err) {
                    console.warn(
                        '[DjEditDaw] Backend waveform unavailable, falling back to client-side:',
                        err.message
                    );
                }

                // 3. Fallback: client-side band splitting with multi-resolution
                // LOD (BiquadFilter — less accurate than backend Butterworth
                // but always available). Returns { low, mid, high, mono, lod }.
                if (!bandPeaks && load === loads.current.shown) {
                    try {
                        bandPeaks = await AudioBandAnalyzer.generateMultiResolutionPeaks(
                            audioBuffer,
                            samplesPerPixel
                        );
                    } catch (err) {
                        console.warn('[DjEditDaw] Band peaks failed, using mono fallback:', err);
                    }
                }

                if (load < loads.current.shown) {
                    toast.dismiss(toastId); // these peaks belong to a track no longer open
                    return;
                }
                if (bandPeaks) dispatch({ type: 'SET_BAND_PEAKS', payload: bandPeaks });
                toast.success('Track loaded', { id: toastId });
                hasInitialized.current = true;
            } catch (err) {
                console.error('[DjEditDaw] Load failed:', err);
                if (load < loads.current.shown) toast.dismiss(toastId);
                else toast.error(`Failed to load: ${err.message}`, { id: toastId });
                if (isActiveTrack) keepOpenTrack(); // so picking it again tries again
            }
        };

        loadTrack();
        return () => {
            isActiveTrack = false;
        };
    }, [activeTrack]);
}
