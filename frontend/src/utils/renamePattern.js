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

/** File stem for `track` under `pattern`; '' when nothing usable is left. */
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
