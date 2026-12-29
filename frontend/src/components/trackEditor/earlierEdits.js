import { takeOverCues } from './cueModel.js';
import { earlierEdit } from './editorModel.js';

// Cue edits of an earlier library entry: after a new import the same file has a new id, and
// its edits stay with the old one. Once per track and app start the user is asked whether
// the new entry shall get them. Pure: dialog, backend and toasts are handed in.

const NONE = new Set();
const cues = (n) => (n === 1 ? '1 cue' : `${n} cues`);

/**
 * `fetchCues(contentId)` answers `{ items }`, `confirm` works like confirmModal, `inTurn`
 * comes from createTurns, `tell` has `info(text)` and `error(text, err)`.
 */
export function createEarlierEdits({ fetchCues, confirm, inTurn, tell }) {
    const asked = new Set();
    // Library -> ids of the old entries whose cues were taken over; every Set is final.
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
        const done = now.change((list) => {
            result = takeOverCues(stored?.items, list, now.durationS);
            return result;
        });
        if (!done) return;
        if (!result.taken) {
            tell.info('None of the earlier cues fits this track');
            return;
        }
        taken.set(library, new Set(taken.get(library)).add(String(row.content_id)));
        listeners.forEach((fn) => fn());
        tell.info(
            result.left
                ? `${cues(result.taken)} taken over, ${result.left} left out: they do not fit this track`
                : `${cues(result.taken)} taken over`
        );
    }

    return {
        offer,
        /** Content ids taken over in `library`, the same Set until one is added. */
        taken: (library) => taken.get(library) || NONE,
        subscribe(fn) {
            listeners.add(fn);
            return () => listeners.delete(fn);
        },
    };
}
