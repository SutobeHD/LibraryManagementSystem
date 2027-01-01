import { TRACK_EDITOR_CLOSE_FLUSH_MS } from '../config/constants.js';

// What has to be saved before the app closes. The window's close button lives in main.jsx
// and the pages that save are loaded lazily, so they meet here.

const flushes = new Set();

/** `flush` returns a promise. Returns the function that takes it back. */
export function registerCloseFlush(flush) {
    flushes.add(flush);
    return () => flushes.delete(flush);
}

/** Resolves when every flush is done, at the latest after `limitMs`. Never rejects. */
export async function flushBeforeClose(limitMs = TRACK_EDITOR_CLOSE_FLUSH_MS) {
    if (!flushes.size) return;
    let timer = null;
    const limit = new Promise((resolve) => {
        timer = setTimeout(resolve, limitMs);
    });
    const all = [...flushes].map(async (flush) => flush());
    await Promise.race([Promise.allSettled(all), limit]);
    clearTimeout(timer);
}
