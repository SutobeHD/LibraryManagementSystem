/**
 * variantModel — what the Versions panel shows for one track's variant cluster.
 *
 * Pure: no React, no network (the imports carry extensions so `node --test` runs it
 * without a resolver). Cluster shape: `GET /api/variants/{track_id}` → `cluster`
 * (`app/variant_detector.py::_cluster_out` plus the library fields `app/main.py` adds).
 *
 * Tiers (analysis-remix-detector OQ3): a link >= 0.75 is auto-grouped (same title root,
 * same artist), 0.5-0.74 is a suggestion (same root, other artist), below 0.5 hidden.
 * The canonical row carries no link of its own and is always shown.
 */

import { VARIANT_CONFIDENCE_AUTO, VARIANT_CONFIDENCE_SUGGESTED } from '../config/constants.js';

export const TIER_AUTO = 'auto';
export const TIER_SUGGESTED = 'suggested';
export const TIER_HIDDEN = 'hidden';

/** Panel states: never scanned, scanned without other versions, has versions. */
export const STATE_UNSCANNED = 'unscanned';
export const STATE_SINGLE = 'single';
export const STATE_CLUSTER = 'cluster';

const LABELS = {
    original: 'Original',
    extended: 'Extended',
    radio: 'Radio',
    club: 'Club',
    dub: 'Dub',
    instrumental: 'Instrumental',
    acapella: 'Acapella',
    vip: 'VIP',
    remix: 'Remix',
    bootleg: 'Bootleg',
    edit: 'Edit',
    mashup: 'Mashup',
};

const SECONDS_PER_MINUTE = 60;

export const confidenceTier = (confidence) => {
    const c = Number(confidence);
    if (!Number.isFinite(c)) return TIER_HIDDEN;
    if (c >= VARIANT_CONFIDENCE_AUTO) return TIER_AUTO;
    if (c >= VARIANT_CONFIDENCE_SUGGESTED) return TIER_SUGGESTED;
    return TIER_HIDDEN;
};

/** "Extended", "Skone Remix" — the variant label, with the remixer in front when known. */
export const variantLabelText = (label, remixer) => {
    const name = LABELS[label] ?? (label ? String(label) : LABELS.original);
    const who = typeof remixer === 'string' ? remixer.trim() : '';
    return who ? `${who} ${name}` : name;
};

/** Members worth a row: the canonical plus every link at or above the suggestion floor. */
export const visibleMembers = (cluster) => {
    const members = Array.isArray(cluster?.members) ? cluster.members : [];
    return members.filter((m) => m.canonical || confidenceTier(m.confidence) !== TIER_HIDDEN);
};

/** What the panel header says: state + how many versions in which tier. */
export const clusterSummary = (cluster) => {
    if (!cluster) {
        return { state: STATE_UNSCANNED, versions: 0, auto: 0, suggested: 0 };
    }
    const shown = visibleMembers(cluster);
    const links = shown.filter((m) => !m.canonical);
    const auto = links.filter((m) => confidenceTier(m.confidence) === TIER_AUTO).length;
    return {
        state: shown.length >= 2 ? STATE_CLUSTER : STATE_SINGLE,
        versions: shown.length,
        auto,
        suggested: links.length - auto,
    };
};

/** m:ss, or '-' for an unknown length. */
export const formatLength = (seconds) => {
    const s = Number(seconds);
    if (!Number.isFinite(s) || s <= 0) return '-';
    const whole = Math.floor(s);
    const rest = String(whole % SECONDS_PER_MINUTE).padStart(2, '0');
    return `${Math.floor(whole / SECONDS_PER_MINUTE)}:${rest}`;
};

export const trackIdOf = (track) => {
    const id = track?.id ?? track?.ID;
    return id === undefined || id === null || id === '' ? null : String(id);
};
