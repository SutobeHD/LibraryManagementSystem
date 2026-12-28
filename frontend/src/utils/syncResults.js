// What the SoundCloud sync result panel shows. Pure, so node:test covers it.

import { safeExternalUrl } from './openExternal.js';

const SOUNDCLOUD_HOSTS = new Set(['soundcloud.com', 'www.soundcloud.com', 'm.soundcloud.com']);

/** The href of an https soundcloud.com page, or null for every other address. */
export function soundcloudLink(raw) {
    const href = safeExternalUrl(raw);
    if (!href) return null;
    const url = new URL(href);
    return url.protocol === 'https:' && SOUNDCLOUD_HOSTS.has(url.hostname) ? href : null;
}

/** "500+" when the server loaded only the first part of the list, else the plain count. */
export function trackCountLabel(playlist) {
    const count = playlist?.track_count ?? 0;
    return playlist?.truncated ? `${count}+` : String(count);
}

/** One result row: its errors, the missing tracks to list, and how many were cut off. */
export function syncResultRow(result, maxRows) {
    const errors = Array.isArray(result?.errors) ? result.errors : [];
    const missing = Array.isArray(result?.missing) ? result.missing : [];
    return {
        errors,
        missing: missing.slice(0, maxRows),
        hiddenCount: Math.max(0, missing.length - maxRows),
        failed: errors.length > 0,
        expandable: errors.length > 0 || missing.length > 0,
    };
}
