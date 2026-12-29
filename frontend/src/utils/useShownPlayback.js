import { useCallback, useLayoutEffect, useRef, useState } from 'react';

/**
 * The play state of a view that stays mounted while another tab is open (main.jsx
 * KEEP_ALIVE_VIEWS). A hidden view never plays: leaving the tab pauses it, a track that is
 * loaded meanwhile (a save that ends later) does not start, and coming back stays paused.
 *
 * "Plays" is kept as the visit it was said in and counts for that visit only. Resetting a
 * plain flag in an effect lost to a "play" in the same update: the flag stayed set, and the
 * track started on return.
 *
 * @param {boolean} active the view is the visible one
 * @returns {[boolean, (playing: boolean) => void]} starts with "plays"; the setter is stable
 */
export default function useShownPlayback(active) {
    const [visit, setVisit] = useState({ active, number: 1 });
    if (visit.active !== active) setVisit({ active, number: visit.number + (active ? 1 : 0) });
    const [playedIn, setPlayedIn] = useState(active ? visit.number : 0);

    const visitRef = useRef(visit.number);
    useLayoutEffect(() => {
        visitRef.current = visit.number;
    }, [visit.number]);
    const setPlaying = useCallback((playing) => setPlayedIn(playing ? visitRef.current : 0), []);

    return [active && playedIn === visit.number, setPlaying];
}
