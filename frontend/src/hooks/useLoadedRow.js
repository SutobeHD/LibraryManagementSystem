import { useState } from 'react';

import { isSameSelection } from '../utils/trackRefresh';

/**
 * The track row whose audio a player has loaded. After a rename the view passes the same
 * track with a new path; as long as `keep` is true (the audio is there) the loaded row
 * stays, so nothing reloads and playback goes on. Any other row is taken at once, also the
 * same track picked again from a list.
 */
export default function useLoadedRow(row, keep) {
    const [loaded, setLoaded] = useState(row);
    if (row === loaded || (keep && isSameSelection(row, loaded))) return loaded;
    setLoaded(row);
    return row;
}
