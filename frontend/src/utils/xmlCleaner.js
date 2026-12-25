/** Texts and picks of the XML Cleaner (backend: app/xml_cleaner). */

/** Per kind of finding: short name + what the clean copy gets. */
export const KIND_TEXT = {
    illegal_char: {
        label: 'Broken characters',
        fix: 'Characters XML does not allow are removed or repaired. Always done: no program can read the file otherwise.',
    },
    duplicate_id: {
        label: 'Duplicate TrackIDs',
        fix: 'Two tracks share one ID, so one of them disappears on import. The first keeps it and its playlist entries, the others get a free ID.',
    },
    bad_id: {
        label: 'Unusable TrackIDs',
        fix: 'An ID that is missing or no number becomes a free one. Playlist entries follow.',
    },
    twin_file: {
        label: 'Same file twice',
        fix: 'Merged into the entry you keep. It takes over playlist entries, cue points and fields only the others have.',
    },
    twin_audio: {
        label: 'Same audio, other file',
        fix: 'Only the entry you keep is in the copy, playlists point to it. No audio file is deleted. Cue points do not move: another encode starts at another offset.',
    },
    missing_file: {
        label: 'Missing files',
        fix: 'Tracks whose file is gone are left out, also in playlists.',
    },
    bad_path: {
        label: 'Unreadable paths',
        fix: 'Spaces and umlauts in the file path are written the way Rekordbox reads them.',
    },
    bad_number: {
        label: 'Broken numbers',
        fix: 'Year, bitrate, length, rating and the like become plain numbers; a value that can mean two things stays. Cue points and grid markers without a position are removed.',
    },
    blank_title: {
        label: 'Blank titles',
        fix: 'The title comes from the file name. Streaming tracks have none and stay blank.',
    },
    padded_text: {
        label: 'Stray blanks',
        fix: 'Blanks around a text and double blanks are removed. Comments stay as they are.',
    },
    dead_entry: {
        label: 'Dead playlist entries',
        fix: 'Entries that point to no track in the file are removed.',
    },
    repeated_entry: {
        label: 'Repeated playlist entries',
        fix: 'A track that is in a playlist more than once stays at its first position only.',
    },
    empty_playlist: {
        label: 'Empty playlists',
        fix: 'Removed, also the ones the other fixes have emptied.',
    },
    wrong_count: {
        label: 'Wrong counts',
        fix: 'The number of tracks or entries written in the file becomes the real one.',
    },
    no_artist: {
        label: 'No artist',
        fix: 'Only listed. The file does not say who it is by; the Name Fixer looks it up.',
    },
    offline_file: {
        label: 'Not checked',
        fix: 'Only listed. The drive is not connected, or the file is on another computer or a network share. These tracks stay.',
    },
};

/** Kinds whose rows are groups with one entry to keep. */
export const TWIN_KINDS = new Set(['twin_file', 'twin_audio']);

const STAGE_TEXT = {
    read: 'Reading the file',
    files: 'Looking for the audio files',
    audio: 'Comparing audio',
    write: 'Writing the clean copy',
    check: 'Reading the copy back',
};

export const stageText = (stage) => STAGE_TEXT[stage] || 'Starting';

/** Start selection: every kind with something to fix, ticked as the backend suggests. */
export function initialPicks(kinds) {
    const picks = {};
    for (const k of kinds) {
        if (k.selectable && k.fixable > 0) {
            picks[k.kind] = { on: k.preselected, exclude: new Set(), keep: {} };
        }
    }
    return picks;
}

export function toggleKind(picks, kind) {
    const pick = picks[kind];
    return pick ? { ...picks, [kind]: { ...pick, on: !pick.on } } : picks;
}

/** Leave one row out, or take it back in. */
export function toggleRow(picks, kind, index) {
    const pick = picks[kind];
    if (!pick?.on) return picks;
    const exclude = new Set(pick.exclude);
    if (!exclude.delete(index)) exclude.add(index);
    return { ...picks, [kind]: { ...pick, exclude } };
}

/** The twin `track` stays in group `index`. */
export function keepTwin(picks, kind, index, track) {
    const pick = picks[kind];
    if (!pick) return picks;
    return { ...picks, [kind]: { ...pick, keep: { ...pick.keep, [index]: track } } };
}

export const isPicked = (picks, kind, index) =>
    !!picks[kind]?.on && !picks[kind].exclude.has(index);

/** Request body `fixes` of preview and write. */
export function toFixes(picks) {
    const fixes = {};
    for (const [kind, pick] of Object.entries(picks)) {
        if (pick.on) {
            fixes[kind] = { exclude: [...pick.exclude].sort((a, b) => a - b), keep: pick.keep };
        }
    }
    return fixes;
}

/** Blanks a browser would hide: around the text and in runs of two or more. */
export const showBlanks = (text) =>
    String(text ?? '').replace(/^\s+|\s+$|\s{2,}/g, (m) => '\u00b7'.repeat(m.length));

const number = (n) => Number(n || 0).toLocaleString('en-US');

/** "1 track", "2 tracks", "1,234 tracks". */
export const amount = (n, one, many = `${one}s`) => `${number(n)} ${Number(n) === 1 ? one : many}`;

/** One line: what the copy will hold. */
export function copyLine(n) {
    if (!n) return '';
    const change = (before, after, ...what) =>
        (before === after ? '' : `${number(before)} → `) + amount(after, ...what);
    const parts = [
        change(n.tracks_before, n.tracks_after, 'track'),
        change(n.playlists_before, n.playlists_after, 'playlist'),
        change(n.entries_before, n.entries_after, 'playlist entry', 'playlist entries'),
    ];
    if (n.tracks_changed) parts.push(`${amount(n.tracks_changed, 'track')} changed`);
    return parts.join(' · ');
}

/** Why a finding is still in the copy. */
function whyLeft(kind, { after, after_fixable: fixable, left_out: leftOut }) {
    if (!after) return '';
    const chosen = leftOut > 0 && fixable > 0;
    if (kind !== 'bad_number') return chosen ? 'left as you chose' : 'nothing to take a value from';
    const reasons = [
        after > fixable && 'value not clear, left as it is',
        chosen && 'left as you chose',
    ].filter(Boolean);
    return [...reasons, 'while it is there, the file may not load as a library'].join('; ');
}

/**
 * Rows of the final table: what was found, what the copy still has and why. A broken number is
 * never "clean": XML Import refuses the whole file because of one.
 */
export function checkRows(check) {
    return Object.entries(check)
        .filter(([, v]) => v.before > 0 || v.after > 0)
        .map(([kind, v]) => ({
            kind,
            label: KIND_TEXT[kind]?.label || kind,
            before: v.before,
            after: v.after,
            clean: kind === 'bad_number' ? v.after === 0 : v.after_fixable <= v.left_out,
            why: whyLeft(kind, v),
        }));
}

export const formatSize = (bytes) =>
    bytes >= 1024 * 1024
        ? `${(bytes / 1024 / 1024).toFixed(1)} MB`
        : `${Math.max(1, Math.round(bytes / 1024))} KB`;
