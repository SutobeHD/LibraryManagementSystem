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

/**
 * File stem for `track` under `pattern`; '' when nothing usable is left.
 */
export const buildRenameName = (track, pattern) => {
    let name = pattern
        .replaceAll('%Artist%', String(track.Artist || ''))
        .replaceAll('%Title%', String(track.Title || ''))
        .replaceAll('%BPM%', bpmText(track.BPM))
        .replaceAll('%Key%', String(track.Key || ''));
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

// Python's Path.suffix: from the last dot, not for a leading or a trailing dot.
const suffixOf = (name) => {
    const dot = name.lastIndexOf('.');
    return dot > 0 && dot < name.length - 1 ? name.slice(dot) : '';
};

/**
 * Preview row for `track` under `pattern`. `status`: `rename` (the file becomes `to`),
 * `keep` (already named so), `empty` (the pattern leaves no name) or `stream` (no
 * local file). Only `rename` rows go to the backend: it skips unchanged names and
 * answers empty names and missing files with errors.
 */
export const renamePreviewRow = (track, pattern) => {
    const id = String(track.id ?? track.ID ?? '');
    const path = String(track.path || track.FolderPath || '');
    const from = path.split(/[\\/]/).pop() || `(track ${id})`;
    if (!path || STREAMING.test(path)) return { id, from, to: '', status: 'stream' };
    const stem = buildRenameName(track, pattern);
    if (!stem) return { id, from, to: '', status: 'empty' };
    const to = `${stem}${suffixOf(from)}`;
    return { id, from, to, status: to === from ? 'keep' : 'rename' };
};
