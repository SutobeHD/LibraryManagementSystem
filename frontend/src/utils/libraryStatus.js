/**
 * What the App shows for an answer of GET /api/library/status.
 *
 * `loaded` stays true while the backend reads the library again (choosing the mode on the
 * start screen does that), and `tracks` counts up from 0 meanwhile. Taken as the end, such
 * an answer stopped the poll and left "1.453 tracks" in the top bar.
 */

/** Nothing more to wait for: the library is open and its track count is complete. */
export const isStatusFinal = (status) => Boolean(status?.loaded && !status.loading);

/**
 * The answer speaks of another library mode than the page is in: a backend that was restarted
 * boots in its own mode, and the page may ask before a refused request starts the recovery.
 * A switch made in the app sets the page's mode first, so its answers pass.
 */
export const isForeignMode = (appMode, answer) =>
    (appMode === 'xml' || appMode === 'live') && answer?.mode !== appMode;

/**
 * The next status after `answer`. While the library is being read, one that is on screen
 * keeps its last complete numbers; otherwise it does not count as loaded yet, so the views
 * do not ask for half a library.
 */
export const nextLibraryStatus = (prev, answer) => {
    if (!answer.loading) return answer;
    if (prev?.loaded && prev.mode === answer.mode) return { ...prev, loading: true };
    return { ...answer, loaded: false };
};
