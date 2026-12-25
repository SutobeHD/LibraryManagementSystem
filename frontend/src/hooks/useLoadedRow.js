import { useState } from 'react';

import { isRefreshOf } from '../utils/trackRefresh';

/**
 * The track row whose audio a player has loaded. After a rename the view passes the same
 * track with a new path; as long as `keep` is true (the audio is there) the loaded row
 * stays, so nothing reloads and playback goes on. Any other row is taken at once.
 */
export default function useLoadedRow(row, keep) {
    const [loaded, setLoaded] = useState(row);
    if (row === loaded || (keep && isRefreshOf(row, loaded))) return loaded;
    setLoaded(row);
    return row;
}
