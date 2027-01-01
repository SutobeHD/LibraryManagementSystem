/**
 * Would a paste or duplicate change the timeline at all?
 *
 * Same conditions as PASTE_INSERT and DUPLICATE_SELECTION in
 * audio/dawState/regions.js. When they do not hold, the reducer returns the
 * same state, and the effect that restarts the playback after an edit never
 * runs: callers must ask here before they stop the engine.
 */

/** @param {Array} clipboard */
export function canPaste(clipboard) {
    return clipboard.length > 0;
}

/**
 * @param {Array<{id: string}>} regions
 * @param {Set<string>} selectedRegionIds
 */
export function canDuplicate(regions, selectedRegionIds) {
    return regions.some((region) => selectedRegionIds.has(region.id));
}
