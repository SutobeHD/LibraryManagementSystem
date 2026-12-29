/**
 * What a failed GET /api/phrase/batch/status means for the poll loop of usePhraseBatch.
 */

export const PHRASE_JOB_LOST_TEXT =
    'The backend no longer knows this batch (it was probably restarted). Cues written so far are kept; start the batch again for the rest.';

/**
 * True when asking again is pointless: jobs live in the backend's memory, so a 404 stays a
 * 404. Everything else (network, 5xx, backend busy) may pass and the poll goes on.
 */
export const isPhraseJobLost = (error) => error?.response?.status === 404;
