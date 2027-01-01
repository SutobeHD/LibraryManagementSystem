// What the export dialog sends to POST /api/audio/render, and the name it saves under.

/**
 * Regions as `cuts` with their place on the timeline, read the way
 * `DawEngine.renderTimeline` reads them, so MP3/FLAC match the WAV export.
 */
export const timelineCuts = (regions) =>
    (regions || []).flatMap((r) => {
        const duration = r.duration || (r.timelineEnd || 0) - r.timelineStart;
        const sourceDuration = r.sourceDuration || (r.sourceEnd || 0) - (r.sourceStart || 0);
        if (!(duration > 0) || !(sourceDuration > 0)) return []; // renderTimeline skips these too
        const start = Math.max(0, r.sourceStart || 0);
        return [
            {
                start,
                end: start + sourceDuration,
                timeline_start: Math.max(0, r.timelineStart || 0),
                duration,
                gain: r.gain ?? 1.0,
            },
        ];
    });

/** `.rbep` volume sections as steps, clamped like in `renderTimeline`. */
export const volumeSteps = (volumeData) =>
    (Array.isArray(volumeData) ? volumeData : [])
        .map((v) => ({
            start_sec: Math.max(0, v.startSec || 0),
            vol: Math.max(0, Math.min(2, v.vol ?? 1.0)),
        }))
        .filter((s) => Number.isFinite(s.start_sec) && Number.isFinite(s.vol));

/** "Edit.wav", 2 -> "Edit (2).wav" */
export const numberedName = (name, n) => {
    const dot = name.lastIndexOf('.');
    return dot > 0 ? `${name.slice(0, dot)} (${n})${name.slice(dot)}` : `${name} (${n})`;
};

// The rest of the message is in the language of the system. 17 = EEXIST,
// 80 / 183 = ERROR_FILE_EXISTS / ERROR_ALREADY_EXISTS on Windows.
const ALREADY_EXISTS = /\(os error (17|80|183)\)/;

/**
 * Saves under `firstName`, or the next free "name (2)" of `baseName`; returns the name used.
 * `create(name)` must fail with the system's "file exists" error instead of replacing a file.
 */
export const saveUnderFreeName = async (create, baseName, firstName = baseName) => {
    let name = firstName;
    for (let n = 2; ; n++) {
        try {
            await create(name);
            return name;
        } catch (err) {
            if (!ALREADY_EXISTS.test(err?.message || String(err))) throw err;
            name = numberedName(baseName, n);
        }
    }
};
