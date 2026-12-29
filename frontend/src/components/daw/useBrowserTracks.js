/**
 * useBrowserTracks — the rows of the DAW browser's track list. The Studio stays mounted while
 * another library opens, so the list belongs to `libraryKey`: it is empty without a library
 * and read again for the next one.
 */
import { useEffect, useState } from 'react';

import { fetchLibraryTracks } from '../../api/api';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { refreshTracks } from '../../utils/trackRefresh';

const RETRY_MS = 3000;

/**
 * @param {string} libraryKey - `libraryKeyOf` the App's library status, '' without a library
 * @returns {{ tracks: Object[], isLoading: boolean }}
 */
export default function useBrowserTracks(libraryKey) {
    const [tracks, setTracks] = useState([]);
    const [isLoading, setIsLoading] = useState(false);

    // Smart Rename / Batch Comment: a double-click must load the file from its new path.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => setTracks((rows) => refreshTracks(rows, changes))),
        []
    );

    // One retry after 3s: the backend may not be ready, or the library still empty.
    useEffect(() => {
        if (!libraryKey) return undefined;
        let isCurrent = true;
        let retryTimer = null;
        const fetchTracks = async (isRetry = false) => {
            let rows = [];
            try {
                const { data } = await fetchLibraryTracks();
                // Endpoint may return plain array or { tracks: [...] } — handle both
                rows = Array.isArray(data) ? data : data?.tracks || [];
            } catch (err) {
                console.warn('[DawBrowser] Failed to load tracks:', err);
            }
            if (!isCurrent) return; // an answer from the library before
            setTracks(rows);
            setIsLoading(false);
            if (rows.length === 0 && !isRetry) {
                retryTimer = setTimeout(() => fetchTracks(true), RETRY_MS);
            }
        };
        setIsLoading(true);
        fetchTracks();
        return () => {
            isCurrent = false;
            clearTimeout(retryTimer);
            setTracks([]);
            setIsLoading(false);
        };
    }, [libraryKey]);

    return { tracks, isLoading };
}
