// Unsaved edits of tracks that have left the library: the backend refuses them for
// ever, and the track cannot be opened any more to discard them. The user is asked once
// per app start whether to throw such an edit away. Pure: queue and dialog are handed in.

export const nameOf = (entry) => entry.title || `track ${entry.trackId}`;

const keyOf = (entry) => `${entry.library}|${entry.trackId}`;

/** `inTurn(ask)` runs one `ask` after the other and answers what it answers. */
export function createTurns() {
    let last = Promise.resolve();
    return (ask) => {
        const turn = last.then(ask);
        last = turn.catch(() => {});
        return turn;
    };
}

/** `queue` is the save queue of the `what`s, `confirm` works like confirmModal. */
export function createLostEdits({ queue, confirm, inTurn, what = 'cue edit' }) {
    const kept = new Set();
    let shown = '';
    let asking = false;

    const waiting = () => queue.lost(shown).filter((e) => !kept.has(keyOf(e)));

    async function askAll() {
        if (asking) return;
        asking = true;
        try {
            for (let [e] = waiting(); e; [e] = waiting()) {
                const entry = e;
                const answer = await inTurn(() =>
                    // Settled, or the page left, while another dialog was open.
                    waiting().includes(entry)
                        ? confirm({
                              title: `Throw away this ${what}?`,
                              message: `"${nameOf(entry)}" is no longer in this library. Its ${what} was never saved.`,
                              // Nobody asked for this dialog and the edit has no way back:
                              // an Enter or Space meant for the page has to keep it.
                              confirmLabel: 'Keep',
                              discardLabel: 'Throw away',
                              cancelLabel: 'Decide later',
                          })
                        : null
                );
                if (answer === 'discard') queue.drop(entry);
                else if (answer !== null) kept.add(keyOf(entry));
            }
        } finally {
            asking = false;
        }
    }

    return {
        /** The library whose lost edits may be asked about, '' while the page is hidden. */
        show(library) {
            shown = library;
            return askAll();
        },
        /** The queue changed. */
        look: askAll,
    };
}
