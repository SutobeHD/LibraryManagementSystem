/**
 * useBrowserTracks — the rows of the DAW browser's track list. The Studio stays mounted while
 * another library opens, so the list belongs to `libraryKey`: it is empty without a library
 * and read again for the next one, or when tracks were added (an export, an import).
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

    useEffect(() => {
        if (!libraryKey) return undefined;
        let isCurrent = true;
        let retryTimer = null;
        let asked = 0;
        let shown = 0;
        // One retry after 3s: the backend may not be ready, or the library still empty.
        const fetchTracks = async (mayRetry = false) => {
            asked += 1;
            const number = asked;
            let rows = null;
            try {
                const { data } = await fetchLibraryTracks();
                // Endpoint may return plain array or { tracks: [...] } — handle both
                rows = Array.isArray(data) ? data : data?.tracks || [];
            } catch (err) {
                console.warn('[DawBrowser] Failed to load tracks:', err);
            }
            // From the library before, or older than the list on screen.
            if (!isCurrent || number < shown) return;
            if (rows) {
                shown = number;
                setTracks(rows);
            }
            setIsLoading(false);
            if (!rows?.length && mayRetry) retryTimer = setTimeout(fetchTracks, RETRY_MS);
        };
        // Smart Rename / Batch Comment name the rows: a double-click must load the file from
        // its new path. Without names the rows are read again, the old ones stay meanwhile.
        const stopListening = onLibraryTracksChanged((changes) => {
            if (changes.length === 0) fetchTracks();
            else setTracks((rows) => refreshTracks(rows, changes));
        });
        setIsLoading(true);
        fetchTracks(true);
        return () => {
            isCurrent = false;
            stopListening();
            clearTimeout(retryTimer);
            setTracks([]);
            setIsLoading(false);
        };
    }, [libraryKey]);

    return { tracks, isLoading };
}
