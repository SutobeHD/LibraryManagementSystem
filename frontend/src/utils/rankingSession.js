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
 * in stars. `ratingStep` is what one star is when the rating is written back.
 */
const fromXmlRow = (row) => {
    const raw = row.Rating || 0;
    const stars = raw > MAX_STARS ? Math.round(raw / XML_RATING_STEP) : raw;
    return { ...row, ID: row.id, Rating: stars, ratingStep: XML_RATING_STEP };
};

/** Tracks the `ranking_filter_mode` setting leaves in the queue. */
export const rankingQueue = (rows, mode) => {
    const tracks = rows.map((row) => (row.ID ? row : fromXmlRow(row)));
    if (mode === 'unrated') return tracks.filter((t) => !t.Rating);
    if (mode === 'untagged') return tracks.filter((t) => !t.Comment?.trim());
    return tracks;
};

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

const reasonOf = (error) => {
    const detail = error?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail.trim();
    if (Array.isArray(detail) && detail[0]?.msg) return detail[0].msg;
    if (error?.code === 'ECONNABORTED') return 'The app did not answer in time.';
    if (error && !error.response) return 'The app backend cannot be reached.';
    return error?.message || 'Unknown error';
};

/**
 * Writes one ranked track. `advance` is false only when the rating, colour, comment
 * and genre were not written; `error` then names the reason. My Tags and the tags
 * inside the audio file cannot hold the user back, but `warning` says what is missing.
 *
 * @param {(url: string, body: object) => Promise<{data: object}>} post
 * @param {{track: object, fields: object, myTagIds?: string[]|null}} edit `track` is a
 *   row of `rankingQueue`, `fields.Rating` is in stars
 * @returns {Promise<{advance: boolean, error: string|null, warning: string|null}>}
 */
export const saveRankedTrack = async (post, { track, fields, myTagIds = null }) => {
    if (!track.ID) return { advance: false, error: 'The track has no library id.', warning: null };
    const url = `/api/track/${encodeURIComponent(track.ID)}`;
    const body = { ...fields, Rating: fields.Rating * (track.ratingStep ?? 1) };
    let answer;
    try {
        answer = (await post(url, body))?.data;
    } catch (error) {
        return { advance: false, error: reasonOf(error), warning: null };
    }
    const missing = [];
    if (answer?.file_tags === 'failed' || answer?.file_tags === 'error') {
        missing.push("The audio file's own tags were not updated.");
    }
    if (myTagIds) {
        try {
            await post(`${url}/mytags`, { tag_ids: myTagIds });
        } catch (error) {
            missing.push(`My Tags were not saved: ${reasonOf(error)}`);
        }
    }
    const warning = missing.length
        ? `Rating, color, comment and genre saved. ${missing.join(' ')}`
        : null;
    return { advance: true, error: null, warning };
};
