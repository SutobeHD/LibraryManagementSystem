// SoundCloud download format (setting `sc_download_format`, Settings > Export).
// Backend twin: app/soundcloud_downloader.py (DOWNLOAD_FORMATS, _download_target).

export const DOWNLOAD_FORMAT_DEFAULT = 'aiff';

export const DOWNLOAD_FORMATS = [
    {
        value: 'aiff',
        label: 'AIFF — uncompressed, best tag support in Rekordbox / on CDJs (default)',
        lossy: false,
    },
    {
        value: 'alac',
        label: 'ALAC — Apple Lossless (.m4a), smaller than AIFF, less tested in DJ software',
        lossy: false,
    },
    {
        value: 'flac',
        label: 'FLAC — smallest lossless, plays natively on the CDJ-3000',
        lossy: false,
    },
    { value: 'wav', label: 'WAV — uncompressed like AIFF, weaker tag support', lossy: false },
    {
        value: 'mp3',
        label: 'MP3 — CBR up to 320 kbps (lossy, a lossy stream keeps its bitrate)',
        lossy: true,
    },
    {
        value: 'original',
        label: 'Original — the codec SoundCloud serves, no re-encode',
        lossy: false,
    },
];

const VALUES = new Set(DOWNLOAD_FORMATS.map((f) => f.value));

/** Stored value -> dropdown value. "auto" (the old name) and null mean original, as in the backend. */
export const normalizeDownloadFormat = (value) => (VALUES.has(value) ? value : 'original');

export const isLossyDownloadFormat = (value) =>
    DOWNLOAD_FORMATS.some((f) => f.value === value && f.lossy);

/**
 * Format badge for a download task card, or null before the file exists.
 * `failed`: a conversion was asked for and the served format was kept.
 */
export const formatBadge = (task) => {
    const result = task?.format_result;
    if (!result) return null;
    const source = task.format_source || result;
    const target = task.format_target || 'original';
    const wanted = target.toUpperCase();
    const failed = target !== 'original' && result !== wanted;
    let title;
    // An import retry: the file is known, what SoundCloud served is not.
    if (!task.format_target) title = `Dateiformat: ${result}`;
    else if (failed) title = `Konvertierung nach ${wanted} fehlgeschlagen – ${source} behalten`;
    else if (target === 'original') title = 'Download-Format: Original (wie von SoundCloud)';
    else title = `Download-Format: ${wanted}`;
    return { text: source === result ? result : `${source} → ${result}`, title, failed };
};
