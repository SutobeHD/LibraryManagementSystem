/**
 * Ranking mode without the DOM: what the view shows for a queue, and what a save
 * did (stay on the track or go on). RankingView.jsx renders the results.
 */

/** What "Mark as Service" sets. The colour id is Rekordbox's: 2 = Red. */
export const SERVICE_MARK = { Rating: 5, ColorID: 2 };

// A Rekordbox XML stores one star as 51 (five as 255), master.db as 1.
const XML_RATING_STEP = 51;
const MAX_STARS = 5;

/**
 * An XML library row in the shape of a master.db row: `ID` instead of `id`, the rating
 * in stars, the color id as a number (the XML parser answers a string). `ratingStep` is
 * what one star is when the rating is written back.
 */
const fromXmlRow = (row) => {
    const raw = row.Rating || 0;
    const stars = raw > MAX_STARS ? Math.round(raw / XML_RATING_STEP) : raw;
    const ColorID = Number(row.ColorID) || 0;
    return { ...row, ID: row.id, Rating: stars, ColorID, ratingStep: XML_RATING_STEP };
};

/** Tracks the `ranking_filter_mode` setting leaves in the queue. */
export const rankingQueue = (rows, mode) => {
    const tracks = rows.map((row) => (row.ID ? row : fromXmlRow(row)));
    if (mode === 'unrated') return tracks.filter((t) => !t.Rating);
    if (mode === 'untagged') return tracks.filter((t) => !t.Comment?.trim());
    return tracks;
};

/** The values the edit fields show for a row of `rankingQueue`. */
export const formOf = (track) => ({
    Rating: track.Rating || 0,
    ColorID: track.ColorID || 0,
    Comment: track.Comment || '',
    Genre: track.Genre || '',
});

/**
 * What the user changed on the track; the rest is not sent, it may be out of date here.
 * `unsure` names fields of a save that failed: it may have landed all the same, so they
 * are sent even when the user went back to the old value.
 */
export const changedFields = (track, fields, unsure = []) => {
    const stored = formOf(track);
    return Object.fromEntries(
        Object.entries(fields).filter(([key, v]) => v !== stored[key] || unsure.includes(key))
    );
};

/**
 * The value of one edit field after a batch turned the open row `before` into `after`:
 * an edit that is not saved yet stays, an untouched field takes the new value.
 */
export const followRow = (key, value, before, after) =>
    value === formOf(before)[key] ? formOf(after)[key] : value;

/** Why the queue is empty: the source has no tracks, or the setting hides all of them. */
export const emptyQueueText = (sourceTotal, mode) => {
    if (sourceTotal === 0) return 'This source has no tracks.';
    const hidden = sourceTotal === 1 ? 'Its only track is' : `All ${sourceTotal} tracks are`;
    const reason = mode === 'unrated' ? 'rated' : 'commented';
    return `${hidden} already ${reason}. The ranking filter in Settings hides them.`;
};

/** 'loading' | 'failed' | 'empty' | 'finished' | 'track' */
export const rankingScreen = (sourceState, index, total) => {
    if (sourceState !== 'ready') return sourceState;
    if (total === 0) return 'empty';
    return index >= total ? 'finished' : 'track';
};

/** Counter and progress bar; the counter never passes the total. */
export const queueProgress = (index, total) => {
    if (total <= 0) return { label: '0 tracks', percent: 0 };
    const position = Math.min(index + 1, total);
    return { label: `Track ${position} / ${total}`, percent: (position / total) * 100 };
};

/** Tag ids to send, or null when there is nothing to write (unread or unchanged). */
export const changedMyTags = (stored, current) => {
    if (!stored || !current) return null;
    const before = new Set(stored);
    const same = before.size === new Set(current).size && current.every((id) => before.has(id));
    return same ? null : current;
};

/**
 * True when the edit fields or My Tags differ from the loaded track. My Tags that are not
 * read yet do not count.
 */
export const hasUnsavedEdits = (track, fields, storedMyTags, myTags) =>
    !!track &&
    (Object.keys(changedFields(track, fields)).length > 0 ||
        changedMyTags(storedMyTags, myTags) !== null);

/** Space means "save and next" in this view, so it must not land on "Discard". */
export const DISCARD_QUESTION = {
    title: 'Discard changes?',
    message: 'Your changes to this track are not saved.',
    confirmLabel: 'Discard',
    cancelLabel: 'Keep editing',
    danger: true,
    defaultButton: 'cancel',
};

/**
 * Asks before a step that drops unsaved edits. `leave` runs `go` at once when nothing is
 * unsaved, else only after `confirm` answered yes; while the question is open, another
 * `leave` does nothing.
 */
export const createLeaveGuard = (confirm) => {
    let asking = false;
    return {
        asking: () => asking,
        leave: async (unsaved, go) => {
            if (asking) return;
            if (unsaved) {
                asking = true;
                try {
                    if (!(await confirm())) return;
                } finally {
                    asking = false;
                }
            }
            go();
        },
    };
};

/**
 * One save at a time, across source changes: a save outlives the queue it started in.
 * `idle()` resolves once no save is running, so a queue fetched after it is not older
 * than the save.
 */
export const createSaveGate = () => {
    let running = null;
    return {
        busy: () => running !== null,
        run: (save) => {
            running = save().finally(() => {
                running = null;
            });
            return running;
        },
        idle: () => Promise.resolve(running).catch(() => {}),
    };
};

// The client gave up waiting, but the backend may still finish the write.
const timedOut = (error) => error?.code === 'ECONNABORTED';
const SAVE_TIMEOUT =
    'The app did not answer in time; the track may or may not be saved. Save again to be sure.';
const MY_TAGS_TIMEOUT = 'The app did not answer in time; My Tags may or may not be saved.';

const FIELD_NAMES = { Rating: 'rating', ColorID: 'color', Comment: 'comment', Genre: 'genre' };

const reasonOf = (error) => {
    const detail = error?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail.trim();
    if (Array.isArray(detail) && detail[0]?.msg) return detail[0].msg;
    if (error && !error.response) return 'The app backend cannot be reached.';
    return error?.message || 'Unknown error';
};

/**
 * Writes one ranked track. `advance` is false only when the rating, colour, comment
 * and genre were not confirmed; `error` is then the message to show. My Tags and the tags
 * inside the audio file cannot hold the user back, but `warning` says what is missing.
 *
 * @param {(url: string, body: object) => Promise<{data: object}>} post
 * @param {{track: object, fields: object, myTagIds?: string[]|null}} edit `track` is a
 *   row of `rankingQueue`, `fields` are its `changedFields` (nothing is sent when there are
 *   none), `fields.Rating` is in stars
 * @returns {Promise<{advance: boolean, error: string|null, warning: string|null}>}
 */
export const saveRankedTrack = async (post, { track, fields, myTagIds = null }) => {
    const stay = (error) => ({ advance: false, error, warning: null });
    if (!track.ID) return stay('Not saved: The track has no library id.');
    const url = `/api/track/${encodeURIComponent(track.ID)}`;
    const body = { ...fields };
    if ('Rating' in body) body.Rating *= track.ratingStep ?? 1;
    const writes = Object.keys(body).length > 0;
    let answer;
    try {
        if (writes) answer = (await post(url, body))?.data;
    } catch (error) {
        return stay(timedOut(error) ? SAVE_TIMEOUT : `Not saved: ${reasonOf(error)}`);
    }
    const missing = [];
    if (answer?.file_tags === 'failed' || answer?.file_tags === 'error') {
        missing.push("The audio file's own tags were not updated.");
    }
    if (myTagIds) {
        try {
            await post(`${url}/mytags`, { tag_ids: myTagIds });
        } catch (error) {
            missing.push(
                timedOut(error) ? MY_TAGS_TIMEOUT : `My Tags were not saved: ${reasonOf(error)}`
            );
        }
    }
    const names = Object.keys(body).map((key) => FIELD_NAMES[key] ?? key);
    const saved = writes ? [`Saved: ${names.join(', ')}.`] : [];
    const warning = missing.length ? [...saved, ...missing].join(' ') : null;
    return { advance: true, error: null, warning };
};

/**
 * What the Space key does in the Ranking view: 'save' (and next track), 'swallow' for
 * the auto-repeat of a held key (it would save track after track), or 'ignore' while
 * the kept-mounted view is hidden or shows no track.
 */
export const spaceAction = ({ active, hasTrack, repeat }) => {
    if (!active || !hasTrack) return 'ignore';
    return repeat ? 'swallow' : 'save';
};
