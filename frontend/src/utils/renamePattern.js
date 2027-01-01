/**
 * Smart-rename preview: mirror of `app/smart_rename.py:build_name`. The backend stays
 * the source of truth; keep both in step (renamePattern.test.js and
 * tests/test_smart_rename.py carry the same cases). A name another file already has
 * gets `_1`, `_2`... on the backend; the result lists the final names.
 */

export const RENAME_TOKENS = ['%Artist%', '%Title%', '%BPM%', '%Key%'];

// Characters Windows refuses in a file name, plus control characters.
// eslint-disable-next-line no-control-regex
const ILLEGAL = /[<>:"/\\|?*\x00-\x1f]/g;
const RESERVED = /^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$/i;

const bpmText = (value) => {
    const bpm = Number(value) || 0;
    return String(Number.isFinite(bpm) ? Math.floor(bpm + 0.5) : 0);
};

/** The pattern asks for an artist or title the track does not have. */
const lacksTag = (track, pattern) =>
    ['Artist', 'Title'].some(
        (field) =>
            pattern.includes(`%${field}%`) &&
            !String(track[field] || '')
                .replace(ILLEGAL, '')
                .trim()
    );

/**
 * File stem for `track` under `pattern`; '' when nothing usable is left. A slash in the
 * artist joins two names, so it becomes a hyphen; at the start or end of the artist it
 * joins nothing and goes, with the spaces around it; anywhere else it is dropped. Also ''
 * when the pattern asks for an artist or title the track does not have: the old file name
 * may be the only place that holds it.
 */
export const buildRenameName = (track, pattern) => {
    if (lacksTag(track, pattern)) return '';
    const artist = String(track.Artist || '')
        .replace(/^ *\/[ /]*| *\/[ /]*$/g, '')
        .replaceAll('/', '-');
    // Functions as replacement: in a replacement text `$$` and `$&` have a meaning.
    let name = pattern
        .replaceAll('%Artist%', () => artist)
        .replaceAll('%Title%', () => String(track.Title || ''))
        .replaceAll('%BPM%', () => bpmText(track.BPM))
        .replaceAll('%Key%', () => String(track.Key || ''));
    // Windows drops trailing dots and spaces from a name on its own.
    name = name
        .replace(ILLEGAL, '')
        .trim()
        .replace(/[. ]+$/, '');
    if (RESERVED.test(name)) name = `_${name}`;
    return name;
};

// Streaming rows (`soundcloud:tracks:1`, ...) have no file on disk to rename.
const STREAMING = /^(soundcloud|spotify|tidal|beatport):/i;

// The backend's MAX_NAME_CHARS / MAX_PATH_CHARS: it refuses a longer new name or path.
const MAX_NAME_CHARS = 255;
const MAX_PATH_CHARS = 259;

// Python's len() counts code points; String.length counts UTF-16 units.
const charCount = (text) => [...text].length;

// Python's Path.suffix: from the last dot, not for a leading or a trailing dot.
const suffixOf = (name) => {
    const dot = name.lastIndexOf('.');
    return dot > 0 && dot < name.length - 1 ? name.slice(dot) : '';
};

/**
 * Preview row for `track` under `pattern`. `status`: `rename` (the file becomes `to`),
 * `keep` (already named so), `no_tag` (no artist or title for the pattern), `empty` (no
 * name left), `too_long` (the backend refuses the new name or path as too long) or
 * `stream` (streaming row or no path: no file to rename). Only `rename` rows go to the backend: it skips unchanged
 * names and answers the others with errors. The browser cannot see whether a file
 * still exists, so a row whose file is missing counts as `rename` and comes back as
 * "file not found"; a collision suffix (`_1`) is not counted in the length either.
 */
export const renamePreviewRow = (track, pattern) => {
    const id = String(track.id ?? track.ID ?? '');
    const path = String(track.path || track.FolderPath || '');
    const from = path.split(/[\\/]/).pop() || `(track ${id})`;
    if (!path || STREAMING.test(path)) return { id, from, to: '', status: 'stream' };
    if (lacksTag(track, pattern)) return { id, from, to: '', status: 'no_tag' };
    const stem = buildRenameName(track, pattern);
    if (!stem) return { id, from, to: '', status: 'empty' };
    const to = `${stem}${suffixOf(from)}`;
    if (to === from) return { id, from, to, status: 'keep' };
    const pathChars = charCount(path) - charCount(from) + charCount(to);
    const tooLong = charCount(to) > MAX_NAME_CHARS || pathChars > MAX_PATH_CHARS;
    return { id, from, to, status: tooLong ? 'too_long' : 'rename' };
};
