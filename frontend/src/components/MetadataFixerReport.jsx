/**
 * MetadataFixerReport — Utilities → Name Fixer.
 *
 * Read-only report of malformed artist/title metadata (`GET /api/metadata-fixer/scan`,
 * run on open — the scan writes nothing), grouped by rule, with CSV export. Findings
 * are ticked per track; "Apply selected" asks first, and more than
 * `review_gate_tracks` tracks need the "I reviewed N tracks" modal. Nothing is written
 * before that Apply click. History lists the fixer's runs; each can be reverted.
 *
 * Layout follows the other Utilities tools (DuplicateView): toolbar, rule list on the
 * left, findings on the right.
 */

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactDOM from 'react-dom';
import {
    AlertTriangle,
    ArrowRight,
    Check,
    Download,
    History,
    Loader2,
    RefreshCw,
    RotateCcw,
    Search,
    Wand2,
    X,
} from 'lucide-react';
import toast from 'react-hot-toast';

import { confirmModal } from './ConfirmModal';
import {
    applyFixes,
    errorMessage,
    fetchScanCsv,
    listRuns,
    revertRun,
    scanLibrary,
} from '../api/metadataFixer';
import { METADATA_FIXER_REVIEW_GATE_TRACKS } from '../config/constants';
import {
    NOTE_TEXT,
    RULE_LABELS,
    applySummary,
    csvFileName,
    defaultSelection,
    fieldChanges,
    groupByRule,
    groupState,
    needsReviewGate,
    revertSummary,
    ruleLabel,
    selectedItems,
    setKeys,
    trackCount,
} from './metadataFixer/fixerModel';

// ─────────────────────────────────────────────────────────────────────────────
//  "I reviewed N tracks" gate
// ─────────────────────────────────────────────────────────────────────────────

/**
 * Mass-apply confirmation. Apply stays disabled until the box is ticked; Enter does
 * nothing on purpose — this gate is meant to be read, not dismissed.
 */
const ReviewGateModal = ({ tracks, fixes, writeTags, onConfirm, onCancel }) => {
    const [reviewed, setReviewed] = useState(false);

    useEffect(() => {
        const onKey = (e) => {
            if (e.key === 'Escape') {
                e.stopPropagation();
                onCancel();
            }
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [onCancel]);

    return ReactDOM.createPortal(
        <div
            className="fixed inset-0 z-[300] flex items-center justify-center bg-black/60 backdrop-blur-sm"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onCancel();
            }}
            role="dialog"
            aria-modal="true"
            aria-label="Review gate"
        >
            <div className="bg-mx-shell border border-white/10 rounded-xl p-6 w-[30rem] max-w-[90vw] shadow-2xl">
                <div className="flex items-center justify-between mb-3">
                    <div className="flex items-center gap-2">
                        <AlertTriangle size={18} className="text-amber2" />
                        <h3 className="text-[15px] font-semibold text-ink-primary">
                            Change {tracks} tracks?
                        </h3>
                    </div>
                    <button
                        onClick={onCancel}
                        className="text-ink-secondary hover:text-ink-primary"
                        aria-label="Close"
                    >
                        <X size={18} />
                    </button>
                </div>
                <p className="text-[12px] text-ink-secondary leading-relaxed mb-4">
                    {fixes} fixes on {tracks} tracks will be written to the library
                    {writeTags
                        ? ' and into the audio files’ tags'
                        : ' (file tags stay as they are)'}
                    . Every change is journalled and can be reverted from History.
                </p>
                <label className="flex items-start gap-2 text-[12px] text-ink-primary cursor-pointer mb-5">
                    <input
                        type="checkbox"
                        className="mt-[2px] accent-amber2"
                        checked={reviewed}
                        onChange={(e) => setReviewed(e.target.checked)}
                        aria-label={`I reviewed all ${tracks} tracks`}
                    />
                    <span>I reviewed all {tracks} tracks</span>
                </label>
                <div className="flex justify-end gap-3">
                    <button onClick={onCancel} className="btn-ghost text-[12px]">
                        Cancel
                    </button>
                    <button
                        onClick={onConfirm}
                        disabled={!reviewed}
                        className="btn-primary flex items-center gap-2 text-[12px]"
                    >
                        <Check size={14} /> Apply {fixes} fixes
                    </button>
                </div>
            </div>
        </div>,
        document.body
    );
};

// ─────────────────────────────────────────────────────────────────────────────
//  One finding
// ─────────────────────────────────────────────────────────────────────────────

const FindingRow = ({ match, checked, onToggle }) => {
    const changes = fieldChanges(match);
    return (
        <label
            className={`flex items-start gap-3 px-4 py-2 border-b border-line-subtle text-[12px] ${
                match.applicable ? 'cursor-pointer hover:bg-mx-hover' : 'opacity-80'
            }`}
        >
            <input
                type="checkbox"
                className="mt-[3px] accent-amber2"
                checked={checked}
                disabled={!match.applicable}
                onChange={() => onToggle(match)}
                aria-label={`Fix ${match.title || match.track_id}`}
            />
            <div className="min-w-0 flex-1">
                <div className="flex items-baseline gap-2 min-w-0">
                    <span className="truncate text-ink-primary">{match.title || '(no title)'}</span>
                    <span className="truncate text-[11px] text-ink-muted">
                        {match.artist || '(no artist)'}
                    </span>
                </div>
                {changes.map((c) => (
                    <div
                        key={c.field}
                        className="flex items-center gap-2 mt-0.5 font-mono text-[11px] min-w-0"
                    >
                        <span className="w-10 shrink-0 text-ink-muted uppercase">{c.field}</span>
                        <span className="truncate text-bad/90 line-through decoration-bad/40">
                            {c.before || '—'}
                        </span>
                        {match.applicable && (
                            <>
                                <ArrowRight size={11} className="shrink-0 text-ink-muted" />
                                <span className="truncate text-ok">{c.after || '—'}</span>
                            </>
                        )}
                    </div>
                ))}
                {match.note && NOTE_TEXT[match.note] && (
                    <p className="mt-0.5 text-[10px] text-ink-muted">{NOTE_TEXT[match.note]}</p>
                )}
            </div>
        </label>
    );
};

// ─────────────────────────────────────────────────────────────────────────────
//  History
// ─────────────────────────────────────────────────────────────────────────────

const RunsPanel = ({ runs, busy, onRevert }) => (
    <div className="border-t border-line-subtle">
        <div className="px-4 py-2 flex items-center gap-2 text-[11px] font-semibold text-ink-primary">
            <History size={12} className="text-ink-muted" /> History
        </div>
        {runs.length === 0 ? (
            <p className="px-4 pb-3 text-[10px] text-ink-muted">No fixes applied yet.</p>
        ) : (
            <div className="max-h-56 overflow-y-auto">
                {runs.map((run) => (
                    <div
                        key={run.run_id}
                        className="px-4 py-2 border-t border-line-subtle flex items-center gap-2"
                    >
                        <div className="min-w-0 flex-1">
                            <p className="text-[11px] text-ink-primary">
                                {new Date(run.created_at).toLocaleString()}
                            </p>
                            <p className="text-[10px] text-ink-muted">
                                {run.changes} changes · {run.tracks} tracks · {run.status}
                                {run.pending &&
                                run.status !== 'completed' &&
                                run.status !== 'failed'
                                    ? ` · ${run.pending} left`
                                    : ''}
                            </p>
                        </div>
                        <button
                            onClick={() => onRevert(run)}
                            disabled={busy || run.pending === 0}
                            className="btn-ghost text-[10px] flex items-center gap-1 disabled:opacity-40"
                            title={run.pending === 0 ? 'Nothing left to revert' : 'Revert this run'}
                        >
                            <RotateCcw size={11} /> Revert
                        </button>
                    </div>
                ))}
            </div>
        )}
    </div>
);

// ─────────────────────────────────────────────────────────────────────────────
//  Main view
// ─────────────────────────────────────────────────────────────────────────────

const ALL_RULES = 'all';

const saveBlob = (blob, name) => {
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 0);
};

const MetadataFixerReport = () => {
    const [report, setReport] = useState(null);
    const [loading, setLoading] = useState(false);
    const [scanError, setScanError] = useState(null);
    const [selected, setSelected] = useState(() => new Set());
    const [activeRule, setActiveRule] = useState(ALL_RULES);
    const [query, setQuery] = useState('');
    const [runs, setRuns] = useState([]);
    const [busy, setBusy] = useState(null); // {kind, done, total}
    const [gate, setGate] = useState(null); // {items, tracks}
    const [lastResult, setLastResult] = useState('');
    const mounted = useRef(true);

    useEffect(() => {
        mounted.current = true;
        return () => {
            mounted.current = false;
        };
    }, []);

    const loadRuns = useCallback(async () => {
        try {
            const list = await listRuns();
            if (mounted.current) setRuns(list);
        } catch (e) {
            console.error('[MetadataFixer] runs failed', e);
        }
    }, []);

    const scan = useCallback(async () => {
        setLoading(true);
        setScanError(null);
        try {
            const data = await scanLibrary();
            if (!mounted.current) return;
            setReport(data);
            setSelected(defaultSelection(data.matches ?? []));
        } catch (e) {
            console.error('[MetadataFixer] scan failed', e);
            if (mounted.current) setScanError(errorMessage(e, 'Scan failed'));
        } finally {
            if (mounted.current) setLoading(false);
        }
    }, []);

    useEffect(() => {
        scan();
        loadRuns();
    }, [scan, loadRuns]);

    const groups = useMemo(() => groupByRule(report), [report]);
    const matches = useMemo(() => report?.matches ?? [], [report]);

    const visible = useMemo(() => {
        const q = query.trim().toLowerCase();
        return matches.filter(
            (m) =>
                (activeRule === ALL_RULES || m.rule_id === activeRule) &&
                (!q || `${m.title}\n${m.artist}`.toLowerCase().includes(q))
        );
    }, [matches, activeRule, query]);

    const visibleGroups = useMemo(
        () =>
            groups
                .map((g) => ({ ...g, rows: visible.filter((m) => m.rule_id === g.rule_id) }))
                .filter((g) => g.rows.length),
        [groups, visible]
    );

    const items = useMemo(() => selectedItems(matches, selected), [matches, selected]);
    const selectedTracks = trackCount(items);
    const reviewGate = report?.review_gate_tracks ?? METADATA_FIXER_REVIEW_GATE_TRACKS;
    const applicableCount = matches.filter((m) => m.applicable).length;

    const toggle = useCallback((match) => {
        setSelected((prev) => {
            const next = new Set(prev);
            if (next.has(match.key)) next.delete(match.key);
            else next.add(match.key);
            return next;
        });
    }, []);

    const runApply = async (applyItems, tracks, reviewed) => {
        setBusy({ kind: 'apply', done: 0, total: applyItems.length });
        try {
            const { start, result } = await applyFixes(applyItems, reviewed, {
                onProgress: (job) =>
                    mounted.current && setBusy({ kind: 'apply', done: job.done, total: job.total }),
                isCancelled: () => !mounted.current,
            });
            if (!result || !mounted.current) return;
            const line = applySummary(start, result);
            setLastResult(line);
            toast.success(line);
            await Promise.all([scan(), loadRuns()]);
        } catch (e) {
            console.error('[MetadataFixer] apply failed', e);
            toast.error(errorMessage(e, 'Apply failed'));
        } finally {
            if (mounted.current) setBusy(null);
        }
    };

    const onApplyClick = async () => {
        if (!items.length || busy) return;
        if (needsReviewGate(selectedTracks, reviewGate)) {
            setGate({ items, tracks: selectedTracks });
            return;
        }
        const ok = await confirmModal({
            title: 'Apply fixes?',
            message:
                `${items.length} fix${items.length === 1 ? '' : 'es'} on ${selectedTracks} ` +
                `track${selectedTracks === 1 ? '' : 's'} will be written to the library` +
                (report?.write_tags
                    ? ' and into the audio files’ tags.'
                    : '. File tags stay as they are.') +
                '\nEvery change is journalled and can be reverted from History.',
            confirmLabel: 'Apply',
        });
        if (ok) await runApply(items, selectedTracks, undefined);
    };

    const onGateConfirm = async () => {
        const pending = gate;
        setGate(null);
        if (pending) await runApply(pending.items, pending.tracks, pending.tracks);
    };

    const onRevert = async (run) => {
        if (busy) return;
        const ok = await confirmModal({
            title: 'Revert this run?',
            message:
                `${run.pending} change${run.pending === 1 ? '' : 's'} on ${run.tracks} ` +
                'tracks go back to the values they had before. A field edited since then is ' +
                'left as it is.',
            confirmLabel: 'Revert',
        });
        if (!ok) return;
        setBusy({ kind: 'revert', done: 0, total: run.pending });
        try {
            const { result } = await revertRun(run.run_id, {
                onProgress: (job) =>
                    mounted.current &&
                    setBusy({ kind: 'revert', done: job.done, total: job.total }),
                isCancelled: () => !mounted.current,
            });
            if (!result || !mounted.current) return;
            const line = revertSummary(result);
            setLastResult(line);
            toast.success(line);
            await Promise.all([scan(), loadRuns()]);
        } catch (e) {
            console.error('[MetadataFixer] revert failed', e);
            toast.error(errorMessage(e, 'Revert failed'));
        } finally {
            if (mounted.current) setBusy(null);
        }
    };

    const onExportCsv = async () => {
        try {
            saveBlob(await fetchScanCsv(), csvFileName());
        } catch (e) {
            console.error('[MetadataFixer] csv export failed', e);
            toast.error(errorMessage(e, 'CSV export failed'));
        }
    };

    const ruleButton = (id, label, count, hint) => {
        const active = activeRule === id;
        return (
            <button
                key={id}
                onClick={() => setActiveRule(id)}
                title={hint}
                className={`w-full text-left px-4 py-2 flex items-center justify-between gap-2 text-[12px] transition-colors ${
                    active
                        ? 'bg-amber2/5 border-l-2 border-amber2 text-ink-primary'
                        : 'text-ink-secondary hover:bg-mx-hover'
                }`}
            >
                <span className="truncate">{label}</span>
                <span className="font-mono text-[10px] text-ink-muted">{count}</span>
            </button>
        );
    };

    return (
        <div className="h-full flex flex-col bg-mx-deepest">
            {/* Toolbar */}
            <div className="flex items-center gap-3 px-6 py-4 border-b border-line-subtle shrink-0">
                <div
                    className="w-8 h-8 rounded-mx-md flex items-center justify-center"
                    style={{ background: 'var(--amber-bg)', color: 'var(--amber)' }}
                >
                    <Wand2 size={16} />
                </div>
                <div className="min-w-0">
                    <h1 className="text-[14px] font-semibold text-ink-primary">Name Fixer</h1>
                    <p className="text-ink-muted text-tiny truncate">
                        {report
                            ? `${report.tracks_scanned} tracks scanned · ${matches.length} findings on ` +
                              `${report.tracks_with_matches} tracks · file tags ` +
                              (report.write_tags ? 'updated too' : 'left alone (Settings)')
                            : 'Artist / title clean-up'}
                    </p>
                </div>
                <div className="ml-auto flex items-center gap-2">
                    <button
                        onClick={scan}
                        disabled={loading || !!busy}
                        className="btn-secondary flex items-center gap-2 py-1.5 text-[12px] disabled:opacity-40"
                    >
                        {loading ? (
                            <Loader2 size={13} className="animate-spin" />
                        ) : (
                            <RefreshCw size={13} />
                        )}
                        Rescan
                    </button>
                    <button
                        onClick={onExportCsv}
                        disabled={!report || loading}
                        className="btn-secondary flex items-center gap-2 py-1.5 text-[12px] disabled:opacity-40"
                    >
                        <Download size={13} /> Export CSV
                    </button>
                    <button
                        onClick={onApplyClick}
                        disabled={!items.length || !!busy || loading}
                        className="btn-primary flex items-center gap-2 py-1.5 text-[12px]"
                    >
                        {busy?.kind === 'apply' ? (
                            <Loader2 size={13} className="animate-spin" />
                        ) : (
                            <Check size={13} />
                        )}
                        Apply selected ({items.length})
                    </button>
                </div>
            </div>

            {/* Job progress */}
            {busy && (
                <div className="px-6 py-2 border-b border-line-subtle bg-mx-shell shrink-0">
                    <div className="flex items-center justify-between text-tiny mb-1">
                        <span className="text-ink-muted">
                            {busy.kind === 'apply' ? 'Writing fixes…' : 'Reverting…'}
                        </span>
                        <span className="font-mono text-amber2">
                            {busy.done} / {busy.total}
                        </span>
                    </div>
                    <div className="w-full h-1 bg-line-subtle rounded-full overflow-hidden">
                        <div
                            className="h-full bg-amber2 rounded-full transition-all duration-300"
                            style={{
                                width: busy.total ? `${(busy.done / busy.total) * 100}%` : '0%',
                            }}
                        />
                    </div>
                </div>
            )}

            {scanError && (
                <div className="mx-6 mt-4 flex items-start gap-2 text-bad text-[11px] bg-bad/5 border border-bad/20 rounded-mx-sm px-3 py-2">
                    <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                    {scanError}
                </div>
            )}

            <div className="flex-1 flex min-h-0">
                {/* Left: rules + history */}
                <div className="w-64 shrink-0 border-r border-line-subtle flex flex-col min-h-0">
                    <div className="flex-1 overflow-y-auto">
                        {ruleButton(ALL_RULES, 'All findings', matches.length, '')}
                        {(report?.rules ?? []).map((r) =>
                            ruleButton(
                                r.rule_id,
                                ruleLabel(r.rule_id),
                                r.count,
                                RULE_LABELS[r.rule_id]?.hint ?? ''
                            )
                        )}
                    </div>
                    <RunsPanel runs={runs} busy={!!busy} onRevert={onRevert} />
                </div>

                {/* Right: findings */}
                <div className="flex-1 flex flex-col min-w-0">
                    <div className="px-4 py-2 border-b border-line-subtle flex items-center gap-3 shrink-0">
                        <div className="relative w-64">
                            <Search
                                size={13}
                                className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted"
                            />
                            <input
                                className="input-glass w-full pl-8 py-1.5 text-tiny"
                                placeholder="Filter by title or artist…"
                                value={query}
                                onChange={(e) => setQuery(e.target.value)}
                            />
                        </div>
                        <span className="text-[11px] text-ink-muted">
                            {items.length} of {applicableCount} fixable ticked · {selectedTracks}{' '}
                            tracks
                        </span>
                        {lastResult && (
                            <span
                                className="ml-auto text-[11px] text-ok truncate"
                                title={lastResult}
                            >
                                {lastResult}
                            </span>
                        )}
                    </div>
                    <div className="flex-1 overflow-y-auto">
                        {loading && !report && (
                            <div className="h-full flex items-center justify-center">
                                <Loader2 className="animate-spin text-amber2" size={22} />
                            </div>
                        )}
                        {report && matches.length === 0 && (
                            <div className="h-full flex flex-col items-center justify-center gap-2 text-center">
                                <Check size={32} className="text-ok" />
                                <p className="text-[13px] font-semibold text-ink-primary">
                                    No malformed names found
                                </p>
                                <p className="text-tiny text-ink-muted">
                                    {report.tracks_scanned} tracks scanned.
                                </p>
                            </div>
                        )}
                        {visibleGroups.map((g) => {
                            const state = groupState(g.rows, selected);
                            const pickable = g.rows.some((m) => m.applicable);
                            return (
                                <section key={g.rule_id}>
                                    <div className="sticky top-0 z-10 bg-mx-shell px-4 py-1.5 border-b border-line-subtle flex items-center gap-3">
                                        <input
                                            type="checkbox"
                                            className="accent-amber2"
                                            disabled={!pickable}
                                            checked={state === 'all'}
                                            ref={(el) => {
                                                if (el) el.indeterminate = state === 'some';
                                            }}
                                            onChange={() =>
                                                setSelected((prev) =>
                                                    setKeys(prev, g.rows, state !== 'all')
                                                )
                                            }
                                            aria-label={`Select all: ${g.label}`}
                                        />
                                        <span className="text-[11px] font-semibold text-ink-primary">
                                            {g.label}
                                        </span>
                                        <span className="text-[10px] text-ink-muted">
                                            {g.rows.length} · {RULE_LABELS[g.rule_id]?.hint}
                                        </span>
                                        {!g.active && (
                                            <span className="ml-auto text-[10px] text-amber2">
                                                shown only
                                            </span>
                                        )}
                                    </div>
                                    {g.rows.map((m) => (
                                        <FindingRow
                                            key={m.key}
                                            match={m}
                                            checked={selected.has(m.key)}
                                            onToggle={toggle}
                                        />
                                    ))}
                                </section>
                            );
                        })}
                    </div>
                </div>
            </div>

            {gate && (
                <ReviewGateModal
                    tracks={gate.tracks}
                    fixes={gate.items.length}
                    writeTags={!!report?.write_tags}
                    onConfirm={onGateConfirm}
                    onCancel={() => setGate(null)}
                />
            )}
        </div>
    );
};

export default MetadataFixerReport;
