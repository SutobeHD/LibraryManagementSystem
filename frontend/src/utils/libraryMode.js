import { XML_IMPORT_TIMEOUT_MS } from '../config/constants.js';

/**
 * Switch the backend to `mode` and open that library. Throws when no library is open
 * afterwards: the route answers 200 for an unreadable file too, with `loaded: false`.
 */
export async function openLibraryMode(post, mode) {
    // The call loads the library, a big one takes longer than the 10 s default.
    const { data } = await post('/api/library/mode', { mode }, { timeout: XML_IMPORT_TIMEOUT_MS });
    if (data?.status === 'error') throw new Error('This library is not available.');
    if (data?.loaded === false) {
        throw new Error('The library file is missing or cannot be read.');
    }
    return data;
}
