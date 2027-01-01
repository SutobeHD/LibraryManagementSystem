/**
 * Address of the backend: absolute in the Tauri window, '' in a browser (the dev server
 * passes /api on, see vite.config.js). No trailing slash; route paths start with '/'.
 *
 * Its own file, so a module that only needs the address does not load the axios client.
 */
export const apiBaseUrl = () => {
    // Tauri injects these before the page loads.
    const isTauri = !!(window.__TAURI_INTERNALS__ || window.__TAURI_METADATA__ || window.__TAURI__);
    // `?.`: node:test runs this without Vite.
    return isTauri ? import.meta.env?.VITE_API_BASE_URL || 'http://127.0.0.1:8000' : '';
};
