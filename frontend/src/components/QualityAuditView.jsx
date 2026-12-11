/**
 * QualityAuditView — Utilities → "Quality A-D" (feature quality-tiers-audit).
 *
 * One honest tier per file track: the worse of the paper rating (format, bitrate,
 * the lossy original the converter left beside it) and the measured spectrum.
 * Tier cards + flag chips filter the list; a row opens the detail panel with the
 * spectrogram and the per-track override. The "Re-format plan" tab lists every
 * C/D track with the suggested action — a list only, nothing is swapped here.
 *
 * Backend: app/quality_audit/routes.py. The scan only reads audio files; its
 * results live in the audit's own store, never in Rekordbox's master.db.
 */

import { useCallback, useDeferredValue, useEffect, useRef, useState } from 'react';
import {
    AlertTriangle,
    BadgeCheck,
    Image as ImageIcon,
    ListChecks,
    Loader2,
    Music,
    RotateCcw,
    ScanLine,
    Search,
    Square,
    X,
} from 'lucide-react';
import { useToast } from './ToastContext';
import {
    fetchQualityPlan,
    fetchQualityRows,
    fetchQualityStatus,
    fetchQualityTrack,
    fetchSpectrogramBlob,
    setQualityOverride,
    startQualityScan,
    stopQualityScan,
} from '../api/quality';
import {
    QUALITY_PAGE_SIZE,
    QUALITY_REPORT_REFRESH_MS,
    QUALITY_SPECTROGRAM_TIMEOUT_MS,
    QUALITY_STATUS_POLL_MS,
} from '../config/constants';

const TIERS = ['A', 'B', 'C', 'D'];

const TIER_META = {
    A: {
        label: 'Lossless',
        de: 'Verlustfrei',
        text: 'text-emerald-400',
        bg: 'bg-emerald-400/10',
        ring: 'ring-emerald-400/60',
    },
    B: {
        label: 'Club-ready',
        de: 'Club-tauglich',
        text: 'text-sky-400',
        bg: 'bg-sky-400/10',
        ring: 'ring-sky-400/60',
    },
    C: {
        label: 'Emergency only',
        de: 'Notspielbar',
        text: 'text-amber-400',
        bg: 'bg-amber-400/10',
        ring: 'ring-amber-400/60',
    },
    D: {
        label: 'Unplayable',
        de: 'Unspielbar',
        text: 'text-rose-400',
        bg: 'bg-rose-400/10',
        ring: 'ring-rose-400/60',
    },
};

const FLAG_META = {
    converted: { label: 'Converted', tip: 'Lossless container holding lossy audio' },
    inflated: { label: 'Inflated', tip: 'The format claims more than the spectrum carries' },
    check: { label: 'Check', tip: 'Borderline or unusual - look at the spectrogram' },
    upsampled: { label: 'Upsampled', tip: 'Hi-res sample rate carrying 44.1/48 kHz content' },
    clipped: { label: 'Clipped', tip: 'Runs of full-scale samples' },
    defect: { label: 'Defect', tip: 'Missing, undecodable, truncated, mono or < 44.1 kHz' },
    override: { label: 'Override', tip: 'Tier set by you' },
};

const ACTION_META = {
    upgrade: { label: 'Upgrade source', cls: 'text-amber2 bg-amber2/10' },
    keep: { label: 'Keep', cls: 'text-ink-secondary bg-mx-input' },
};

const kHz = (hz) => (hz ? `${(hz / 1000).toFixed(1)} kHz` : '—');

const formatOf = (r) => {
    const codec = r.codec || (r.ext || '').replace('.', '') || '?';
    const kbps = r.kbps ? ` ${r.kbps}k` : '';
    return `${codec}${kbps}`;
};

const TierBadge = ({ tier, size = 'sm' }) => {
    if (!tier) return <span className="text-ink-placeholder font-mono text-[11px]">—</span>;
    const m = TIER_META[tier];
    const dim = size === 'lg' ? 'w-10 h-10 text-[20px]' : 'w-6 h-6 text-[12px]';
    return (
        <span
            className={`inline-flex items-center justify-center rounded-mx-sm font-mono font-bold ${dim} ${m.text} ${m.bg}`}
            title={`${tier} · ${m.label} (${m.de})`}
        >
            {tier}
        </span>
    );
};

const FlagChip = ({ flag, count, active, onClick }) => (
    <button
        type="button"
        onClick={onClick}
        title={FLAG_META[flag]?.tip}
        className={`px-2 py-1 rounded-mx-sm border text-[11px] font-medium transition-colors ${
            active
                ? 'border-amber2 bg-amber2/15 text-amber2'
                : 'border-line-subtle bg-mx-input text-ink-secondary hover:text-ink-primary'
        }`}
    >
        {FLAG_META[flag]?.label || flag}
        {count !== undefined && <span className="ml-1.5 font-mono text-ink-muted">{count}</span>}
    </button>
);

const QualityAuditView = ({ libraryStatus }) => {
    const toast = useToast();
    const [report, setReport] = useState(null);
    const [status, setStatus] = useState(null);
    const [tier, setTier] = useState(null);
    const [flag, setFlag] = useState(null);
    const [tab, setTab] = useState('tracks');
    const [plan, setPlan] = useState(null);
    const [search, setSearch] = useState('');
    const deferredSearch = useDeferredValue(search);
    const [limit, setLimit] = useState(QUALITY_PAGE_SIZE);
    const [loading, setLoading] = useState(false);
    const [selected, setSelected] = useState(null);
    const loaded = !!libraryStatus?.loaded;
    const running = status?.state === 'running' || status?.state === 'stopping';
    const prevRunning = useRef(false);
    const loadSeq = useRef(0);

    // `limit` rows of the filtered list, fetched page by page (one request is capped at
    // QUALITY_PAGE_MAX). Only the newest load may set the view: a long list takes
    // several requests, and a filter change or the scan refresh can overtake one.
    const load = useCallback(async () => {
        const seq = ++loadSeq.current;
        setLoading(true);
        try {
            const params = {};
            if (tier) params.tier = tier;
            if (flag) params.flag = flag;
            if (deferredSearch) params.q = deferredSearch;
            const data = await fetchQualityRows(params, limit);
            if (seq !== loadSeq.current) return;
            setReport(data);
            setStatus(data.scan);
        } catch (err) {
            if (seq !== loadSeq.current) return;
            console.error('[QualityAudit] report failed', err);
            toast.error('Could not load the quality report');
        } finally {
            if (seq === loadSeq.current) setLoading(false);
        }
    }, [tier, flag, deferredSearch, limit, toast]);

    useEffect(() => {
        if (loaded) load();
    }, [loaded, load]);

    useEffect(() => {
        setLimit(QUALITY_PAGE_SIZE);
    }, [tier, flag, deferredSearch]);

    useEffect(() => {
        if (tab !== 'plan' || !loaded) return;
        fetchQualityPlan()
            .then(setPlan)
            .catch((err) => {
                console.error('[QualityAudit] plan failed', err);
                toast.error('Could not load the re-format plan');
            });
    }, [tab, loaded, report?.summary?.measured, toast]);

    // While a scan runs: poll its status, refresh the counts now and then, and
    // reload once more when it ends.
    useEffect(() => {
        if (!running) return undefined;
        const poll = setInterval(() => {
            fetchQualityStatus()
                .then(setStatus)
                .catch((err) => console.error('[QualityAudit] status failed', err));
        }, QUALITY_STATUS_POLL_MS);
        const refresh = setInterval(load, QUALITY_REPORT_REFRESH_MS);
        return () => {
            clearInterval(poll);
            clearInterval(refresh);
        };
    }, [running, load]);

    useEffect(() => {
        if (prevRunning.current && !running) load();
        prevRunning.current = running;
    }, [running, load]);

    const scan = async (body = {}) => {
        try {
            const s = await startQualityScan(body);
            setStatus(s);
            if (!s.total) toast.success('Nothing left to measure');
        } catch (err) {
            console.error('[QualityAudit] scan start failed', err);
            toast.error(
                err?.response?.status === 409 ? 'A scan is already running' : 'Scan failed to start'
            );
        }
    };

    const stop = async () => {
        try {
            setStatus(await stopQualityScan());
        } catch (err) {
            console.error('[QualityAudit] stop failed', err);
            toast.error('Could not stop the scan');
        }
    };

    if (!loaded) {
        return (
            <div className="h-full flex items-center justify-center text-ink-muted">
                <div className="text-center">
                    <BadgeCheck size={48} className="mx-auto mb-3 opacity-30" />
                    <p className="text-[13px] font-medium">Load a library to audit its quality</p>
                </div>
            </div>
        );
    }

    const s = report?.summary;
    const rows = report?.rows || [];

    return (
        <div className="h-full flex bg-mx-deepest animate-fade-in">
            <div className="flex-1 min-w-0 flex flex-col p-6">
                {/* Header */}
                <div className="flex items-center justify-between mb-4 gap-4">
                    <div className="flex items-center gap-2.5">
                        <div className="p-2 bg-amber2/10 rounded-mx-md border border-amber2-dim">
                            <BadgeCheck size={18} className="text-amber2" />
                        </div>
                        <div>
                            <h1 className="text-[18px] font-semibold tracking-tight">
                                Quality A-D
                            </h1>
                            <span className="font-mono text-tiny text-amber2">
                                {s ? `${s.measured} / ${s.files} measured` : '…'}
                                {s?.stale ? ` · ${s.stale} changed` : ''}
                            </span>
                        </div>
                    </div>
                    <ScanControls status={status} summary={s} onScan={scan} onStop={stop} />
                </div>

                {status?.rekordbox_running && (
                    <div className="mb-3 px-3 py-2 bg-amber2/5 border border-amber2/20 rounded-mx-sm flex items-center gap-2 text-tiny text-ink-secondary">
                        <AlertTriangle size={13} className="text-amber2 shrink-0" />
                        Rekordbox is open: files it holds may fail to open. Close it and use “Retry
                        unreadable”.
                    </div>
                )}

                {/* Tier cards + paper/spectrum matrix */}
                <div className="grid grid-cols-[repeat(4,minmax(0,1fr))_auto] gap-3 mb-3">
                    {TIERS.map((t) => (
                        <button
                            key={t}
                            type="button"
                            onClick={() => setTier(tier === t ? null : t)}
                            className={`mx-card p-3 text-left transition-shadow ${tier === t ? `ring-2 ${TIER_META[t].ring}` : ''}`}
                        >
                            <div className="flex items-center gap-2 mb-1">
                                <TierBadge tier={t} />
                                <span className="text-[9px] font-bold text-ink-muted uppercase tracking-widest">
                                    {TIER_META[t].label}
                                </span>
                            </div>
                            <div className="font-mono font-bold text-ink-primary text-[22px]">
                                {s ? s.tiers[t] : '—'}
                            </div>
                            <div className="text-[10px] font-mono text-ink-muted">
                                paper {s ? s.paper_tiers[t] : '—'}
                            </div>
                        </button>
                    ))}
                    <MatrixCard summary={s} />
                </div>

                {/* Flags + tabs + search */}
                <div className="flex items-center justify-between gap-3 mb-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                        {Object.keys(FLAG_META).map((f) => (
                            <FlagChip
                                key={f}
                                flag={f}
                                count={s?.flags?.[f]}
                                active={flag === f}
                                onClick={() => setFlag(flag === f ? null : f)}
                            />
                        ))}
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                        <div className="flex rounded-mx-sm border border-line-subtle overflow-hidden">
                            {[
                                ['tracks', 'Tracks'],
                                ['plan', 'Re-format plan'],
                            ].map(([id, label]) => (
                                <button
                                    key={id}
                                    type="button"
                                    onClick={() => setTab(id)}
                                    className={`px-3 py-1 text-[11px] font-medium ${
                                        tab === id
                                            ? 'bg-amber2/15 text-amber2'
                                            : 'text-ink-secondary hover:text-ink-primary'
                                    }`}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>
                        {tab === 'tracks' && (
                            <div className="relative w-56">
                                <Search
                                    size={14}
                                    className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted"
                                />
                                <input
                                    className="input-glass w-full pl-9 text-tiny"
                                    placeholder="Search title or artist..."
                                    value={search}
                                    onChange={(e) => setSearch(e.target.value)}
                                />
                            </div>
                        )}
                    </div>
                </div>

                {/* List */}
                <div className="flex-1 mx-card overflow-hidden">
                    {tab === 'plan' ? (
                        <PlanList plan={plan} onSelect={setSelected} selected={selected} />
                    ) : loading && !report ? (
                        <div className="h-full flex items-center justify-center">
                            <Loader2 className="animate-spin text-amber2" size={24} />
                        </div>
                    ) : rows.length === 0 ? (
                        <div className="h-full flex flex-col items-center justify-center text-ink-muted">
                            <Music size={48} className="mb-3 opacity-20" />
                            <p className="text-[12px] font-medium text-ink-secondary">
                                No tracks match this filter.
                            </p>
                        </div>
                    ) : (
                        <div className="h-full overflow-y-auto p-2">
                            <TrackRows rows={rows} onSelect={setSelected} selected={selected} />
                            {report.total > rows.length && (
                                <button
                                    type="button"
                                    onClick={() => setLimit((n) => n + QUALITY_PAGE_SIZE)}
                                    className="w-full py-2 text-[11px] text-ink-secondary hover:text-amber2"
                                >
                                    Show more ({rows.length} of {report.total})
                                </button>
                            )}
                        </div>
                    )}
                </div>

                <div className="mt-3 px-3 py-2 bg-amber2/5 border border-amber2/15 rounded-mx-sm flex items-center gap-2">
                    <BadgeCheck size={13} className="text-amber2 shrink-0" />
                    <p className="text-tiny text-ink-secondary leading-relaxed">
                        Tier = the worse of paper (format, bitrate, known original) and spectrum
                        (measured cutoff: D ≤ 17 kHz, C below 19 kHz, A from 20.5 kHz without a hard
                        edge). Unmeasured tracks show their paper tier. The scan only reads your
                        files.
                    </p>
                </div>
            </div>

            {selected && (
                <DetailPanel
                    id={selected}
                    onClose={() => setSelected(null)}
                    onChanged={load}
                    onRescan={(id) => scan({ track_ids: [id], rescan: true })}
                />
            )}
        </div>
    );
};

// Measured tracks only: rows = paper tier, columns = spectral tier. Cells right of
// the diagonal are tracks whose spectrum is worse than their format claims.
const MatrixCard = ({ summary }) => (
    <div
        className="mx-card p-3"
        title="Measured tracks: paper tier (rows) against spectral tier (columns)"
    >
        <div className="text-[9px] font-bold text-ink-muted uppercase tracking-widest mb-1">
            Paper → spectrum
        </div>
        <table className="font-mono text-[10px] text-ink-secondary">
            <thead>
                <tr>
                    <th />
                    {TIERS.map((t) => (
                        <th key={t} className={`px-1.5 font-bold ${TIER_META[t].text}`}>
                            {t}
                        </th>
                    ))}
                </tr>
            </thead>
            <tbody>
                {TIERS.map((p) => (
                    <tr key={p}>
                        <th className={`pr-1.5 text-left font-bold ${TIER_META[p].text}`}>{p}</th>
                        {TIERS.map((t) => {
                            const n = summary?.matrix?.[p]?.[t] || 0;
                            const worse = TIERS.indexOf(t) > TIERS.indexOf(p);
                            return (
                                <td
                                    key={t}
                                    className={`px-1.5 text-right ${
                                        !n ? 'text-ink-placeholder' : worse ? 'text-amber2' : ''
                                    }`}
                                >
                                    {n || '·'}
                                </td>
                            );
                        })}
                    </tr>
                ))}
            </tbody>
        </table>
    </div>
);

const ScanControls = ({ status, summary, onScan, onStop }) => {
    const running = status?.state === 'running' || status?.state === 'stopping';
    if (running) {
        const pct = status.total ? Math.round((status.done / status.total) * 100) : 0;
        const eta = status.eta_s
            ? ` · ~${Math.max(1, Math.round(status.eta_s / 60))} min left`
            : '';
        return (
            <div className="flex items-center gap-3 min-w-0">
                <div className="min-w-0 w-72">
                    <div className="flex justify-between text-[10px] font-mono text-ink-muted mb-1">
                        <span className="truncate">
                            {status.state === 'stopping'
                                ? 'Stopping…'
                                : status.current?.[0] || 'Measuring…'}
                        </span>
                        <span className="shrink-0 ml-2">
                            {status.done} / {status.total}
                            {eta}
                        </span>
                    </div>
                    <div className="h-1.5 bg-mx-input rounded-full overflow-hidden">
                        <div
                            className="h-full bg-amber2 transition-all"
                            style={{ width: `${pct}%` }}
                        />
                    </div>
                </div>
                <button
                    type="button"
                    onClick={onStop}
                    disabled={status.state === 'stopping'}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-mx-sm border border-line-default text-[11px] text-ink-secondary hover:text-ink-primary disabled:opacity-40"
                >
                    <Square size={12} /> Stop
                </button>
            </div>
        );
    }
    const left = summary ? summary.files - summary.measured - summary.missing : 0;
    const resumed = summary && summary.measured > 0;
    return (
        <div className="flex items-center gap-2">
            {status?.state === 'stopped' && (
                <span className="text-[10px] font-mono text-ink-muted">
                    stopped at {status.done} / {status.total}
                </span>
            )}
            <button
                type="button"
                onClick={() => onScan({ retry_failed: true })}
                className="px-2.5 py-1.5 rounded-mx-sm text-[11px] text-ink-muted hover:text-ink-primary"
                title="Measure again every file that could not be opened or decoded"
            >
                Retry unreadable
            </button>
            <button
                type="button"
                onClick={() => onScan({})}
                disabled={summary && left <= 0}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-mx-sm bg-amber2 text-mx-deepest text-[11px] font-semibold hover:brightness-110 disabled:opacity-40"
                title="Measure every file not measured yet (runs in the background, can be stopped)"
            >
                <ScanLine size={13} />
                {resumed ? `Resume scan (${Math.max(0, left)} left)` : 'Scan library'}
            </button>
        </div>
    );
};

const TrackRows = ({ rows, onSelect, selected }) => (
    <table className="w-full text-left border-collapse table-fixed text-[12px]">
        <thead className="tt-head sticky top-0 z-10 select-none">
            <tr>
                <th className="tt-th p-2 w-[48px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Tier
                </th>
                <th className="tt-th p-2 text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Title
                </th>
                <th className="tt-th p-2 w-[110px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Format
                </th>
                <th className="tt-th p-2 w-[92px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Paper/Spec
                </th>
                <th className="tt-th p-2 w-[80px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Cutoff
                </th>
                <th className="tt-th p-2 w-[170px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Flags
                </th>
                <th className="tt-th p-2 text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                    Why
                </th>
            </tr>
        </thead>
        <tbody>
            {rows.map((r) => (
                <tr
                    key={r.id}
                    onClick={() => onSelect(r.id)}
                    className={`group border-b border-line-subtle/40 cursor-pointer hover:bg-mx-hover ${
                        selected === r.id ? 'bg-amber2/5' : ''
                    }`}
                >
                    <td className="p-1 px-2">
                        <TierBadge tier={r.tier} />
                    </td>
                    <td className="p-1 px-2 truncate">
                        <div
                            className="tt-title font-medium text-ink-primary group-hover:text-amber2 truncate"
                            title={r.title}
                        >
                            {r.title || '—'}
                        </div>
                        <div className="text-[10px] text-ink-muted truncate">{r.artist}</div>
                    </td>
                    <td className="p-1 px-2 font-mono text-[11px] text-ink-secondary truncate">
                        {formatOf(r)}
                    </td>
                    <td className="p-1 px-2 font-mono text-[11px] text-ink-secondary">
                        {r.paper_tier || '—'} / {r.measured ? r.spectral_tier || '?' : '·'}
                    </td>
                    <td className="p-1 px-2 font-mono text-[11px] text-ink-secondary">
                        {r.measured ? kHz(r.cutoff_hz) : '—'}
                    </td>
                    <td className="p-1 px-2">
                        <div className="flex flex-wrap gap-1">
                            {(r.flags || []).map((f) => (
                                <span
                                    key={f}
                                    className="px-1.5 py-0.5 rounded text-[9px] font-medium bg-mx-input text-ink-secondary"
                                    title={FLAG_META[f]?.tip}
                                >
                                    {FLAG_META[f]?.label || f}
                                </span>
                            ))}
                        </div>
                    </td>
                    <td
                        className="p-1 px-2 text-[11px] text-ink-muted truncate"
                        title={(r.reasons || []).join('; ')}
                    >
                        {r.reasons?.[0] || r.paper_reasons?.[0] || ''}
                    </td>
                </tr>
            ))}
        </tbody>
    </table>
);

const PlanList = ({ plan, onSelect, selected }) => {
    if (!plan) {
        return (
            <div className="h-full flex items-center justify-center">
                <Loader2 className="animate-spin text-amber2" size={24} />
            </div>
        );
    }
    if (plan.rows.length === 0) {
        return (
            <div className="h-full flex flex-col items-center justify-center text-ink-muted">
                <ListChecks size={48} className="mb-3 opacity-20" />
                <p className="text-[12px] font-medium text-ink-secondary">No C or D tracks.</p>
            </div>
        );
    }
    return (
        <div className="h-full overflow-y-auto p-2">
            <div className="flex gap-4 px-2 pb-2 text-[11px] text-ink-muted font-mono">
                {['D', 'C'].map((t) => (
                    <span key={t}>
                        {t}: {plan.counts[t]?.upgrade || 0} upgrade
                        {plan.counts[t]?.keep ? ` · ${plan.counts[t].keep} keep` : ''}
                    </span>
                ))}
                <span className="ml-auto">list only - swapping is the upgrade finder's job</span>
            </div>
            <table className="w-full text-left border-collapse table-fixed text-[12px]">
                <thead className="tt-head sticky top-0 z-10 select-none">
                    <tr>
                        <th className="tt-th p-2 w-[48px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                            Tier
                        </th>
                        <th className="tt-th p-2 text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                            Title
                        </th>
                        <th className="tt-th p-2 w-[130px] text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                            Action
                        </th>
                        <th className="tt-th p-2 text-[10px] font-semibold text-ink-muted uppercase tracking-wider">
                            Reason
                        </th>
                    </tr>
                </thead>
                <tbody>
                    {plan.rows.map((r) => (
                        <tr
                            key={r.id}
                            onClick={() => onSelect(r.id)}
                            className={`group border-b border-line-subtle/40 cursor-pointer hover:bg-mx-hover ${
                                selected === r.id ? 'bg-amber2/5' : ''
                            }`}
                        >
                            <td className="p-1 px-2">
                                <TierBadge tier={r.tier} />
                            </td>
                            <td className="p-1 px-2 truncate">
                                <div className="tt-title font-medium text-ink-primary group-hover:text-amber2 truncate">
                                    {r.title || '—'}
                                </div>
                                <div className="text-[10px] text-ink-muted truncate">
                                    {r.artist}
                                </div>
                            </td>
                            <td className="p-1 px-2">
                                <span
                                    className={`px-2 py-0.5 rounded text-[10px] font-semibold ${ACTION_META[r.action]?.cls}`}
                                >
                                    {ACTION_META[r.action]?.label || r.action}
                                </span>
                            </td>
                            <td
                                className="p-1 px-2 text-[11px] text-ink-muted truncate"
                                title={r.action_reason}
                            >
                                {r.action_reason}
                            </td>
                        </tr>
                    ))}
                </tbody>
            </table>
        </div>
    );
};

const DetailPanel = ({ id, onClose, onChanged, onRescan }) => {
    const toast = useToast();
    const [detail, setDetail] = useState(null);
    const [img, setImg] = useState(null);
    const [imgState, setImgState] = useState('idle');
    const [note, setNote] = useState('');
    const [busy, setBusy] = useState(false);

    useEffect(() => {
        let alive = true;
        setDetail(null);
        fetchQualityTrack(id)
            .then((d) => {
                if (!alive) return;
                setDetail(d);
                setNote(d.override?.note || '');
            })
            .catch((err) => {
                console.error('[QualityAudit] detail failed', err);
                toast.error('Could not load the track');
            });
        return () => {
            alive = false;
        };
    }, [id, toast]);

    useEffect(() => {
        const ctrl = new AbortController();
        let url = null;
        setImg(null);
        setImgState('loading');
        fetchSpectrogramBlob(id, { signal: ctrl.signal, timeout: QUALITY_SPECTROGRAM_TIMEOUT_MS })
            .then((blob) => {
                url = URL.createObjectURL(blob);
                setImg(url);
                setImgState('ok');
            })
            .catch((err) => {
                if (ctrl.signal.aborted) return;
                console.error('[QualityAudit] spectrogram failed', err);
                setImgState('error');
            });
        return () => {
            ctrl.abort();
            if (url) URL.revokeObjectURL(url);
        };
    }, [id]);

    const override = async (tier) => {
        setBusy(true);
        try {
            const d = await setQualityOverride(id, tier, tier ? note : '');
            setDetail(d);
            toast.success(tier ? `Tier set to ${tier}` : 'Override removed');
            onChanged();
        } catch (err) {
            console.error('[QualityAudit] override failed', err);
            toast.error('Could not save the override');
        } finally {
            setBusy(false);
        }
    };

    const m = detail?.measurement;
    const a = m?.analysis;
    const dec = m?.decode;
    return (
        <aside className="w-[560px] shrink-0 border-l border-line-subtle bg-mx-panel flex flex-col">
            <div className="flex items-start justify-between gap-3 p-4 border-b border-line-subtle">
                <div className="flex items-center gap-3 min-w-0">
                    <TierBadge tier={detail?.tier} size="lg" />
                    <div className="min-w-0">
                        <div className="text-[13px] font-semibold text-ink-primary truncate">
                            {detail?.title || '…'}
                        </div>
                        <div className="text-[11px] text-ink-muted truncate">{detail?.artist}</div>
                    </div>
                </div>
                <button
                    type="button"
                    onClick={onClose}
                    className="p-1 text-ink-muted hover:text-ink-primary"
                    title="Close"
                >
                    <X size={16} />
                </button>
            </div>
            <div className="flex-1 overflow-y-auto p-4 space-y-4">
                {detail && (
                    <>
                        <div className="flex flex-wrap gap-1.5">
                            {(detail.flags || []).map((f) => (
                                <FlagChip key={f} flag={f} active={false} onClick={() => {}} />
                            ))}
                        </div>
                        <ul className="space-y-1 text-[11px] text-ink-secondary list-disc pl-4">
                            {(detail.paper_reasons || []).map((r) => (
                                <li key={`p-${r}`}>paper: {r}</li>
                            ))}
                            {(detail.reasons || []).map((r) => (
                                <li key={`r-${r}`}>{r}</li>
                            ))}
                            {detail.action_reason && <li>plan: {detail.action_reason}</li>}
                        </ul>
                        <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-[11px] font-mono">
                            <Fact
                                k="paper / spectrum"
                                v={`${detail.paper_tier || '—'} / ${detail.spectral_tier || '—'}`}
                            />
                            <Fact k="format" v={formatOf(detail)} />
                            <Fact
                                k="sample rate"
                                v={detail.sample_rate ? `${detail.sample_rate / 1000} kHz` : '—'}
                            />
                            <Fact
                                k="cutoff"
                                v={detail.measured ? kHz(detail.cutoff_hz) : 'not measured'}
                            />
                            <Fact
                                k="hard edge"
                                v={a ? (a.hard_edge ? `yes (${a.step_db} dB)` : 'no') : '—'}
                            />
                            <Fact
                                k="lossy original"
                                v={
                                    detail.source
                                        ? `${detail.source.codec} ${detail.source.kbps || '?'}k`
                                        : '—'
                                }
                            />
                            <Fact k="decoded" v={dec ? `${Math.round(dec.decoded_s)} s` : '—'} />
                            <Fact
                                k="measured"
                                v={
                                    m?.measured_at
                                        ? new Date(m.measured_at).toLocaleString([], {
                                              dateStyle: 'short',
                                              timeStyle: 'short',
                                          })
                                        : '—'
                                }
                            />
                        </div>
                    </>
                )}
                <div className="rounded-mx-sm border border-line-subtle bg-mx-deepest min-h-[120px] flex items-center justify-center overflow-hidden">
                    {imgState === 'loading' && (
                        <div className="flex items-center gap-2 text-[11px] text-ink-muted">
                            <Loader2 className="animate-spin text-amber2" size={16} /> Rendering
                            spectrogram…
                        </div>
                    )}
                    {imgState === 'error' && (
                        <div className="flex items-center gap-2 text-[11px] text-ink-muted">
                            <ImageIcon size={16} /> No spectrogram (file missing or undecodable)
                        </div>
                    )}
                    {imgState === 'ok' && img && (
                        <img src={img} alt="Spectrogram" className="w-full" />
                    )}
                </div>
                {detail && !detail.stream && (
                    <div className="space-y-2">
                        <div className="text-[10px] font-bold text-ink-muted uppercase tracking-widest">
                            Your tier{' '}
                            {detail.override ? `(auto: ${detail.override.auto_tier || '—'})` : ''}
                        </div>
                        {detail.override?.stale && (
                            <p className="text-[11px] text-amber2 leading-relaxed">
                                Set on an older version of this file (its tags or audio changed
                                since). Click the tier again to keep it, or clear it.
                            </p>
                        )}
                        <div className="flex items-center gap-2">
                            {TIERS.map((t) => (
                                <button
                                    key={t}
                                    type="button"
                                    disabled={busy}
                                    onClick={() => override(t)}
                                    className={`w-9 h-8 rounded-mx-sm font-mono font-bold text-[13px] border ${
                                        detail.override?.tier === t
                                            ? `${TIER_META[t].text} ${TIER_META[t].bg} border-current`
                                            : 'border-line-subtle text-ink-secondary hover:text-ink-primary'
                                    }`}
                                    title={`Set tier ${t} (${TIER_META[t].label})`}
                                >
                                    {t}
                                </button>
                            ))}
                            {detail.override && (
                                <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => override(null)}
                                    className="px-2.5 py-1.5 text-[11px] text-ink-muted hover:text-ink-primary"
                                >
                                    Clear override
                                </button>
                            )}
                        </div>
                        <input
                            className="input-glass w-full text-tiny"
                            placeholder="Note (why you set the tier) - saved with the tier"
                            maxLength={500}
                            value={note}
                            onChange={(e) => setNote(e.target.value)}
                        />
                        <button
                            type="button"
                            onClick={() => onRescan(id)}
                            className="flex items-center gap-1.5 text-[11px] text-ink-muted hover:text-amber2"
                        >
                            <RotateCcw size={12} /> Measure again
                        </button>
                    </div>
                )}
            </div>
        </aside>
    );
};

const Fact = ({ k, v }) => (
    <>
        <span className="text-ink-muted">{k}</span>
        <span className="text-ink-primary truncate" title={String(v)}>
            {v}
        </span>
    </>
);

export default QualityAuditView;
