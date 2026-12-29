import { useEffect, useState } from 'react';

/**
 * The play state of a view that stays mounted while another tab is open (main.jsx
 * KEEP_ALIVE_VIEWS). A hidden view never plays: leaving the tab pauses it, a track that is
 * loaded meanwhile (a save that ends later) does not start, and coming back stays paused.
 *
 * @param {boolean} active the view is the visible one
 * @returns {[boolean, Function]} like `useState`, starting with "plays"
 */
export default function useShownPlayback(active) {
    const [playing, setPlaying] = useState(true);
    useEffect(() => {
        if (!active && playing) setPlaying(false);
    }, [active, playing]);
    return [playing && active, setPlaying];
}
