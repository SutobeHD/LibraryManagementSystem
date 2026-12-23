/**
 * Default "keep" track of a duplicate group (DuplicateView "Auto (best quality)").
 *
 * The scan marks the group's best copy as `match_class: 'reference'`: of the files
 * at full length (within 2 s of the longest) the lossless one, then the higher real
 * bitrate from file size and length; a file made from a lossy one counts as that one
 * (app/duplicate_scan.py). The library's bitrate field cannot stand in for it: FLAC
 * rows carry none and AAC .m4a rows can report the 1536 kbps PCM rate. Groups without
 * match classes fall back to the highest library bitrate.
 */
export const autoMasterPath = (group) => {
    const members = group?.duplicates || [];
    const reference = members.find((t) => t.match_class === 'reference');
    if (reference?.path) return reference.path;
    const best = [...members].sort((a, b) => (b.bitrate || 0) - (a.bitrate || 0))[0];
    return best?.path || group?.master || null;
};

// Classes that mean "the same recording at full length as the reference".
const COPY_CLASSES = new Set(['reference', 'exact', 'encode']);

const CLASS_TEXT = {
    reference: 'reference',
    exact: 'exact copy',
    encode: 'other encode',
    partial: 'POSSIBLE MATCH',
};

export const isCopyMember = (track) => COPY_CLASSES.has(track?.match_class);

/**
 * Paths a merge removes by default when `keepPath` is kept: copies only.
 *
 * When the kept track is the reference or one of its exact / other-encode copies,
 * the other copies are pre-selected. A "partial" member (possible match: an
 * extended mix, a DJ recording that contains the track, a mashup) is never
 * pre-selected, and nothing is when the kept track itself is a partial member.
 */
export const defaultRemovePaths = (group, keepPath) => {
    const members = group?.duplicates || [];
    const keep = members.find((t) => t.path === keepPath);
    if (!isCopyMember(keep)) return [];
    return members.filter((t) => t.path !== keepPath && isCopyMember(t)).map((t) => t.path);
};

export const formatDuration = (s) => {
    if (s == null || !Number.isFinite(s)) return '—';
    const total = Math.round(s);
    return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`;
};

const fileName = (path) => path?.split(/[\\/]/).pop() || '(unknown)';

const memberLine = (t) => {
    let kind = CLASS_TEXT[t.match_class] || 'unclassified';
    if (t.match_class !== 'reference' && t.confidence != null) {
        kind += ` ${Math.round(t.confidence * 100)}%`;
    }
    const parts = [kind, formatDuration(t.duration_s)];
    if (t.offset_s != null && Math.abs(t.offset_s) >= 0.5) {
        parts.push(`offset ${t.offset_s > 0 ? '+' : '-'}${Math.abs(t.offset_s).toFixed(1)} s`);
    }
    return `• ${fileName(t.path)} — ${parts.join(', ')}`;
};

/**
 * Title + message for the merge confirmation: every track that leaves the library
 * with its class, confidence, length and offset (all against the scan reference).
 * At most `maxRows` tracks are listed; possible matches are called out below.
 */
export const mergeConfirmText = (group, keepPath, removePaths, { maxRows = Infinity } = {}) => {
    const members = group?.duplicates || [];
    const removing = members.filter((t) => t.path !== keepPath && removePaths.includes(t.path));
    const rows = removing.slice(0, maxRows).map(memberLine);
    if (removing.length > rows.length) rows.push(`…and ${removing.length - rows.length} more`);
    const possible = removing.filter((t) => !isCopyMember(t)).length;
    const lines = [`Keep: ${fileName(keepPath)}`, '', `Remove from the library:`, ...rows];
    if (possible > 0) {
        lines.push(
            '',
            `${possible} of them ${possible === 1 ? 'is' : 'are'} only a possible match: shared ` +
                'audio, not a copy (an edit, a mashup or a recording that contains the track).'
        );
    }
    lines.push('', 'Their playlist entries move to the kept track. The files stay on disk.');
    const n = removing.length;
    return {
        title: `Remove ${n} track${n === 1 ? '' : 's'} from the library?`,
        message: lines.join('\n'),
    };
};
