import { useEffect, useRef, useState } from 'react';

import { followLibrary, libraryKeyOf, libraryStep } from '../components/trackEditor/editorModel.js';
import { onLibrarySwitched } from './libraryEvents.js';

/**
 * A track the App holds outside the views (mini-player, the pick for the Studio). It is
 * dropped when another library is open: its id means another track there. The same library
 * read again keeps it.
 *
 * @param {object} libraryStatus the App's library status
 * @returns {[object|null, Function]} like `useState(null)`; the setter is stable
 */
export default function useLibraryTrack(libraryStatus) {
    const [track, setTrack] = useState(null);

    const [seen, setSeen] = useState({ last: '', now: '', serial: 0 });
    const key = libraryKeyOf(libraryStatus);
    if (key !== seen.now) {
        setSeen(followLibrary(seen, key));
        if (libraryStep(seen, key) === 'replace') setTrack(null);
    }

    // A mode switch may open nothing (XML file missing or broken), so no new key comes.
    const modeRef = useRef(libraryStatus.mode);
    useEffect(() => {
        modeRef.current = libraryStatus.mode;
    }, [libraryStatus.mode]);
    useEffect(
        () =>
            onLibrarySwitched((mode) => {
                if (mode !== modeRef.current) setTrack(null);
            }),
        []
    );

    return [track, setTrack];
}
