/**
 * Default "keep" track of a duplicate group (DuplicateView "Auto (best quality)").
 *
 * The scan marks the group's best-quality copy as `match_class: 'reference'`
 * (lossless first, then longer, then the higher real bitrate from file size and
 * length; app/duplicate_scan.py). The library's bitrate field cannot stand in for
 * it: FLAC rows carry none and AAC .m4a rows can report the 1536 kbps PCM rate.
 * Groups without match classes fall back to the highest library bitrate.
 */
export const autoMasterPath = (group) => {
    const members = group?.duplicates || [];
    const reference = members.find((t) => t.match_class === 'reference');
    if (reference?.path) return reference.path;
    const best = [...members].sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0))[0];
    return best?.path || group?.master || null;
};
