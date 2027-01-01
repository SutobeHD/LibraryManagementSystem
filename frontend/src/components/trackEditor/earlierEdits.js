import { takeOverCues } from './cueModel.js';
import { earlierEdit } from './editorModel.js';

// Cue edits of an earlier library entry: after a new import the same file has a new id, and
// its edits stay with the old one. Once per track and app start the user is asked whether
// the new entry shall get them, and once more when a take-over was undone or discarded. Pure: dialog, backend and toasts are handed in.

const NONE = new Map();
const cues = (n) => (n === 1 ? '1 cue' : `${n} cues`);

/**
 * `fetchCues(contentId)` answers `{ items }`, `confirm` works like confirmModal, `inTurn`
 * comes from createTurns, `tell` has `info(text)` and `error(text, err)`.
 */
export function createEarlierEdits({ fetchCues, confirm, inTurn, tell }) {
    const asked = new Set();
    // Library -> Map of old content id to the tracks that took its cues; every Map is final.
    const taken = new Map();
    const listeners = new Set();

    /**
     * `read()` is the page as it is now: `{ library, trackId, path, durationS, rows, free,
     * change }`. `free`: the track can be edited and has no edits; `change` is the one of
     * useCueEditing.
     */
    async function offer(read) {
        const { library, trackId, path, rows, free } = read();
        const row = free ? earlierEdit(rows, path) : null;
        const key = `${library}|${trackId}`;
        if (!row || asked.has(key)) return;
        asked.add(key);
        const here = () => {
            const now = read();
            return now.free && now.library === library && now.trackId === trackId ? now : null;
        };

        const answer = await inTurn(() =>
            // Another track, or edited, while another dialog was open.
            here()
                ? confirm({
                      title: 'Cues from an earlier library entry',
                      message:
                          'This track has cue edits from an earlier library entry. Take them over?\n' +
                          'They replace the cues shown now; Undo brings those back.',
                      confirmLabel: 'Take over',
                      cancelLabel: 'Not now',
                      // It opens by itself: a Space for play/pause must not take them over.
                      defaultButton: 'cancel',
                  })
                : null
        );
        if (answer === null) asked.delete(key);
        if (!answer) return;

        let stored;
        try {
            stored = await fetchCues(row.content_id);
        } catch (err) {
            // Asked again when the track is opened again.
            asked.delete(key);
            tell.error('The earlier cue edits could not be read', err);
            return;
        }
        const now = here();
        if (!now) {
            asked.delete(key);
            return;
        }
        let result = null;
        let changed = false;
        const done = now.change((list) => {
            result = takeOverCues(stored?.items, list, now.durationS);
            changed = result.items !== list;
            return result;
        });
        if (!done) return;
        if (!changed) {
            tell.info(
                result.taken
                    ? 'The earlier cues are the ones this track has already'
                    : result.left
                      ? 'None of the earlier cues fits this track'
                      : 'The earlier edit had no cues, and this track has none either'
            );
            return;
        }
        // Not `free` while it has the cues; after Undo or Discard it is asked again.
        asked.delete(key);
        const old = String(row.content_id);
        const known = taken.get(library) || NONE;
        taken.set(library, new Map(known).set(old, [...(known.get(old) || []), trackId]));
        listeners.forEach((fn) => fn());
        if (!result.taken) {
            tell.info('The earlier edit had no cues: all cues removed');
            return;
        }
        tell.info(
            result.left
                ? `${cues(result.taken)} taken over, ${result.left} left out: they do not fit this track`
                : `${cues(result.taken)} taken over`
        );
    }

    return {
        offer,
        /** Old content id -> tracks that took its cues, the same Map until one is added. */
        taken: (library) => taken.get(library) || NONE,
        subscribe(fn) {
            listeners.add(fn);
            return () => listeners.delete(fn);
        },
    };
}
