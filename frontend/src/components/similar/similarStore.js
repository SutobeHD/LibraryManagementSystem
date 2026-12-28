// Which track the "Ähnliche Tracks" panel belongs to (null = closed). A module store, so
// the menu of any track table opens the one panel main.jsx mounts, without prop chains.
import { useSyncExternalStore } from 'react';

let seed = null;
const listeners = new Set();

const publish = (next) => {
    seed = next;
    listeners.forEach((listener) => listener());
};

export const openSimilarTracks = (track) => publish(track || null);
export const closeSimilarTracks = () => publish(null);
export const getSimilarSeed = () => seed;

export const subscribeSimilarSeed = (listener) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
};

export const useSimilarSeed = () => useSyncExternalStore(subscribeSimilarSeed, getSimilarSeed);
