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
 *
 * Design: Melodex tokens (mx-*, ink-*, amber2, bad/ok).
 */

import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { Copy, Check, AlertTriangle, Loader2, Trash2, Zap, RefreshCw, X } from 'lucide-react';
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
    mergeConfirmText,
} from '../utils/duplicateMaster';
import {
    DUPLICATE_MERGE_CONFIRM_MAX_ROWS,
    DUPLICATE_SCAN_MAX_POLL_FAILURES,
    DUPLICATE_SCAN_POLL_INTERVAL_MS,
} from '../config/constants';

const log = (level, msg, data) => console[level]?.(`[DuplicateView] ${msg}`, data ?? '');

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
const TrackCard = ({ track, isMaster, willRemove, onSelect, onToggleRemove, onContextMenu }) => {
    const offset = offsetText(track.offset_s);
    return (
        <div
            className={`flex-shrink-0 w-56 p-3 rounded-mx-md border transition-all cursor-pointer ${
                isMaster
                    ? 'bg-amber2/5 border-amber2/40'
                    : willRemove
                      ? 'bg-bad/5 border-bad/30'
                      : 'bg-mx-card border-line-subtle hover:border-line-default'
            }`}
            onClick={onSelect}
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
                ) : (
                    <label
                        className={`flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wider cursor-pointer ${
                            willRemove ? 'text-bad' : 'text-ink-muted'
                        }`}
                        onClick={(e) => e.stopPropagation()}
                        title={
                            willRemove
                                ? 'Merge removes this track from the library'
                                : 'Stays in the library. Tick to remove it on merge.'
                        }
                    >
                        <input
                            type="checkbox"
                            checked={willRemove}
                            onChange={onToggleRemove}
                            className="accent-bad w-3 h-3"
                            data-testid="duplicate-remove-tick"
                        />
                        {willRemove ? 'Remove' : 'Stays'}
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
 *   onMergeSuccess  — called when merge completes successfully
 */
const GroupDetail = ({ group, onMergeSuccess }) => {
    const [masterPath, setMasterPath] = useState(() => autoMasterPath(group));
    const [removePaths, setRemovePaths] = useState(() =>
        defaultRemovePaths(group, autoMasterPath(group))
    );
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
        chooseMaster(autoMasterPath(group));
        setMerged(false);
    }, [group, chooseMaster]);

    const handleAutoSelect = () => chooseMaster(autoMasterPath(group));

    const toggleRemove = (path) =>
        setRemovePaths((prev) =>
            prev.includes(path) ? prev.filter((p) => p !== path) : [...prev, path]
        );

    const members = group.duplicates || [];
    const removing = removePaths.filter((p) => p !== masterPath);
    const staying = members.filter((t) => t.path !== masterPath && !removing.includes(t.path));
    const possibleStaying = staying.filter((t) => !isCopyMember(t)).length;

    const handleMerge = async () => {
        if (removing.length === 0) {
            toast.error('Nothing to remove — tick "Remove" on the tracks to merge');
            return;
        }
        const ok = await confirmModal({
            ...mergeConfirmText(group, masterPath, removing, {
                maxRows: DUPLICATE_MERGE_CONFIRM_MAX_ROWS,
            }),
            confirmLabel: `Remove ${removing.length}`,
            danger: true,
        });
        if (!ok) return;

        setMerging(true);
        log('info', 'merging', { masterPath, removing, mergePlayCounts });
        try {
            const res = await api.post('/api/duplicates/merge', {
                keep_path: masterPath,
                remove_paths: removing,
                merge_play_counts: mergePlayCounts,
            });
            if (res.data?.status !== 'ok') throw new Error(res.data?.message || 'Merge failed');

            const result = res.data.data;
            toast.success(`Merged — ${result.removed} duplicate(s) removed from library`);
            setMerged(true);
            onMergeSuccess?.();
            log('info', 'merge success', result);
        } catch (e) {
            log('error', 'merge failed', e);
            const msg = e?.response?.data?.detail || e.message || 'Unknown error';
            toast.error(`Merge failed: ${msg}`);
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
                    return (
                        <TrackCard
                            key={track.path || i}
                            track={track}
                            isMaster={isMaster}
                            willRemove={willRemove}
                            onSelect={() => chooseMaster(track.path)}
                            onToggleRemove={() => toggleRemove(track.path)}
                            onContextMenu={(e) =>
                                cardMenu.open(
                                    e,
                                    duplicateTrackMenuItems(
                                        track,
                                        { isMaster, willRemove },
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
                    — {removing.length} track(s) will be removed from the library
                    {staying.length > 0 && <>, {staying.length} stay</>}.
                    {possibleStaying > 0 && (
                        <>
                            {' '}
                            Possible matches are not copies: tick &quot;Remove&quot; only after
                            checking them.
                        </>
                    )}
                </div>
                <button
                    onClick={handleMerge}
                    disabled={merging || removing.length === 0}
                    title={
                        removing.length === 0
                            ? 'Tick "Remove" on the tracks to merge into the master'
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
                            <Trash2 size={14} /> Merge — Remove Duplicates
                        </>
                    )}
                </button>
            </div>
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

    /** Apply one job snapshot; returns true once the job reached a final state. */
    const applyJob = useCallback((data, { quiet = false } = {}) => {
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
        if (data.status === 'done') {
            const g = data.groups || [];
            setGroups(g);
            setFinishedAt(data.finished_time || null);
            setClassFilter('all');
            setSelectedGroupIdx(0);
            log('info', `scan done: ${g.length} groups`);
            if (!quiet) {
                if (g.length === 0) toast.success('No duplicates found');
                else toast.success(`Found ${g.length} duplicate group(s)`);
            }
        } else if (data.status === 'cancelled') {
            setScanNote(
                `Scan cancelled after ${data.done ?? 0} of ${data.total ?? 0} files. ` +
                    'Finished fingerprints are cached, so the next scan continues from there.'
            );
            if (!quiet) toast('Duplicate scan cancelled');
        } else if (data.status === 'error') {
            setScanError(data.error || 'Scan error');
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
                    if (data) finished = applyJob(data);
                } catch (e) {
                    if (gen !== pollGenRef.current) return;
                    failures += 1;
                    log('error', 'poll failed', e);
                    if (
                        e?.response?.status === 404 ||
                        failures >= DUPLICATE_SCAN_MAX_POLL_FAILURES
                    ) {
                        finished = true;
                        setScanning(false);
                        setCancelling(false);
                        setScanProgress(null);
                        setScanError(
                            'Lost the scan (the backend stopped answering or restarted). Start it again.'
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
        let gone = false;
        (async () => {
            try {
                const res = await api.get('/api/duplicates/latest');
                const data = res.data?.data;
                if (gone || !data) return;
                if (data.status === 'running') {
                    setJobId(data.job_id);
                    applyJob(data);
                    pollJob(data.job_id);
                } else if (data.status === 'done') {
                    setJobId(data.job_id);
                    applyJob(data, { quiet: true });
                }
            } catch (e) {
                log('warn', 'latest scan lookup failed', e);
            }
        })();
        return () => {
            gone = true;
            stopPolling();
        };
    }, [applyJob, pollJob, stopPolling]);

    // ── Scan ─────────────────────────────────────────────────────────────────
    const startScan = useCallback(async () => {
        setScanError(null);
        setScanNote(null);
        setGroups(null);
        setFinishedAt(null);
        setJobId(null);
        setScanning(true);
        setScanProgress({ phase: 'library', done: 0, total: 0, cached: 0, failed: 0 });

        const fail = (msg) => {
            setScanError(msg);
            setScanning(false);
            setScanProgress(null);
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
            fail('Failed to load library tracks');
            return;
        }

        if (trackPaths.length === 0) {
            fail('No tracks in library to scan');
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
            fail(e?.response?.data?.detail || e.message || 'Scan failed');
        }
    }, [applyJob, pollJob]);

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

    const handleMergeSuccess = useCallback(() => {
        // Refresh after merge — re-run scan or just update local state
        setGroups((prev) => {
            if (!prev) return prev;
            // Keep the group in the list but it will show "merged" state
            return [...prev];
        });
    }, []);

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
                                            <span className="text-[10px] text-ink-muted font-mono">
                                                {(g.duplicates || []).length} tracks
                                            </span>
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
                                onMergeSuccess={handleMergeSuccess}
                            />
                        )}
                    </div>
                </div>
            )}
        </div>
    );
};

export default DuplicateView;
