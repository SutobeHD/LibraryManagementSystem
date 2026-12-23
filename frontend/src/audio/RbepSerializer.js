/**
 * RbepSerializer — .rbep XML Parser/Serializer
 *
 * Handles the critical Beat ↔ Seconds conversion for Rekordbox Edit Project files.
 * The .rbep format stores section positions as BEAT INDICES, not seconds.
 * This module converts between the two using a tempo map.
 *
 * Also handles POSITION_MARK nodes for cue points and loops (standard Rekordbox XML schema).
 */

import { stateToCuePoints, cuePointsToState } from './dawState/helpers.js';

// ─── TEMPO MAP UTILITIES ───────────────────────────────────────────────────────

/**
 * Build a tempo map for a constant-BPM track.
 * Each entry: { index, bpm, positionMs }
 *
 * @param {number} bpm - Track BPM
 * @param {number} firstBeatMs - Position of the first beat in milliseconds
 * @param {number} durationMs - Total track duration in milliseconds
 * @returns {Array<{index: number, bpm: number, positionMs: number}>}
 */
export function buildTempoMap(bpm, firstBeatMs, durationMs) {
    const msPerBeat = 60000 / bpm;
    const map = [];
    let pos = firstBeatMs;
    let index = 0;

    while (pos < durationMs) {
        map.push({ index, bpm, positionMs: pos });
        pos += msPerBeat;
        index++;
    }

    return map;
}

/**
 * Convert a beat index to seconds using a tempo map.
 * Handles variable BPM by interpolating between tempo map entries.
 *
 * @param {number} beatIndex - Beat index (can be fractional)
 * @param {Array<{index: number, bpm: number, positionMs: number}>} tempoMap
 * @returns {number} Time in seconds
 */
export function beatsToSeconds(beatIndex, tempoMap) {
    if (!tempoMap || tempoMap.length === 0) return 0;

    // Find the surrounding tempo map entries
    let lower = tempoMap[0];
    let upper = null;

    for (let i = 0; i < tempoMap.length; i++) {
        if (tempoMap[i].index <= beatIndex) {
            lower = tempoMap[i];
            upper = tempoMap[i + 1] || null;
        } else {
            break;
        }
    }

    // Interpolate from the lower entry
    const msPerBeat = 60000 / lower.bpm;
    const beatOffset = beatIndex - lower.index;
    const posMs = lower.positionMs + beatOffset * msPerBeat;

    return posMs / 1000;
}

/**
 * Convert seconds to a beat index using a tempo map.
 *
 * @param {number} seconds - Time in seconds
 * @param {Array<{index: number, bpm: number, positionMs: number}>} tempoMap
 * @returns {number} Beat index (can be fractional)
 */
export function secondsToBeats(seconds, tempoMap) {
    if (!tempoMap || tempoMap.length === 0) return 0;

    const ms = seconds * 1000;

    // Find the surrounding tempo map entries
    let lower = tempoMap[0];

    for (let i = 0; i < tempoMap.length; i++) {
        if (tempoMap[i].positionMs <= ms) {
            lower = tempoMap[i];
        } else {
            break;
        }
    }

    const msPerBeat = 60000 / lower.bpm;
    const msOffset = ms - lower.positionMs;
    const beatOffset = msOffset / msPerBeat;

    return lower.index + beatOffset;
}

// ─── .rbep XML PARSER ──────────────────────────────────────────────────────────

/**
 * Parse a .rbep XML string into a runtime project object.
 * Converts beat-indexed sections to seconds using the embedded tempo map.
 *
 * @param {string} xmlString - Raw .rbep XML content
 * @returns {Object} Runtime project structure
 */
export function parseRbep(xmlString) {
    const parser = new DOMParser();
    const doc = parser.parseFromString(xmlString, 'application/xml');

    const parseError = doc.querySelector('parsererror');
    if (parseError) {
        throw new Error('Invalid .rbep XML: ' + parseError.textContent);
    }

    const project = {
        info: {
            app: doc.querySelector('info > app')?.textContent || 'rekordbox',
            version: doc.querySelector('info > version')?.textContent || '1',
        },
        tracks: [],
        mastergrid: null,
    };

    // Parse mastergrid
    const mastergridEl = doc.querySelector('mastergrid');
    if (mastergridEl) {
        project.mastergrid = {
            indexOffset: parseInt(mastergridEl.getAttribute('indexoffset') || '1'),
            beats: parseBeatData(mastergridEl.querySelector('data')),
        };
    }

    // Parse tracks
    const raw = rawPassthrough(xmlString);
    const trackEls = doc.querySelectorAll('tracks > track');
    for (const trackEl of trackEls) {
        const track = parseTrack(trackEl, project.mastergrid);
        track.preparedXml = raw.prepared[project.tracks.length] ?? null;
        project.tracks.push(track);
    }
    project.extraXml = raw.extra;

    return project;
}

/**
 * Raw text of what the DAW does not model, so re-saving an opened file keeps it: each
 * track's <prepared> block (Rekordbox's own hot cues, memory cues and censors) and the
 * project elements after the grids (<settings quantizebeat>, <palettes>).
 */
function rawPassthrough(xmlString) {
    const prepared = (xmlString.match(/<track\b[\s\S]*?<\/track>/g) || []).map(
        (chunk) =>
            chunk.match(/<prepared\b[^>]*\/>|<prepared\b[^>]*>[\s\S]*?<\/prepared>/)?.[0] ?? null
    );
    const gridsEnd = Math.max(
        xmlString.lastIndexOf('</mastergrid>'),
        xmlString.lastIndexOf('</tracks>')
    );
    const projectEnd = xmlString.lastIndexOf('</project>');
    let extra = null;
    if (gridsEnd >= 0 && projectEnd > gridsEnd) {
        const tail = xmlString.slice(xmlString.indexOf('>', gridsEnd) + 1, projectEnd);
        const lines = splitLines(tail).filter((l) => l.trim());
        extra = lines.length > 0 ? lines : null;
    }
    return { prepared, extra };
}

function splitLines(text) {
    return text.split(/\r\n|\r|\n/);
}

/**
 * Parse a single <track> element
 */
function parseTrack(trackEl, mastergrid) {
    const songEl = trackEl.querySelector('song');
    const editEl = trackEl.querySelector('edit');
    const songgridEl = trackEl.querySelector('songgrid');

    // Parse song metadata
    const song = {
        id: songEl?.getAttribute('id') || '',
        uuid: songEl?.getAttribute('uuid') || crypto.randomUUID(),
        title: songEl?.querySelector('title')?.textContent || 'Untitled',
        artist: songEl?.querySelector('artist')?.textContent || 'Unknown',
        album: songEl?.querySelector('album')?.textContent || '',
        filepath: songEl?.querySelector('filepath')?.textContent || '',
    };

    // Parse cue points & loops (POSITION_MARK nodes)
    const cuePoints = [];
    const positionMarks = songEl?.querySelectorAll('POSITION_MARK') || [];
    for (const pm of positionMarks) {
        cuePoints.push({
            name: pm.getAttribute('Name') || '',
            type: parseInt(pm.getAttribute('Type') || '0'), // 0=Cue, 4=Loop
            start: parseFloat(pm.getAttribute('Start') || '0'),
            end: pm.hasAttribute('End') ? parseFloat(pm.getAttribute('End')) : null,
            num: parseInt(pm.getAttribute('Num') || '-1'),
            red: parseInt(pm.getAttribute('Red') || '40'),
            green: parseInt(pm.getAttribute('Green') || '255'),
            blue: parseInt(pm.getAttribute('Blue') || '0'),
        });
    }

    // Parse songgrid (per-beat positions from original track)
    let songTempoMap = [];
    if (songgridEl) {
        const orgGridEl = songgridEl.querySelector('orggrid');
        const gridData = orgGridEl
            ? orgGridEl.querySelector('data')
            : songgridEl.querySelector('data');
        songTempoMap = parseBeatData(gridData);
    }

    // Use mastergrid as the timeline tempo map for beat→seconds conversion
    const timelineTempoMap = mastergrid?.beats || songTempoMap;

    // Parse edit sections (beat indices → seconds)
    let regions = [];
    if (editEl) {
        const positionData = editEl.querySelector('position > data');
        if (positionData) {
            const sections = positionData.querySelectorAll('section');
            let timelinePos = 0;

            for (const section of sections) {
                const startBeat = parseFloat(section.getAttribute('start') || '0');
                const endBeat = parseFloat(section.getAttribute('end') || '0');
                const songStartBeat = parseFloat(section.getAttribute('songstart') || '0');
                const songEndBeat = parseFloat(section.getAttribute('songend') || '0');

                // Convert to seconds
                const timelineStart = beatsToSeconds(startBeat, timelineTempoMap);
                const timelineEnd = beatsToSeconds(endBeat, timelineTempoMap);
                const sourceStart = beatsToSeconds(songStartBeat, songTempoMap);
                const sourceEnd = beatsToSeconds(songEndBeat, songTempoMap);

                regions.push({
                    id: crypto.randomUUID(),
                    sourceFile: song.filepath,
                    timelineStart,
                    timelineEnd,
                    duration: timelineEnd - timelineStart,
                    sourceStart,
                    sourceEnd,
                    sourceDuration: sourceEnd - sourceStart,
                    // Store original beat values for round-trip fidelity
                    _beatStart: startBeat,
                    _beatEnd: endBeat,
                    _songBeatStart: songStartBeat,
                    _songBeatEnd: songEndBeat,
                });

                timelinePos = timelineEnd;
            }
        }
    }

    // Parse volume
    let volume = [];
    const volumeData = editEl?.querySelector('volume > data');
    if (volumeData) {
        const sections = volumeData.querySelectorAll('section');
        for (const s of sections) {
            volume.push({
                startBeat: parseFloat(s.getAttribute('start') || '0'),
                endBeat: parseFloat(s.getAttribute('end') || '0'),
                vol: parseFloat(s.getAttribute('vol') || '1.0'),
            });
        }
    }

    // Parse BPM
    let bpm = 128;
    const bpmData = editEl?.querySelector('bpm > data');
    if (bpmData) {
        const bpmSection = bpmData.querySelector('section');
        if (bpmSection) {
            bpm = parseFloat(bpmSection.getAttribute('bpm') || '128');
        }
    }

    return {
        trackId: trackEl.getAttribute('trackid') || '1',
        song,
        cuePoints,
        regions,
        volume,
        bpm,
        songTempoMap,
        songGridInfo: songgridEl
            ? {
                  length: parseInt(songgridEl.getAttribute('length') || '0'),
                  bpm: parseFloat(songgridEl.getAttribute('bpm') || '0'),
                  indexOffset: parseInt(songgridEl.getAttribute('indexoffset') || '1'),
                  orgIndexOffset: parseInt(
                      songgridEl.querySelector('orggrid')?.getAttribute('indexoffset') || '0'
                  ),
              }
            : null,
    };
}

/**
 * Parse <data> element containing <beat> children into a tempo map array.
 */
function parseBeatData(dataEl) {
    if (!dataEl) return [];
    const beats = [];
    const beatEls = dataEl.querySelectorAll('beat');
    for (const b of beatEls) {
        beats.push({
            index: parseInt(b.getAttribute('index') || '0'),
            bpm: parseFloat(b.getAttribute('bpm') || '0'),
            positionMs: parseFloat(b.getAttribute('position') || '0'),
        });
    }
    return beats;
}

// ─── DAW STATE ↔ PROJECT ───────────────────────────────────────────────────────

/**
 * DAW timeline state for one parsed .rbep track: edit length, timeline grid, cues,
 * regions, volume. `rbepSource` keeps the file's grids and the blocks the DAW does not
 * edit for the next save.
 *
 * @param {Object} project - parseRbep() result
 * @param {Object} trackData - one entry of project.tracks
 * @param {number} audioDurationSec - decoded source length (used when there are no regions)
 * @returns {Object} partial DAW state
 */
export function stateFromRbepTrack(project, trackData, audioDurationSec) {
    const regions = trackData.regions || [];
    // The edit can be longer or shorter than the source audio (sections repeat or drop).
    const totalDuration =
        regions.length > 0
            ? regions.reduce((max, r) => Math.max(max, r.timelineEnd || 0), 0)
            : audioDurationSec;
    const bpm = parseFloat(trackData.bpm || 128);
    const masterBeats = project.mastergrid?.beats || [];
    const songTempoMap = trackData.songTempoMap || [];
    // The mastergrid is the edited timeline's grid; the song grid only maps source beats.
    const tempoMap =
        masterBeats.length > 0
            ? masterBeats
            : songTempoMap.length > 0
              ? songTempoMap
              : buildTempoMap(bpm, 0, totalDuration * 1000);
    const { hotCues, memoryCues, loops } = cuePointsToState(trackData.cuePoints || []);
    const volumeData = (trackData.volume || []).map((v) => ({
        startSec: beatsToSeconds(v.startBeat, tempoMap),
        endSec: beatsToSeconds(v.endBeat, tempoMap),
        vol: v.vol,
        startBeat: v.startBeat,
        endBeat: v.endBeat,
    }));
    return {
        bpm,
        totalDuration,
        tempoMap,
        hotCues,
        memoryCues,
        loops,
        regions,
        volumeData,
        rbepSource: {
            songTempoMap,
            songGridInfo: trackData.songGridInfo,
            masterTempoMap: masterBeats,
            masterIndexOffset: project.mastergrid?.indexOffset,
            timelineMap: tempoMap,
            preparedXml: trackData.preparedXml ?? null,
            extraXml: project.extraXml ?? null,
        },
    };
}

/**
 * Serialisable project from DAW state. An opened .rbep's own grids (song grid, mastergrid)
 * and untouched blocks are written back while the DAW still shows that project's timeline
 * grid (`rbepSource` from stateFromRbepTrack); loading another track replaces `tempoMap`
 * and drops them. A manual grid shift moves the grid that defines the timeline.
 *
 * @param {Object} state - DAW state
 * @returns {Object} runtime project for serializeRbep()
 */
export function projectFromDawState(state) {
    const opened =
        state.rbepSource && state.rbepSource.timelineMap === state.tempoMap
            ? state.rbepSource
            : null;
    let songTempoMap = opened?.songTempoMap?.length ? opened.songTempoMap : state.tempoMap || [];
    let masterBeats = opened ? opened.masterTempoMap : state.masterTempoMap || [];
    const offsetMs = (state.gridOffsetSec || 0) * 1000;
    if (offsetMs) {
        const shift = (map) => map.map((b) => ({ ...b, positionMs: b.positionMs + offsetMs }));
        if (masterBeats.length > 0) masterBeats = shift(masterBeats);
        else songTempoMap = shift(songTempoMap);
    }

    // Rekordbox writes the song length in whole seconds as milliseconds ("159000").
    const sourceSec = state.sourceBuffer?.duration ?? state.trackMeta?.duration ?? 0;

    return {
        info: { app: 'rekordbox', version: '1' },
        tracks: [
            {
                trackId: '1',
                song: {
                    id: state.trackMeta.id || crypto.randomUUID(),
                    uuid: state.trackMeta.uuid || crypto.randomUUID(),
                    title: state.trackMeta.title,
                    artist: state.trackMeta.artist,
                    album: state.trackMeta.album,
                    filepath: state.trackMeta.filepath,
                },
                cuePoints: stateToCuePoints(state.hotCues, state.memoryCues, state.loops),
                regions: state.regions,
                volume: state.volumeData,
                bpm: state.bpm,
                songTempoMap,
                songGridInfo:
                    opened?.songGridInfo ||
                    (songTempoMap.length > 0
                        ? { length: Math.round(sourceSec) * 1000, bpm: state.bpm, indexOffset: 1 }
                        : null),
                preparedXml: opened?.preparedXml ?? null,
            },
        ],
        mastergrid:
            masterBeats.length > 0
                ? { indexOffset: opened?.masterIndexOffset || 1, beats: masterBeats }
                : null,
        extraXml: opened?.extraXml ?? null,
    };
}

// ─── .rbep XML SERIALIZER ──────────────────────────────────────────────────────

/**
 * Serialize a runtime project object to .rbep XML string.
 * Converts seconds back to beat indices using the tempo map.
 *
 * @param {Object} project - Runtime project
 * @returns {string} .rbep XML string
 */
export function serializeRbep(project) {
    const lines = [];
    lines.push('<?xml version="1.0" encoding="UTF-8"?>');
    lines.push('');
    lines.push('<project>');

    // Info
    lines.push('  <info>');
    lines.push(`    <app>${escXml(project.info?.app || 'rekordbox')}</app>`);
    lines.push(`    <version>${escXml(project.info?.version || '1')}</version>`);
    lines.push('  </info>');

    // Tracks
    lines.push('  <tracks>');
    for (const track of project.tracks || []) {
        serializeTrack(lines, track, project.mastergrid);
    }
    lines.push('  </tracks>');

    // Mastergrid
    if (project.mastergrid) {
        lines.push(`  <mastergrid indexoffset="${project.mastergrid.indexOffset || 1}">`);
        lines.push('    <data>');
        for (const b of project.mastergrid.beats || []) {
            lines.push(`      ${beatXml(b)}`);
        }
        lines.push('    </data>');
        lines.push('  </mastergrid>');
    }

    // <settings>, <palettes> of an opened file, verbatim
    lines.push(...(project.extraXml || []));

    lines.push('</project>');

    return lines.join('\r\n') + '\r\n';
}

function serializeTrack(lines, track, mastergrid) {
    const timelineTempoMap = mastergrid?.beats || track.songTempoMap || [];
    const songTempoMap = track.songTempoMap || [];

    lines.push(`    <track trackid="${track.trackId || '1'}">`);

    // Song metadata + POSITION_MARK cues
    lines.push(`      <song id="${escXml(track.song.id)}" uuid="${escXml(track.song.uuid)}">`);
    lines.push(`        <title>${escXml(track.song.title)}</title>`);
    lines.push(`        <artist>${escXml(track.song.artist)}</artist>`);
    lines.push(`        <album>${escXml(track.song.album)}</album>`);
    lines.push(`        <filepath>${escXml(track.song.filepath)}</filepath>`);

    // Cue points (POSITION_MARK)
    for (const cue of track.cuePoints || []) {
        let attrs = `Name="${escXml(cue.name)}" Type="${cue.type}" Start="${cue.start.toFixed(3)}"`;
        if (cue.end !== null && cue.end !== undefined) {
            attrs += ` End="${cue.end.toFixed(3)}"`;
        }
        attrs += ` Num="${cue.num}" Red="${cue.red}" Green="${cue.green}" Blue="${cue.blue}"`;
        lines.push(`        <POSITION_MARK ${attrs}/>`);
    }

    lines.push('      </song>');

    // Edit section
    lines.push('      <edit>');

    // Position sections (seconds → beats)
    const regions = track.regions || [];
    const sections = regions.map((region) => ({
        start: regionBeat(region._beatStart, region.timelineStart, timelineTempoMap),
        end: regionBeat(region._beatEnd, region.timelineEnd, timelineTempoMap),
        songStart: regionBeat(region._songBeatStart, region.sourceStart, songTempoMap),
        songEnd: regionBeat(region._songBeatEnd, region.sourceEnd, songTempoMap),
    }));
    lines.push('        <position>');
    lines.push('          <data>');
    for (const s of sections) {
        lines.push(
            `            <section start="${fmtNum(s.start)}" end="${fmtNum(s.end)}" songstart="${fmtNum(s.songStart)}" songend="${fmtNum(s.songEnd)}"/>`
        );
    }
    lines.push('          </data>');
    lines.push('        </position>');

    const totalBeats = sections.reduce((max, s) => Math.max(max, s.end), 0);

    // Volume
    lines.push('        <volume>');
    lines.push('          <data>');
    if (track.volume && track.volume.length > 0) {
        // Opened projects carry the file's beats; sections built in the DAW only seconds.
        for (const v of track.volume) {
            const startBeat = v.startBeat ?? secondsToBeats(v.startSec ?? 0, timelineTempoMap);
            const endBeat = v.endBeat ?? secondsToBeats(v.endSec ?? 0, timelineTempoMap);
            lines.push(
                `            <section start="${fmtNum(startBeat)}" end="${fmtNum(endBeat)}" vol="${fmtNum(v.vol ?? 1)}"/>`
            );
        }
    } else {
        // Default: full volume for entire duration
        lines.push(`            <section start="0.0" end="${fmtNum(totalBeats)}" vol="1.0"/>`);
    }
    lines.push('          </data>');
    lines.push('        </volume>');

    // BPM
    lines.push('        <bpm>');
    lines.push('          <data>');
    lines.push(
        `            <section start="0.0" end="${fmtNum(totalBeats)}" bpm="${fmtNum(track.bpm || 128)}"/>`
    );
    lines.push('          </data>');
    lines.push('        </bpm>');

    if (track.preparedXml) {
        // Rekordbox's own hot cues / memory cues / censors of an opened file, verbatim
        const [first, ...rest] = splitLines(track.preparedXml);
        lines.push(`        ${first}`, ...rest);
    } else {
        lines.push('        <prepared>');
        lines.push('          <hotcue>');
        lines.push('            <data/>');
        lines.push('          </hotcue>');
        lines.push('          <memorycue>');
        lines.push('            <data/>');
        lines.push('          </memorycue>');
        lines.push('          <activecensor>');
        lines.push('            <data/>');
        lines.push('          </activecensor>');
        lines.push('        </prepared>');
    }

    lines.push('      </edit>');

    // Song grid
    if (track.songGridInfo && songTempoMap.length > 0) {
        lines.push(
            `      <songgrid length="${track.songGridInfo.length}" bpm="${fmtAttr(track.songGridInfo.bpm)}" indexoffset="${track.songGridInfo.indexOffset}">`
        );
        lines.push(`        <orggrid indexoffset="${track.songGridInfo.orgIndexOffset || 0}">`);
        lines.push('          <data>');
        for (const b of songTempoMap) {
            lines.push(`            ${beatXml(b)}`);
        }
        lines.push('          </data>');
        lines.push('        </orggrid>');
        lines.push('      </songgrid>');
    }

    lines.push('    </track>');
}

/**
 * A region's beat value cached from the file it came from, while it still converts to the
 * region's current position — split, paste, duplicate and moves leave stale caches behind.
 */
function regionBeat(cached, seconds, tempoMap) {
    const isWithin = (toleranceSec, beat) =>
        Math.abs(beatsToSeconds(beat, tempoMap) - seconds) < toleranceSec;
    if (Number.isFinite(cached) && isWithin(0.0005, cached)) return cached;

    // Rekordbox rounds a song grid to whole ms but not the edit grid: a cut on a beat of the
    // edit lies up to 1 ms beside that beat of the song ("10.0007"): 0.5 ms from the beat, 0.5
    // from the region's start. 1/8 beat is the finest step the DAW snaps to.
    const beat = secondsToBeats(seconds, tempoMap);
    const gridBeat = Math.round(beat * 8) / 8;
    return isWithin(0.00101, gridBeat) ? gridBeat : beat;
}

/**
 * Rekordbox writes one decimal ("6.0"). Whole and one-decimal values keep that form; finer
 * values keep 4 decimals, so a 1/16 split (x.25) does not move by rounding to x.3.
 */
function fmtNum(value) {
    return fmtAttr(Math.round(value * 10000) / 10000);
}

/**
 * A grid value as Rekordbox writes it: whole numbers as "27.0", others with 16 significant
 * digits ("800.0533368891259", where String() would give "800.053336889126").
 */
function fmtAttr(value) {
    if (Number.isInteger(value)) return value.toFixed(1);
    const text = value.toPrecision(16);
    return text.includes('e') ? String(value) : text.replace(/\.?0+$/, '');
}

function beatXml(b) {
    return `<beat index="${b.index}" bpm="${fmtAttr(b.bpm)}" position="${fmtAttr(b.positionMs)}"/>`;
}

function escXml(str) {
    if (str == null) return '';
    return (
        String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&apos;')
            // Rekordbox writes non-ASCII as character references ("Wavegro&#223;")
            .replace(/[\u0080-\u{10FFFF}]/gu, (c) => `&#${c.codePointAt(0)};`)
    );
}

// ─── PROJECT FILE I/O ──────────────────────────────────────────────────────────

/**
 * Load a .rbep file from disk via fetch (Tauri asset protocol or local file).
 *
 * @param {string} filepath - Path to .rbep file
 * @returns {Promise<Object>} Parsed project
 */
export async function loadRbepFile(filepath) {
    // In Tauri, use convertFileSrc or invoke to read file
    // Fallback: fetch from backend
    try {
        const { invoke } = await import('@tauri-apps/api/core');
        const xmlString = await invoke('plugin:fs|read_text_file', { path: filepath });
        return parseRbep(xmlString);
    } catch {
        // Fallback: read the .rbep via the backend file proxy. Goes through the
        // shared axios instance so session-token + 401-refresh + 429-backoff all
        // apply just like every other API call.
        const { default: api } = await import('../api/api');
        const res = await api.get('/api/file/read', {
            params: { path: filepath },
            responseType: 'text',
            transformResponse: [(d) => d], // keep the raw XML string
        });
        return parseRbep(res.data);
    }
}

/**
 * The .rbep text of a project in the DAW's project folder (the list the DAW browser shows).
 *
 * @param {string} name - Project name as /api/projects/rbep/list reports it (the file stem)
 * @returns {Promise<string>} The file as written
 */
export async function fetchProjectXml(name) {
    const { default: api } = await import('../api/api.js');
    const res = await api.get(`/api/projects/rbep/${encodeURIComponent(name)}/raw`, {
        responseType: 'text',
        transformResponse: [(d) => d], // keep the raw XML string
    });
    return res.data;
}

/**
 * Names of the projects in the project folder (what the DAW browser lists).
 *
 * @returns {Promise<string[]>}
 */
export async function fetchProjectNames() {
    const { default: api } = await import('../api/api.js');
    const res = await api.get('/api/projects/rbep/list');
    return (Array.isArray(res.data) ? res.data : []).map((p) => p.name);
}

/**
 * Save a project into the project folder as `<name>.rbep`. The backend owns the folder
 * (it must outlive the desktop sidecar's temp code dir), so only the name is sent.
 *
 * @param {Object} project - Runtime project object
 * @param {string} name - File name without `.rbep`
 * @param {{ overwrite?: boolean }} [opts] - Without overwrite the backend answers 409 when
 *   a project has that name: a first save never replaces another project
 * @returns {Promise<string>} Where the backend saved the file
 */
export async function saveRbepProject(project, name, { overwrite = false } = {}) {
    const xmlString = serializeRbep(project);
    const { default: api } = await import('../api/api.js');
    const res = await api.post(`/api/projects/rbep/${encodeURIComponent(name)}`, {
        content: xmlString,
        overwrite,
    });
    if (res.data?.status !== 'success') {
        throw new Error(res.data?.detail || 'Backend project save returned no success status');
    }
    return res.data.path;
}

export default {
    buildTempoMap,
    beatsToSeconds,
    secondsToBeats,
    parseRbep,
    serializeRbep,
    stateFromRbepTrack,
    projectFromDawState,
    loadRbepFile,
    fetchProjectXml,
    fetchProjectNames,
    saveRbepProject,
};
