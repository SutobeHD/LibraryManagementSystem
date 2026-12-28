/**
 * DuplicateView — Acoustic Duplicate Finder & Merge UI
 *
 * Left panel: list of duplicate groups with match class + confidence, filterable by class.
 * Right panel: horizontal cards per track in the group, each with its own match class.
 * Master selection: click a card or "Auto" (the scan's reference = best full-length copy).
 * Every other card has a "Remove" tick. Copies (exact / other encode) start ticked
 * when the kept track is the reference or one of its copies; possible matches
 * (partial) never do. Merge options: "Merge Play Counts" checkbox.
 * Merge → confirm dialog listing every track it removes → POST /api/duplicates/merge.
 *
 * Live Rekordbox library (GET /api/duplicates/merges → mode "live"): nothing is removed.
 * Entries and plays go to the kept track, the duplicates stay and carry "[Duplicate]" in
 * their comment. The dialog lists what moves and what stays (/merge/preview); a merged
 * group shows its merge and "Undo merge" (/merge/undo), also after a rescan or restart.
 *
 * Match classes (backend app/duplicate_scan.py):
 *   exact   — identical decoded audio (copy, retag, WAV/FLAC/AIFF of the same PCM)
 *   encode  — same recording, other encode (MP3/AAC/FLAC of one master)
 *   partial — possible duplicate: a long stretch of shared audio (trimmed copy / edit)
 *
 * Scan flow:
 *   1. Load all library track paths
 *   2. POST /api/duplicates/scan → {job_id}   (409 while another scan runs → attach to it)
 *   3. Poll GET /api/duplicates/results?job_id=... (phase, done/total, cached, failed)
 *   4. Cancel → POST /api/duplicates/cancel; finished fingerprints stay cached
 *   5. Show groups
 * On mount GET /api/duplicates/latest re-attaches to a running scan or shows the last result.
 * A scan that was cancelled or failed brings the last finished result back (last_done_job_id).
 *
 * Design: Melodex tokens (mx-*, ink-*, amber2, bad/ok).
 */

import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import {
    AlertTriangle,
    Check,
    Copy,
    GitMerge,
    Loader2,
    RefreshCw,
    Trash2,
    Undo2,
    X,
    Zap,
} from 'lucide-react';
import api, { fetchLibraryTracks } from '../api/api';
import toast from 'react-hot-toast';
import { confirmModal } from './ConfirmModal';
import { useContextMenu } from './shared/ContextMenu';
import { MENU_ACTIONS } from './shared/menuActions';
import {
    duplicateGroupMenuItems,
    duplicateTrackMenuItems,
    duplicateViewMenuItems,
} from './shared/viewMenus';
import {
    autoMasterPath,
    defaultRemovePaths,
    formatDuration,
    isCopyMember,
    keptMasterPath,
    liveMergeConfirmText,
    mergeConfirmText,
    mergesOfGroup,
    mergeSummary,
    playsByPath,
    samePath,
    scanEndNote,
} from '../utils/duplicateMaster';
import { announceLibraryTracksChanged } from '../utils/libraryEvents';
import {
    DUPLICATE_MERGE_CONFIRM_MAX_ROWS,
    DUPLICATE_SCAN_MAX_POLL_FAILURES,
    DUPLICATE_SCAN_POLL_INTERVAL_MS,
} from '../config/constants';

const log = (level, msg, data) => console[level]?.(`[DuplicateView] ${msg}`, data ?? '');

/** The server's words for a failed request; an undo conflict answers {message, conflicts}. */
const errorText = (e) => {
    const detail = e?.response?.data?.detail;
    return detail?.message || detail || e?.message || 'Unknown error';
};

// ─────────────────────────────────────────────────────────────────────────────
//  Helpers
// ─────────────────────────────────────────────────────────────────────────────

const formatMb = (mb) => {
    if (mb == null) return '—';
    return mb >= 100 ? `${Math.round(mb)} MB` : `${mb.toFixed(1)} MB`;
};

const formatPercent = (v) => `${Math.round((v ?? 0) * 100)}%`;

// Full class strings (not built at runtime) so Tailwind's content scan keeps them.
const MATCH_CLASSES = {
    exact: {
        label: 'Exact copy',
        short: 'Exact',
        tone: 'text-bad bg-bad/10 border-bad/30',
        hint: 'Identical audio: a copy, a retagged file, or the same PCM as WAV/FLAC/AIFF.',
    },
    encode: {
        label: 'Same recording, other encode',
        short: 'Other encode',
        tone: 'text-amber2 bg-amber2/10 border-amber2/30',
        hint: 'The same recording in another format or bitrate, e.g. an MP3 made from the AIFF.',
    },
    partial: {
        label: 'Possible (trimmed / edit)',
        short: 'Possible',
        tone: 'text-info bg-info/10 border-info/30',
        hint: 'Shares a long stretch of audio: a trimmed copy, an edit, a mashup or a recording that contains the track. Never removed unless you tick it.',
    },
    reference: {
        label: 'Reference',
        short: 'Reference',
        tone: 'text-ink-secondary bg-mx-hover border-line-subtle',
        hint: 'The track the others are compared to: of the full-length files (within 2 s of the longest) the lossless one, then the higher real bitrate. A file made from an MP3 or AAC counts as that, not as lossless. Next to a possible match it is only the longer file, not a better copy.',
    },
};

const CLASS_FILTERS = ['exact', 'encode', 'partial'];

const classMeta = (kind) => MATCH_CLASSES[kind] || MATCH_CLASSES.exact;

const PHASE_LABELS = {
    library: 'Loading library track list…',
    queued: 'Starting…',
    index: 'Checking files and the fingerprint cache…',
    fingerprint: 'Fingerprinting audio…',
    match: 'Comparing fingerprints…',
    enrich: 'Loading track details…',
};

/** Badge for a match class; confidence is shown unless the class is the reference. */
const ClassBadge = ({ kind, confidence, title }) => {
    const meta = classMeta(kind);
    return (
        <span
            className={`inline-flex items-center gap-1 text-[10px] font-bold px-1.5 py-0.5 rounded-mx-xs border ${meta.tone}`}
            title={title || meta.hint}
        >
            {meta.short}
            {kind !== 'reference' && confidence != null && (
                <span className="font-mono font-semibold">{formatPercent(confidence)}</span>
            )}
        </span>
    );
};

/** "+20.0 s" style offset text for a member whose audio is shifted against the reference. */
const offsetText = (offsetS) => {
    if (offsetS == null || Math.abs(offsetS) < 0.5) return null;
    return offsetS > 0
        ? `starts ${offsetS.toFixed(1)} s into the reference`
        : `${Math.abs(offsetS).toFixed(1)} s more at the start`;
};

// ─────────────────────────────────────────────────────────────────────────────
//  TrackCard — one card in the group detail panel
// ─────────────────────────────────────────────────────────────────────────────

/**
 * TrackCard — displays metadata for one track in a duplicate group.
 *
 * Props:
 *   track          — {path, title, artist, format, bitrate, size_mb, play_count,
 *                     match_class, confidence, offset_s, duration_s}
 *   isMaster       — whether this track is the selected master (keep)
 *   willRemove     — whether a merge removes this track (its "Remove" tick)
 *   onSelect       — called when the card is clicked (make it the master)
 *   onToggleRemove — called when the "Remove" tick is clicked
 *   onContextMenu  — right-click on the card (shared context menu)
 */
const TrackCard = ({
    track,
    isMaster,
    willRemove,
    live,
    merged,
    onSelect,
    onToggleRemove,
    onContextMenu,
}) => {
    const offset = offsetText(track.offset_s);
    return (
        <div
            className={`flex-shrink-0 w-56 p-3 rounded-mx-md border transition-all cursor-pointer ${
                isMaster
                    ? 'bg-amber2/5 border-amber2/40'
                    : willRemove
                      ? live
                          ? 'bg-info/5 border-info/30'
                          : 'bg-bad/5 border-bad/30'
                      : 'bg-mx-card border-line-subtle hover:border-line-default'
            }`}
            onClick={merged ? undefined : onSelect}
            onContextMenu={onContextMenu}
            data-testid="duplicate-track-card"
        >
            {/* Radio (keep) or Remove tick */}
            <div className="flex items-center gap-2 mb-2.5">
                <div
                    className={`w-3.5 h-3.5 rounded-full border-2 flex items-center justify-center ${
                        isMaster ? 'border-amber2 bg-amber2' : 'border-line-default'
                    }`}
                >
                    {isMaster && <div className="w-1.5 h-1.5 rounded-full bg-mx-deepest" />}
                </div>
                {isMaster ? (
                    <span className="text-[10px] font-semibold uppercase tracking-wider text-amber2">
                        Keep
                    </span>
                ) : merged ? (
                    <span
                        className="flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider text-ok"
                        title="Merged into the kept track. Still in the library, marked [Duplicate] in its comment."
                    >
                        <Check size={11} /> Merged
                    </span>
                ) : (
                    <label
                        className={`flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider cursor-pointer ${
                            !willRemove ? 'text-ink-muted' : live ? 'text-info' : 'text-bad'
                        }`}
                        onClick={(e) => e.stopPropagation()}
                        title={
                            live
                                ? 'Ticked: its playlist entries and plays go to the kept track. It stays in the library, marked as a duplicate.'
                                : willRemove
                                  ? 'Merge removes this track from the library'
                                  : 'Stays in the library. Tick to remove it on merge.'
                        }
                    >
                        <input
                            type="checkbox"
                            checked={willRemove}
                            onChange={onToggleRemove}
                            className={`${live ? 'accent-info' : 'accent-bad'} w-3 h-3`}
                            data-testid="duplicate-remove-tick"
                        />
                        {live ? 'Merge' : willRemove ? 'Remove' : 'Stays'}
                    </label>
                )}
                {track.match_class && (
                    <span className="ml-auto">
                        <ClassBadge kind={track.match_class} confidence={track.confidence} />
                    </span>
                )}
            </div>

            {/* Track info */}
            <p
                className="text-[12px] font-semibold text-ink-primary truncate mb-0.5"
                title={track.path}
            >
                {track.title || track.path?.split(/[\\/]/).pop() || '(untitled)'}
            </p>
            <p className="text-[10px] text-ink-muted truncate mb-2">{track.artist || '—'}</p>

            {/* Meta grid */}
            <div className="space-y-1 text-[10px] font-mono text-ink-secondary">
                <div className="flex justify-between">
                    <span className="text-ink-muted">Format</span>
                    <span>{track.format || '—'}</span>
                </div>
                <div className="flex justify-between">
                    <span className="text-ink-muted">Bitrate</span>
                    <span>{track.bitrate ? `${track.bitrate} kbps` : '—'}</span>
                </div>
                <div className="flex justify-between">
                    <span className="text-ink-muted">Length</span>
                    <span>{formatDuration(track.duration_s)}</span>
                </div>
                <div className="flex justify-between">
                    <span className="text-ink-muted">Size</span>
                    <span>{formatMb(track.size_mb)}</span>
                </div>
                <div className="flex justify-between">
                    <span className="text-ink-muted">Plays</span>
                    <span>{track.play_count ?? 0}</span>
                </div>
            </div>
            {offset && <p className="mt-2 text-[10px] text-info">Audio {offset}</p>}
        </div>
    );
};

// ─────────────────────────────────────────────────────────────────────────────
//  GroupDetail — right panel
// ─────────────────────────────────────────────────────────────────────────────

/**
 * GroupDetail — right panel showing cards for all tracks in a duplicate group.
 *
 * Props:
 *   group           — {master, match_class, confidence, similarity, duplicates: [{path,...}]}
 *   mode            — library mode ('live' / 'xml'; null until known: no merge yet)
 *   merges          — live merges of this group's tracks (GET /api/duplicates/merges)
 *   plays           — {path: play count} read after a merge or an undo; else the scan's
 *   onMergeSuccess  — called when a merge or an undo changed the library
 */
const GroupDetail = ({ group, mode, merges, plays, onMergeSuccess }) => {
    const live = mode === 'live';
    const members = useMemo(() => group.duplicates || [], [group]);
    const isMerged = useCallback(
        (path) => merges.some((m) => m.merged.some((t) => samePath(t.path, path))),
        [merges]
    );
    // After a live merge the kept track stays the group's master.
    const startMaster = keptMasterPath(group, merges) || autoMasterPath(group);
    const [masterPath, setMasterPath] = useState(startMaster);
    const [removePaths, setRemovePaths] = useState(() => defaultRemovePaths(group, startMaster));
    const [mergePlayCounts, setMergePlayCounts] = useState(true);
    const [merging, setMerging] = useState(false);
    const [merged, setMerged] = useState(false);
    const cardMenu = useContextMenu();

    const chooseMaster = useCallback(
        (path) => {
            setMasterPath(path);
            setRemovePaths(defaultRemovePaths(group, path));
        },
        [group]
    );

    // Reset when group changes
    useEffect(() => {
        chooseMaster(startMaster);
        setMerged(false);
    }, [startMaster, chooseMaster]);

    const handleAutoSelect = () => chooseMaster(startMaster);

    const toggleRemove = (path) =>
        setRemovePaths((prev) =>
            prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]
        );

    const removing = removePaths.filter((p) => p !== masterPath && !isMerged(p));
    const staying = members.filter(
        (t) => t.path !== masterPath && !removing.includes(t.path) && !isMerged(t.path)
    );
    const possibleStaying = staying.filter((t) => !isCopyMember(t)).length;

    const handleMerge = async () => {
        if (removing.length === 0) {
            toast.error(
                live
                    ? 'Nothing to merge — tick "Merge" on the duplicates'
                    : 'Nothing to remove — tick "Remove" on the tracks to merge'
            );
            return;
        }
        const body = {
            keep_path: masterPath,
            remove_paths: removing,
            merge_play_counts: mergePlayCounts,
        };
        const maxRows = DUPLICATE_MERGE_CONFIRM_MAX_ROWS;
        setMerging(true);
        try {
            let question;
            if (live) {
                const preview = (await api.post('/api/duplicates/merge/preview', body)).data.data;
                question = {
                    ...liveMergeConfirmText(group, masterPath, removing, preview, { maxRows }),
                    confirmLabel: `Merge ${removing.length}`,
                };
            } else {
                question = {
                    ...mergeConfirmText(group, masterPath, removing, { maxRows }),
                    confirmLabel: `Remove ${removing.length}`,
                    danger: true,
                };
            }
            if (!(await confirmModal(question))) return;

            log('info', 'merging', body);
            const res = await api.post('/api/duplicates/merge', body);
            if (res.data?.status !== 'ok') throw new Error(res.data?.message || 'Merge failed');

            const result = res.data.data;
            if (live) {
                toast.success(`Merged — ${mergeSummary(result)}`);
                announceLibraryTracksChanged();
            } else {
                toast.success(`Merged — ${result.removed} duplicate(s) removed from library`);
                setMerged(true);
            }
            onMergeSuccess?.();
            log('info', 'merge success', result);
        } catch (e) {
            log('error', 'merge failed', e);
            toast.error(`Merge failed: ${errorText(e)}`);
        } finally {
            setMerging(false);
        }
    };

    const handleUndo = async (merge) => {
        const ok = await confirmModal({
            title: 'Undo this merge?',
            message:
                'The playlists, the play count and the comments go back to what they were ' +
                `before the merge (${mergeSummary(merge)}).`,
            confirmLabel: 'Undo merge',
        });
        if (!ok) return;
        const undo = (skipChanged) =>
            api.post('/api/duplicates/merge/undo', {
                run_id: merge.run_id,
                skip_changed: skipChanged,
            });
        setMerging(true);
        try {
            try {
                await undo(false);
            } catch (e) {
                const detail = e?.response?.data?.detail;
                if (!detail?.can_skip) throw e;
                const rest = await confirmModal({
                    title: 'Some things changed since the merge',
                    message: [
                        ...detail.conflicts.map((c) => `• ${c}`),
                        '',
                        'Undo the rest? Your later changes stay as they are.',
                    ].join('\n'),
                    confirmLabel: 'Undo the rest',
                });
                if (!rest) return;
                await undo(true);
            }
            toast.success('Merge undone');
            announceLibraryTracksChanged();
            onMergeSuccess?.();
        } catch (e) {
            log('error', 'undo failed', e);
            toast.error(`Undo failed: ${errorText(e)}`);
            onMergeSuccess?.(); // a half undone merge shows its new state
        } finally {
            setMerging(false);
        }
    };

    if (merged) {
        return (
            <div className="h-full flex flex-col items-center justify-center gap-3 text-ok">
                <Check size={36} />
                <p className="text-[14px] font-semibold">Group merged</p>
                <p className="text-tiny text-ink-muted">Duplicates removed from library</p>
            </div>
        );
    }

    const meta = classMeta(group.match_class);
    const confidence = group.confidence ?? group.similarity;

    return (
        <div className="h-full flex flex-col gap-4">
            {cardMenu.node}
            {/* Header */}
            <div className="flex items-start justify-between gap-4">
                <div className="min-w-0">
                    <div className="flex items-center gap-2 mb-1">
                        <p className="text-[13px] font-semibold text-ink-primary">
                            {members.length} tracks
                        </p>
                        <ClassBadge kind={group.match_class} confidence={confidence} />
                    </div>
                    <p className="text-[11px] text-ink-secondary">
                        {meta.label} — confidence {formatPercent(confidence)}
                    </p>
                    <p className="text-[10px] text-ink-muted mt-0.5">{meta.hint}</p>
                </div>
                <button
                    onClick={handleAutoSelect}
                    className="text-[10px] text-amber2 hover:underline shrink-0"
                >
                    Auto (best quality)
                </button>
            </div>

            {/* Track cards — horizontal scroll */}
            <div className="flex gap-3 overflow-x-auto pb-2">
                {members.map((track, i) => {
                    const isMaster = track.path === masterPath;
                    const willRemove = !isMaster && removing.includes(track.path);
                    const trackMerged = isMerged(track.path);
                    return (
                        <TrackCard
                            key={track.path || i}
                            track={{
                                ...track,
                                play_count: plays[track.path] ?? track.play_count,
                            }}
                            isMaster={isMaster}
                            willRemove={willRemove}
                            live={live}
                            merged={trackMerged}
                            onSelect={() => chooseMaster(track.path)}
                            onToggleRemove={() => toggleRemove(track.path)}
                            onContextMenu={(e) =>
                                cardMenu.open(
                                    e,
                                    duplicateTrackMenuItems(
                                        track,
                                        { isMaster, willRemove, live, merged: trackMerged },
                                        {
                                            ...MENU_ACTIONS,
                                            keep: () => chooseMaster(track.path),
                                            toggleRemove: () => toggleRemove(track.path),
                                        }
                                    ),
                                    track.title || track.path?.split(/[\\/]/).pop()
                                )
                            }
                        />
                    );
                })}
            </div>

            {merges.map((m) => (
                <div
                    key={m.run_id}
                    className="p-3 rounded-mx-md border border-ok/30 bg-ok/5 flex items-start gap-3"
                    data-testid="duplicate-merged"
                >
                    <Check size={16} className="text-ok shrink-0 mt-0.5" />
                    <div className="min-w-0 flex-1 text-[11px] text-ink-secondary space-y-1">
                        <p className="text-[12px] font-semibold text-ink-primary">
                            Merged into {m.kept.title || m.kept.path?.split(/[\\/]/).pop()}
                        </p>
                        <p>{mergeSummary(m)}.</p>
                        <p className="text-ink-muted">
                            {m.interrupted
                                ? 'This merge stopped half way. Undo it to put the library back.'
                                : m.undoable
                                  ? 'The duplicates stay in the library, marked [Duplicate] in their comment. Delete them yourself in Rekordbox.'
                                  : 'Cannot be undone any more: a track of this merge is no longer in the library.'}
                        </p>
                    </div>
                    {m.undoable && (
                        <button
                            onClick={() => handleUndo(m)}
                            disabled={merging}
                            className="btn-secondary shrink-0 flex items-center gap-1.5 text-[11px] disabled:opacity-40"
                        >
                            {merging ? (
                                <Loader2 size={12} className="animate-spin" />
                            ) : (
                                <Undo2 size={12} />
                            )}
                            Undo merge
                        </button>
                    )}
                </div>
            ))}

            {(merges.length === 0 || removing.length + staying.length > 0) && (
                <>
                    {/* Options */}
                    <label className="flex items-center gap-2 cursor-pointer text-[12px] text-ink-secondary hover:text-ink-primary">
                        <input
                            type="checkbox"
                            checked={mergePlayCounts}
                            onChange={(e) => setMergePlayCounts(e.target.checked)}
                            className="accent-amber2 w-4 h-4"
                        />
                        Merge play counts into master track
                    </label>

                    {/* Merge button */}
                    <div className="mt-auto">
                        <div
                            className="text-[10px] text-ink-muted mb-2"
                            data-testid="duplicate-merge-summary"
                        >
                            Master:{' '}
                            <span className="font-mono text-ink-secondary">
                                {masterPath?.split(/[\\/]/).pop() || '—'}
                            </span>{' '}
                            — {removing.length} track(s) will be{' '}
                            {live
                                ? 'merged into it and stay in the library'
                                : 'removed from the library'}
                            {staying.length > 0 && (
                                <>
                                    , {staying.length} {live ? 'not merged' : 'stay'}
                                </>
                            )}
                            .
                            {possibleStaying > 0 && (
                                <>
                                    {' '}
                                    Possible matches are not copies: tick &quot;
                                    {live ? 'Merge' : 'Remove'}&quot; only after checking them.
                                </>
                            )}
                        </div>
                        <button
                            onClick={handleMerge}
                            disabled={merging || removing.length === 0 || !mode}
                            title={
                                !mode
                                    ? 'Waiting for the library'
                                    : removing.length === 0
                                      ? `Tick "${live ? 'Merge' : 'Remove'}" on the tracks to merge into the master`
                                      : undefined
                            }
                            className="w-full btn-primary flex items-center justify-center gap-2 py-2.5 disabled:opacity-40"
                        >
                            {merging ? (
                                <>
                                    <Loader2 size={14} className="animate-spin" /> Merging…
                                </>
                            ) : (
                                <>
                                    {live ? <GitMerge size={14} /> : <Trash2 size={14} />}{' '}
                                    {live
                                        ? 'Merge — Keep One, Mark the Rest'
                                        : 'Merge — Remove Duplicates'}
                                </>
                            )}
                        </button>
                    </div>
                </>
            )}
        </div>
    );
};

// ─────────────────────────────────────────────────────────────────────────────
//  ScanProgress — phase, counter, bar
// ─────────────────────────────────────────────────────────────────────────────

const ScanProgress = ({ progress }) => {
    const { phase, done = 0, total = 0, cached = 0, failed = 0 } = progress;
    // Only the fingerprint phase has a countable unit; the others pulse a full bar.
    const indeterminate = phase !== 'fingerprint' || !total;
    const width = indeterminate ? 100 : (done / total) * 100;
    return (
        <div
            className="px-6 py-2 border-b border-line-subtle bg-mx-shell shrink-0"
            data-testid="duplicate-scan-progress"
        >
            <div className="flex items-center justify-between text-tiny mb-1">
                <span className="text-ink-muted">{PHASE_LABELS[phase] || 'Scanning…'}</span>
                <span className="font-mono text-amber2">
                    {done} / {total || '?'}
                </span>
            </div>
            <div className="w-full h-1 bg-line-subtle rounded-full overflow-hidden">
                <div
                    className={`h-full rounded-full transition-all duration-300 ${
                        indeterminate ? 'bg-amber2/40 animate-pulse' : 'bg-amber2'
                    }`}
                    style={{ width: `${width}%` }}
                />
            </div>
            {(cached > 0 || failed > 0) && (
                <p className="text-[10px] text-ink-muted mt-1 font-mono">
                    {cached} from cache · {failed} unreadable
                </p>
            )}
        </div>
    );
};

/**
 * The last finished scan with its groups, or null. `latest` is the answer of
 * /api/duplicates/latest when the caller already has it.
 */
const loadLastResult = async (latest = null) => {
    try {
        const newest = latest ?? (await api.get('/api/duplicates/latest')).data?.data;
        if (newest?.status === 'done') return newest;
        const id = newest?.last_done_job_id;
        if (!id) return null;
        const res = await api.get('/api/duplicates/results', { params: { job_id: id } });
        return { ...res.data?.data, job_id: id };
    } catch (e) {
        log('warn', 'last scan result not loaded', e);
        return null;
    }
};

// ─────────────────────────────────────────────────────────────────────────────
//  Main view
// ─────────────────────────────────────────────────────────────────────────────

const DuplicateView = () => {
    const [scanning, setScanning] = useState(false);
    const [cancelling, setCancelling] = useState(false);
    const [jobId, setJobId] = useState(null);
    const [scanProgress, setScanProgress] = useState(null); // {phase, done, total, cached, failed}
    const [groups, setGroups] = useState(null); // null = not scanned
    const [finishedAt, setFinishedAt] = useState(null); // epoch s of the shown result
    const [scanError, setScanError] = useState(null);
    const [scanNote, setScanNote] = useState(null);
    const [classFilter, setClassFilter] = useState('all');
    const [selectedGroupIdx, setSelectedGroupIdx] = useState(0);
    const [library, setLibrary] = useState({ mode: null, merges: [] });
    // Kept apart from `groups`: new groups would reset the kept track and the ticks.
    const [plays, setPlays] = useState({});
    const menu = useContextMenu();
    const pollRef = useRef(null);
    // Bumped to orphan an in-flight poll (new scan, unmount): its answer is dropped.
    const pollGenRef = useRef(0);

    const stopPolling = useCallback(() => {
        pollGenRef.current += 1;
        if (pollRef.current) {
            clearTimeout(pollRef.current);
            pollRef.current = null;
        }
    }, []);

    /**
     * Apply one job snapshot; returns true once the job reached a final state.
     * `last`: the earlier result to show again when this job ended without one.
     */
    const applyJob = useCallback((data, { quiet = false, last = null } = {}) => {
        if (data.status === 'running') {
            setScanning(true);
            setScanProgress({
                phase: data.phase,
                done: data.done || 0,
                total: data.total || 0,
                cached: data.cached || 0,
                failed: data.failed || 0,
            });
            return false;
        }
        setScanning(false);
        setCancelling(false);
        setScanProgress(null);
        const shown = data.status === 'done' ? data : last;
        const g = shown?.groups || [];
        if (shown) {
            setGroups(g);
            setPlays({});
            setFinishedAt(shown.finished_time || null);
            setClassFilter('all');
            setSelectedGroupIdx(0);
            // Play counts are read again by the id of the result on screen.
            if (shown.job_id) setJobId(shown.job_id);
        }
        if (data.status === 'done') {
            log('info', `scan done: ${g.length} groups`);
            if (!quiet) {
                if (g.length === 0) toast.success('No duplicates found');
                else toast.success(`Found ${g.length} duplicate group(s)`);
            }
        } else if (data.status === 'cancelled') {
            setScanNote(scanEndNote(data, last));
            if (!quiet) toast('Duplicate scan cancelled');
        } else if (data.status === 'error') {
            setScanError(data.error || 'Scan error');
            setScanNote(scanEndNote(data, last));
            log('error', 'scan job errored', data.error);
        }
        return true;
    }, []);

    const pollJob = useCallback(
        (id) => {
            stopPolling();
            const gen = pollGenRef.current;
            let failures = 0;
            const tick = async () => {
                pollRef.current = null;
                let finished = false;
                try {
                    const res = await api.get('/api/duplicates/results', {
                        params: { job_id: id },
                    });
                    if (gen !== pollGenRef.current) return;
                    failures = 0;
                    const data = res.data?.data;
                    if (data) {
                        const noResult = data.status === 'cancelled' || data.status === 'error';
                        const last = noResult ? await loadLastResult() : null;
                        if (gen !== pollGenRef.current) return;
                        finished = applyJob(data, { last });
                    }
                } catch (e) {
                    if (gen !== pollGenRef.current) return;
                    failures += 1;
                    log('error', 'poll failed', e);
                    if (
                        e?.response?.status === 404 ||
                        failures >= DUPLICATE_SCAN_MAX_POLL_FAILURES
                    ) {
                        const last = await loadLastResult();
                        if (gen !== pollGenRef.current) return;
                        finished = applyJob(
                            {
                                status: 'error',
                                error: 'Lost the scan (the backend stopped answering or restarted). Start it again.',
                            },
                            { last }
                        );
                    }
                }
                if (!finished && gen === pollGenRef.current) {
                    pollRef.current = setTimeout(tick, DUPLICATE_SCAN_POLL_INTERVAL_MS);
                }
            };
            pollRef.current = setTimeout(tick, DUPLICATE_SCAN_POLL_INTERVAL_MS);
        },
        [applyJob, stopPolling]
    );

    // Re-attach on mount: a scan keeps running when the view is left.
    useEffect(() => {
        // A scan started before the answer is in, or an unmount, bumps this.
        const gen = pollGenRef.current;
        (async () => {
            try {
                const res = await api.get('/api/duplicates/latest');
                const data = res.data?.data;
                if (gen !== pollGenRef.current || !data) return;
                if (data.status === 'running') {
                    setJobId(data.job_id);
                    applyJob(data);
                    pollJob(data.job_id);
                } else {
                    const last = await loadLastResult(data);
                    if (gen !== pollGenRef.current || !last) return;
                    applyJob(data, { quiet: true, last });
                }
            } catch (e) {
                log('warn', 'latest scan lookup failed', e);
            }
        })();
        return stopPolling;
    }, [applyJob, pollJob, stopPolling]);

    // ── Scan ─────────────────────────────────────────────────────────────────
    const startScan = useCallback(async () => {
        stopPolling();
        const gen = pollGenRef.current;
        setScanError(null);
        setScanNote(null);
        setGroups(null);
        setFinishedAt(null);
        setJobId(null);
        setScanning(true);
        setScanProgress({ phase: 'library', done: 0, total: 0, cached: 0, failed: 0 });

        const fail = async (error) => {
            const last = await loadLastResult();
            if (gen === pollGenRef.current) applyJob({ status: 'error', error }, { last });
        };

        // Load track paths from library
        log('info', 'loading library tracks for scan');
        let trackPaths = [];
        try {
            const res = await fetchLibraryTracks();
            const list = res.data?.tracks ?? res.data?.data ?? res.data ?? [];
            trackPaths = (Array.isArray(list) ? list : [])
                .map((t) => t.Location || t.path || '')
                .filter(Boolean);
            log('info', `${trackPaths.length} track paths collected`);
        } catch (e) {
            log('error', 'failed to load tracks', e);
            await fail('Failed to load library tracks');
            return;
        }

        if (trackPaths.length === 0) {
            await fail('No tracks in library to scan');
            return;
        }

        // POST scan request
        setScanProgress((p) => ({ ...p, phase: 'queued' }));
        try {
            const res = await api.post('/api/duplicates/scan', { track_paths: trackPaths });
            if (res.data?.status !== 'ok')
                throw new Error(res.data?.message || 'Scan failed to start');
            const id = res.data.data?.job_id;
            setJobId(id);
            setScanProgress((p) => ({ ...p, total: res.data.data?.total || 0 }));
            log('info', 'scan started', { jobId: id, total: res.data.data?.total });
            pollJob(id);
        } catch (e) {
            if (e?.response?.status === 409) {
                // Another window started one: show that scan instead.
                try {
                    const latest = (await api.get('/api/duplicates/latest')).data?.data;
                    if (latest?.status === 'running') {
                        setJobId(latest.job_id);
                        applyJob(latest);
                        pollJob(latest.job_id);
                        toast('A duplicate scan is already running — showing its progress');
                        return;
                    }
                } catch (attachErr) {
                    log('error', 'attach to running scan failed', attachErr);
                }
            }
            log('error', 'scan request failed', e);
            await fail(e?.response?.data?.detail || e.message || 'Scan failed');
        }
    }, [applyJob, pollJob, stopPolling]);

    const cancelScan = useCallback(async () => {
        if (!jobId) return;
        setCancelling(true);
        try {
            const res = await api.post('/api/duplicates/cancel', { job_id: jobId });
            if (!res.data?.data?.cancelled) {
                log('warn', 'cancel: scan was no longer running', res.data?.data);
            }
        } catch (e) {
            log('error', 'cancel failed', e);
            toast.error(`Cancel failed: ${e?.response?.data?.detail || e.message}`);
            setCancelling(false);
        }
    }, [jobId]);

    // Library mode and, in a live library, the merges that can still be undone.
    const loadMerges = useCallback(async () => {
        try {
            const data = (await api.get('/api/duplicates/merges')).data?.data;
            setLibrary({ mode: data?.mode ?? null, merges: data?.merges ?? [] });
        } catch (e) {
            log('error', 'merge list failed', e);
            toast.error(`Could not read the merges: ${errorText(e)}`);
        }
    }, []);

    useEffect(() => {
        loadMerges();
    }, [loadMerges]);

    // A merge or an undo changes play counts: the cards show the library's, not the scan's.
    const refreshAfterMerge = useCallback(async () => {
        loadMerges();
        if (!jobId) return;
        try {
            const res = await api.get('/api/duplicates/results', { params: { job_id: jobId } });
            setPlays(playsByPath(res.data?.data?.groups));
        } catch (e) {
            log('error', 'play counts not refreshed', e);
        }
    }, [jobId, loadMerges]);

    const classCounts = useMemo(() => {
        const counts = { exact: 0, encode: 0, partial: 0 };
        for (const g of groups || []) {
            if (g.match_class in counts) counts[g.match_class] += 1;
        }
        return counts;
    }, [groups]);

    const visibleGroups = useMemo(
        () =>
            classFilter === 'all'
                ? groups || []
                : (groups || []).filter((g) => g.match_class === classFilter),
        [groups, classFilter]
    );

    const chooseFilter = (f) => {
        setClassFilter(f);
        setSelectedGroupIdx(0);
    };

    const selectedGroup = visibleGroups[selectedGroupIdx];
    const selectedMerges = useMemo(
        () => mergesOfGroup(selectedGroup, library.merges),
        [selectedGroup, library.merges]
    );

    // ── Render ───────────────────────────────────────────────────────────────
    return (
        <div
            className="h-full flex flex-col bg-mx-deepest"
            onContextMenu={(e) =>
                menu.open(
                    e,
                    duplicateViewMenuItems(
                        { scanning, cancelling, canCancel: Boolean(jobId) },
                        { scan: startScan, cancel: cancelScan }
                    )
                )
            }
        >
            {menu.node}
            {/* Toolbar */}
            <div className="flex items-center gap-3 px-6 py-4 border-b border-line-subtle shrink-0">
                <div
                    className="w-8 h-8 rounded-mx-md flex items-center justify-center"
                    style={{ background: 'var(--amber-bg)', color: 'var(--amber)' }}
                >
                    <Copy size={16} />
                </div>
                <div>
                    <h1 className="text-[14px] font-semibold text-ink-primary">Duplicate Finder</h1>
                    <p className="text-ink-muted text-tiny">
                        Exact copies, other encodes and trimmed edits, by audio fingerprint
                    </p>
                </div>

                {scanning ? (
                    <button
                        onClick={cancelScan}
                        disabled={!jobId || cancelling}
                        className="ml-auto btn-secondary flex items-center gap-2 py-2 px-4 disabled:opacity-40"
                    >
                        {cancelling ? (
                            <>
                                <Loader2 size={14} className="animate-spin" /> Cancelling…
                            </>
                        ) : (
                            <>
                                <X size={14} /> Cancel scan
                            </>
                        )}
                    </button>
                ) : (
                    <button
                        onClick={startScan}
                        className="ml-auto btn-primary flex items-center gap-2 py-2 px-4"
                    >
                        <RefreshCw size={14} /> Scan Library
                    </button>
                )}
            </div>

            {/* Progress bar */}
            {scanning && scanProgress && <ScanProgress progress={scanProgress} />}

            {/* Error */}
            {scanError && (
                <div className="mx-6 mt-4 flex items-start gap-2 text-bad text-[11px] bg-bad/5 border border-bad/20 rounded-mx-sm px-3 py-2">
                    <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                    {scanError}
                </div>
            )}

            {/* Cancelled note */}
            {!scanning && scanNote && (
                <div className="mx-6 mt-4 flex items-start gap-2 text-ink-secondary text-[11px] bg-mx-card border border-line-subtle rounded-mx-sm px-3 py-2">
                    <AlertTriangle size={13} className="mt-0.5 shrink-0 text-amber2" />
                    {scanNote}
                </div>
            )}

            {/* Empty state */}
            {!scanning && groups === null && !scanError && (
                <div className="flex-1 flex flex-col items-center justify-center gap-4 text-center p-8">
                    <div className="w-16 h-16 rounded-2xl bg-mx-card border border-line-subtle flex items-center justify-center">
                        <Copy size={28} className="text-ink-muted" strokeWidth={1.2} />
                    </div>
                    <div>
                        <p className="text-[14px] font-semibold text-ink-primary mb-1">
                            Find Duplicates
                        </p>
                        <p className="text-tiny text-ink-muted max-w-sm">
                            Fingerprints the audio of every track and finds exact copies, the same
                            recording in another format or bitrate, and possible trimmed copies or
                            edits. Fingerprints are cached, so the next scan only reads new or
                            changed files.
                        </p>
                    </div>
                    <button onClick={startScan} className="btn-primary flex items-center gap-2">
                        <Zap size={14} /> Start Scan
                    </button>
                </div>
            )}

            {/* No duplicates found */}
            {!scanning && groups !== null && groups.length === 0 && (
                <div className="flex-1 flex flex-col items-center justify-center gap-3 text-center p-8">
                    <Check size={36} className="text-ok" />
                    <p className="text-[14px] font-semibold text-ink-primary">
                        No duplicates found
                    </p>
                    <p className="text-tiny text-ink-muted">Your library looks clean.</p>
                </div>
            )}

            {/* Results — split panel */}
            {groups !== null && groups.length > 0 && (
                <div className="flex-1 flex min-h-0">
                    {/* Left: group list */}
                    <div className="w-72 shrink-0 border-r border-line-subtle overflow-y-auto">
                        <div className="px-4 py-3 border-b border-line-subtle space-y-2">
                            <div className="flex items-baseline justify-between">
                                <span className="text-[11px] font-semibold text-ink-primary">
                                    {groups.length} group{groups.length !== 1 ? 's' : ''}
                                </span>
                                {finishedAt && (
                                    <span className="text-[10px] text-ink-muted">
                                        {new Date(finishedAt * 1000).toLocaleString()}
                                    </span>
                                )}
                            </div>
                            <div className="flex flex-wrap gap-1" data-testid="duplicate-filters">
                                {['all', ...CLASS_FILTERS].map((f) => {
                                    const active = classFilter === f;
                                    const count = f === 'all' ? groups.length : classCounts[f];
                                    return (
                                        <button
                                            key={f}
                                            onClick={() => chooseFilter(f)}
                                            title={
                                                f === 'all' ? 'All groups' : MATCH_CLASSES[f].hint
                                            }
                                            className={`text-[10px] px-2 py-0.5 rounded-mx-xs border transition-colors ${
                                                active
                                                    ? 'border-amber2 text-amber2 bg-amber2/10'
                                                    : 'border-line-subtle text-ink-secondary hover:border-line-default'
                                            }`}
                                        >
                                            {f === 'all' ? 'All' : MATCH_CLASSES[f].short}{' '}
                                            <span className="font-mono">{count}</span>
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                        <div className="divide-y divide-line-subtle">
                            {visibleGroups.map((g, i) => {
                                const repTrack = g.duplicates?.[0];
                                const isActive = i === selectedGroupIdx;
                                return (
                                    <button
                                        key={g.master || i}
                                        onClick={() => setSelectedGroupIdx(i)}
                                        onContextMenu={(e) =>
                                            menu.open(
                                                e,
                                                duplicateGroupMenuItems(g, {
                                                    ...MENU_ACTIONS,
                                                    open: () => setSelectedGroupIdx(i),
                                                }),
                                                repTrack?.title
                                            )
                                        }
                                        className={`w-full text-left px-4 py-3 transition-colors ${
                                            isActive
                                                ? 'bg-amber2/5 border-l-2 border-amber2'
                                                : 'hover:bg-mx-hover'
                                        }`}
                                    >
                                        <div className="flex items-center justify-between mb-1">
                                            <ClassBadge
                                                kind={g.match_class}
                                                confidence={g.confidence ?? g.similarity}
                                            />
                                            {mergesOfGroup(g, library.merges).length > 0 ? (
                                                <span className="text-[10px] text-ok flex items-center gap-1">
                                                    <Check size={10} /> merged
                                                </span>
                                            ) : (
                                                <span className="text-[10px] text-ink-muted font-mono">
                                                    {(g.duplicates || []).length} tracks
                                                </span>
                                            )}
                                        </div>
                                        <p className="text-[12px] text-ink-primary truncate">
                                            {repTrack?.title ||
                                                repTrack?.path?.split(/[\\/]/).pop() ||
                                                '(unknown)'}
                                        </p>
                                        <p className="text-[10px] text-ink-muted truncate">
                                            {repTrack?.artist || ''}
                                        </p>
                                    </button>
                                );
                            })}
                        </div>
                    </div>

                    {/* Right: group detail */}
                    <div className="flex-1 overflow-y-auto p-6">
                        {selectedGroup && (
                            <GroupDetail
                                key={`${classFilter}-${selectedGroupIdx}`}
                                group={selectedGroup}
                                mode={library.mode}
                                merges={selectedMerges}
                                plays={plays}
                                onMergeSuccess={refreshAfterMerge}
                            />
                        )}
                    </div>
                </div>
            )}
        </div>
    );
};

export default DuplicateView;
