/**
 * One sound at a time: a view that starts to play says so, the others pause.
 * Hidden views stay mounted (main.jsx KEEP_ALIVE_VIEWS) and would play on.
 */

export const SOUND_STARTED_EVENT = 'lms:sound-started';

export const announceSoundStart = (owner) => {
    window.dispatchEvent(new CustomEvent(SOUND_STARTED_EVENT, { detail: { owner } }));
};

/** Calls `pause` when a view other than `owner` starts; returns the function that stops it. */
export const onOtherSoundStart = (owner, pause) => {
    const listener = (e) => {
        if (e.detail?.owner !== owner) pause();
    };
    window.addEventListener(SOUND_STARTED_EVENT, listener);
    return () => window.removeEventListener(SOUND_STARTED_EVENT, listener);
};
