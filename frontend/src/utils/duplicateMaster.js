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

/** The track of a group that its live merges kept: not one that was itself merged later. */
export const keptMasterPath = (group, merges) => {
    const isIn = (tracks, t) => tracks.some((m) => samePath(m.path, t.path));
    const merged = merges.flatMap((m) => m.merged);
    const kept = merges.map((m) => m.kept);
    return (group?.duplicates || []).find((t) => isIn(kept, t) && !isIn(merged, t))?.path;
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

const count = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** The tracks a merge folds in, as dialog lines, plus the warning about mere matches. */
const mergedMembers = (group, keepPath, removePaths, maxRows) => {
    const members = (group?.duplicates || []).filter(
        (t) => t.path !== keepPath && removePaths.includes(t.path)
    );
    const rows = members.slice(0, maxRows).map(memberLine);
    if (members.length > rows.length) rows.push(`…and ${members.length - rows.length} more`);
    const possible = members.filter((t) => !isCopyMember(t)).length;
    const warning =
        possible > 0
            ? [
                  '',
                  `${possible} of them ${possible === 1 ? 'is' : 'are'} only a possible match: shared ` +
                      'audio, not a copy (an edit, a mashup or a recording that contains the track).',
              ]
            : [];
    return { n: members.length, rows, warning };
};

/**
 * Title + message for the merge confirmation: every track that leaves the library
 * with its class, confidence, length and offset (all against the scan reference).
 * At most `maxRows` tracks are listed; possible matches are called out below.
 */
export const mergeConfirmText = (group, keepPath, removePaths, { maxRows = Infinity } = {}) => {
    const { n, rows, warning } = mergedMembers(group, keepPath, removePaths, maxRows);
    return {
        title: `Remove ${count(n, 'track')} from the library?`,
        message: [
            `Keep: ${fileName(keepPath)}`,
            '',
            `Remove from the library:`,
            ...rows,
            ...warning,
            '',
            'Their playlist entries move to the kept track. The files stay on disk.',
        ].join('\n'),
    };
};

// ── live library: nothing is removed, the merge can be undone ────────────────

const MAX_NAMES = 3;
const names = (list) =>
    list.length > MAX_NAMES
        ? `${list.slice(0, MAX_NAMES).join(', ')} +${list.length - MAX_NAMES}`
        : list.join(', ');

/** What stays on a duplicate (`stays` of /api/duplicates/merge/preview) in words. */
const staysText = (s = {}) =>
    [
        s.my_tags?.length && `My Tags ${names(s.my_tags)}`,
        s.rating && `rating ${s.rating}`,
        s.color && `colour ${s.color}`,
        s.hot_cues && count(s.hot_cues, 'hot cue'),
        s.memory_cues && count(s.memory_cues, 'memory cue'),
        s.smart_playlists?.length && `smart playlists ${names(s.smart_playlists)}`,
        s.history && count(s.history, 'history entry', 'history entries'),
        s.samplers && count(s.samplers, 'sampler slot'),
        s.hot_cue_banks && count(s.hot_cue_banks, 'hot cue bank entry', 'hot cue bank entries'),
        s.related_tracks && count(s.related_tracks, 'related-tracks link'),
        s.tag_list && 'its Tag List entry',
        s.playlist_folders &&
            count(s.playlist_folders, 'entry on a playlist folder', 'entries on playlist folders'),
    ]
        .filter(Boolean)
        .join(', ');

/**
 * Title + message for a merge in the live Rekordbox library, from the server's preview:
 * what moves, what stays on the duplicates, and that it can be undone.
 */
export const liveMergeConfirmText = (
    group,
    keepPath,
    removePaths,
    preview,
    { maxRows = Infinity } = {}
) => {
    const { n, rows, warning } = mergedMembers(group, keepPath, removePaths, maxRows);
    const stays = (preview.duplicates || [])
        .map((d) => [fileName(d.path), staysText(d.stays)])
        .filter(([, text]) => text)
        .slice(0, maxRows)
        .map(([file, text]) => `• ${file}: ${text}`);
    const {
        entries_moved: moved = 0,
        entries_dropped: dropped = 0,
        plays_added: plays = 0,
    } = preview;
    const unread = (preview.unread || []).map((kind) => kind.replaceAll('_', ' '));
    return {
        title: `Merge ${count(n, 'track')} into the kept one?`,
        message: [
            `Keep: ${fileName(keepPath)}`,
            '',
            'Merge into it:',
            ...rows,
            ...warning,
            '',
            [
                `${count(moved, 'playlist entry moves', 'playlist entries move')} to the kept track.`,
                dropped > 0 &&
                    `${dropped} more just ${dropped === 1 ? 'goes' : 'go'}: the kept track is in that playlist already.`,
                plays > 0 && `${count(plays, 'play is', 'plays are')} added to it.`,
            ]
                .filter(Boolean)
                .join(' '),
            n === 1
                ? 'The duplicate stays in the library, marked [Duplicate] in its comment. Delete it yourself in Rekordbox.'
                : 'The duplicates stay in the library, marked [Duplicate] in their comment. Delete them yourself in Rekordbox.',
            'No file is changed. You can undo the merge here.',
            ...(stays.length > 0 ? ['', 'Does not move, stays on the duplicate:', ...stays] : []),
            ...(unread.length > 0 ? ['', `Could not be checked: ${unread.join(', ')}.`] : []),
        ].join('\n'),
    };
};

/** One line about a finished merge, for the group panel and the toast. */
export const mergeSummary = ({ entries_moved = 0, entries_dropped = 0, plays_added = 0 }) =>
    [
        `${count(entries_moved, 'playlist entry', 'playlist entries')} moved`,
        entries_dropped > 0 && `${entries_dropped} removed (the kept track was in that playlist)`,
        plays_added > 0 && `${count(plays_added, 'play')} added`,
    ]
        .filter(Boolean)
        .join(', ');

const pathKey = (path) => (path || '').replaceAll('/', '\\').toLowerCase();

export const samePath = (a, b) => pathKey(a) === pathKey(b);

/** `{path: play count}` of all scan groups (GET /api/duplicates/results reads today's counts). */
export const playsByPath = (groups) =>
    Object.fromEntries(
        (groups || []).flatMap((g) => (g.duplicates || []).map((t) => [t.path, t.play_count ?? 0]))
    );

/**
 * Note under a scan that ended without a result; `last` = the earlier scan on screen again.
 * Null when there is nothing to add to the error text.
 */
export const scanEndNote = ({ status, done, total }, last) => {
    const when = last?.finished_time
        ? `the result of ${new Date(last.finished_time * 1000).toLocaleString()}`
        : 'the last result';
    if (status !== 'cancelled') return last ? `Showing ${when}.` : null;
    return (
        `Scan cancelled after ${done ?? 0} of ${total ?? 0} files` +
        `${last ? `, showing ${when}` : ''}. ` +
        'Finished fingerprints are cached, so the next scan continues from there.'
    );
};

/** The merges (GET /api/duplicates/merges) that folded a track of this group into another. */
export const mergesOfGroup = (group, merges) => {
    const paths = new Set((group?.duplicates || []).map((t) => pathKey(t.path)));
    return (merges || []).filter((m) => m.merged.some((t) => paths.has(pathKey(t.path))));
};
