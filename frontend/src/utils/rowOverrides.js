/**
 * Local edits of the track table (rating, colour, BPM/Key) without the DOM: an
 * id -> {base, fields, merged} map instead of writes into the `tracks` prop objects.
 * `base` is the prop object the edit was made on. Once the parent hands over a fresh
 * object for that id (a reload), the server copy wins and the override is dropped; a row
 * that only took a batch change (trackRefresh.js) keeps it.
 */
import { isSameListRow } from './trackRefresh.js';

const MERGED_BASE = new WeakMap();

export const trackIdOf = (t) => t.id || t.ID;

export const baseOf = (track) => MERGED_BASE.get(track) || track;

export function withOverride(map, base, fields) {
    const id = trackIdOf(base);
    const cur = map.get(id);
    const nextFields = { ...(cur && cur.base === base ? cur.fields : null), ...fields };
    for (const k of Object.keys(nextFields)) {
        if (nextFields[k] === base[k]) delete nextFields[k];
    }
    const next = new Map(map);
    if (Object.keys(nextFields).length === 0) {
        next.delete(id);
    } else {
        const merged = { ...base, ...nextFields };
        MERGED_BASE.set(merged, base);
        next.set(id, { base, fields: nextFields, merged });
    }
    return next;
}

/** The overrides that still belong to a row of `tracks`; the same map when all do. */
export function keepOverrides(map, tracks) {
    if (map.size === 0) return map;
    const present = new Set(tracks);
    const gone = [...map].filter(([, entry]) => !present.has(entry.base));
    if (gone.length === 0) return map;
    const rowOf = new Map(tracks.map((t) => [trackIdOf(t), t]));
    let next = new Map(map);
    for (const [id, { base, fields }] of gone) {
        next.delete(id);
        const row = rowOf.get(id);
        if (!isSameListRow(row, base)) continue;
        // A field the batch changed as well: the batch came later.
        const kept = Object.entries(fields).filter(([k]) => row[k] === base[k]);
        next = withOverride(next, row, Object.fromEntries(kept));
    }
    return next;
}

/**
 * Takes a refused save back, unless a newer edit replaced its value.
 * `base` is the row the edit was made on, `previous` what the row showed before.
 */
export function rollBackOverride(map, base, fields, previous) {
    const cur = map.get(trackIdOf(base));
    if (!cur || !isSameListRow(cur.base, base)) return map;
    const rollback = {};
    for (const k of Object.keys(fields)) {
        const now = k in cur.fields ? cur.fields[k] : cur.base[k];
        if (now === fields[k]) rollback[k] = previous[k];
    }
    return Object.keys(rollback).length ? withOverride(map, cur.base, rollback) : map;
}
