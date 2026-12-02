/**
 * VariantClusterPanel — "Versions" strip under the Library track list.
 *
 * Shows the variant cluster of the selected track (analysis-remix-detector M1, T-7):
 * every other version sharing its title root, the canonical original first, each link
 * badged by confidence (>= 0.75 auto-grouped, 0.5-0.74 suggested, lower hidden). A
 * track can be pinned as the cluster's original; "Scan" runs the title-only scan over
 * the whole library. Data: `src/api/variants.js`; rules: `variantModel.js`.
 * Collapsible; renders nothing until a track is selected.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import toast from 'react-hot-toast';
import {
    ChevronDown,
    ChevronRight,
    Crown,
    GitBranch,
    Loader2,
    Pin,
    PinOff,
    RotateCw,
} from 'lucide-react';
import { fetchTrackVariants, pinCanonicalVariant, runVariantScan } from '../api/variants';
import {
    STATE_CLUSTER,
    STATE_SINGLE,
    STATE_UNSCANNED,
    clusterSummary,
    confidenceTier,
    formatLength,
    trackIdOf,
    variantLabelText,
    visibleMembers,
} from './variantModel';

const TIER_BADGE = {
    auto: { text: 'Auto-grouped', className: 'bg-ok/10 text-ok border-ok/30' },
    suggested: {
        text: 'Suggested',
        className: 'bg-amber-400/10 text-amber-400 border-amber-400/30',
    },
};

const errorText = (err, fallback) => {
    const detail = err?.response?.data?.detail;
    return (typeof detail === 'string' && detail) || err?.message || fallback;
};

const headerText = (summary, loading, error) => {
    if (error) return error;
    if (loading && summary.state === STATE_UNSCANNED) return 'Loading…';
    if (summary.state === STATE_UNSCANNED) return 'Not scanned yet';
    if (summary.state === STATE_SINGLE) return 'No other versions';
    return `${summary.versions} versions`;
};

const MemberRow = ({ member, selected, busy, onPin }) => {
    const tier = member.canonical ? null : TIER_BADGE[confidenceTier(member.confidence)];
    const missing = member.in_library === false;
    return (
        <tr
            className={`group text-[12px] transition-colors hover:bg-mx-hover ${selected ? 'bg-amber2/10' : ''}`}
            style={{ borderBottom: '1px solid var(--line-subtle)' }}
            data-variant-track={member.track_id}
        >
            <td className="w-7 p-1 text-center">
                {member.canonical && (
                    <Crown
                        size={12}
                        className="mx-auto text-amber2"
                        aria-label="Original of this group"
                    />
                )}
            </td>
            <td
                className={`p-1 px-2 font-medium truncate ${missing ? 'text-ink-placeholder' : 'text-ink-primary'}`}
                title={member.title}
            >
                {member.title || `Track ${member.track_id}`}
                {missing && <span className="ml-2 text-[10px]">(not in library)</span>}
            </td>
            <td className="p-1 text-ink-secondary truncate" title={member.artist}>
                {member.artist || '-'}
            </td>
            <td className="p-1 text-ink-muted truncate">
                {variantLabelText(member.variant_label, member.remixer)}
            </td>
            <td className="p-1 w-16 text-center font-mono text-amber2">
                {member.bpm ? Number(member.bpm).toFixed(2) : '-'}
            </td>
            <td className="p-1 w-12 text-center font-mono text-ink-secondary">
                {member.key || '-'}
            </td>
            <td className="p-1 w-14 text-center font-mono text-ink-secondary">
                {formatLength(member.length)}
            </td>
            <td className="p-1 w-28 text-center">
                {member.canonical ? (
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold border bg-amber2/10 text-amber2 border-amber2/30">
                        {member.pinned ? 'Original · pinned' : 'Original'}
                    </span>
                ) : (
                    tier && (
                        <span
                            className={`px-2 py-0.5 rounded-full text-[10px] font-semibold border ${tier.className}`}
                            title={`Confidence ${Number(member.confidence).toFixed(2)}`}
                        >
                            {tier.text}
                        </span>
                    )
                )}
            </td>
            <td className="p-1 w-9 text-center">
                <button
                    type="button"
                    disabled={busy || missing}
                    onClick={() => onPin(member.track_id, !member.pinned)}
                    className="p-1 rounded-sm text-ink-muted hover:text-amber2 hover:bg-white/5 opacity-60 group-hover:opacity-100 transition-all disabled:opacity-30"
                    title={member.pinned ? 'Unpin as original' : 'Pin as the original'}
                >
                    {busy ? (
                        <Loader2 size={12} className="animate-spin" />
                    ) : member.pinned ? (
                        <PinOff size={12} />
                    ) : (
                        <Pin size={12} />
                    )}
                </button>
            </td>
        </tr>
    );
};

const VariantClusterPanel = ({ track, libraryLoaded = true, className = '' }) => {
    const trackId = trackIdOf(track);
    const [open, setOpen] = useState(true);
    const [cluster, setCluster] = useState(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [scanning, setScanning] = useState(false);
    const [pinning, setPinning] = useState(null);
    const requestRef = useRef(0);
    const trackIdRef = useRef(trackId);
    const mountedRef = useRef(true);

    useEffect(() => {
        trackIdRef.current = trackId;
    }, [trackId]);
    useEffect(() => {
        mountedRef.current = true;
        return () => {
            mountedRef.current = false;
        };
    }, []);

    // Only the newest request may set state: a quick click through the table must not
    // leave the panel on an older track's cluster.
    const load = useCallback(async (id) => {
        const req = ++requestRef.current;
        setLoading(true);
        setError('');
        try {
            const data = await fetchTrackVariants(id);
            if (req !== requestRef.current || !mountedRef.current) return;
            setCluster(data?.cluster ?? null);
        } catch (err) {
            if (req !== requestRef.current || !mountedRef.current) return;
            console.error('[VariantClusterPanel] load failed', err);
            setCluster(null);
            setError(errorText(err, 'Could not load versions'));
        } finally {
            if (req === requestRef.current && mountedRef.current) setLoading(false);
        }
    }, []);

    useEffect(() => {
        setCluster(null);
        if (!trackId || !libraryLoaded) return;
        load(trackId);
    }, [trackId, libraryLoaded, load]);

    const scan = async () => {
        setScanning(true);
        try {
            const result = await runVariantScan({ isCancelled: () => !mountedRef.current });
            if (!result) return;
            toast.success(
                `Versions scanned: ${result.clusters ?? 0} groups across ${result.tracks ?? 0} tracks`
            );
            if (trackIdRef.current) await load(trackIdRef.current);
        } catch (err) {
            console.error('[VariantClusterPanel] scan failed', err);
            toast.error(`Version scan failed: ${errorText(err, 'unknown error')}`);
        } finally {
            if (mountedRef.current) setScanning(false);
        }
    };

    const pin = async (memberId, isCanonical) => {
        setPinning(memberId);
        try {
            await pinCanonicalVariant(memberId, isCanonical);
            if (trackIdRef.current) await load(trackIdRef.current);
        } catch (err) {
            console.error('[VariantClusterPanel] pin failed', err);
            toast.error(`Could not pin the original: ${errorText(err, 'unknown error')}`);
        } finally {
            if (mountedRef.current) setPinning(null);
        }
    };

    if (!trackId) return null;

    const summary = clusterSummary(cluster);
    const rows = summary.state === STATE_CLUSTER ? visibleMembers(cluster) : [];
    const expanded = open && rows.length > 0;

    return (
        <section
            className={`shrink-0 border-t border-white/5 bg-mx-deepest/30 backdrop-blur-md ${className}`}
            aria-label="Versions of the selected track"
            data-testid="variant-cluster-panel"
        >
            <div className="flex items-center justify-between gap-3 px-3 py-1.5">
                <button
                    type="button"
                    onClick={() => setOpen((v) => !v)}
                    aria-expanded={expanded}
                    disabled={rows.length === 0}
                    className="flex items-center gap-2 min-w-0 text-left disabled:cursor-default"
                >
                    {rows.length > 0 &&
                        (open ? (
                            <ChevronDown size={12} className="text-ink-muted shrink-0" />
                        ) : (
                            <ChevronRight size={12} className="text-ink-muted shrink-0" />
                        ))}
                    <GitBranch size={12} className="text-amber2 shrink-0" />
                    <span className="text-[10px] font-bold text-ink-muted uppercase tracking-widest shrink-0">
                        Versions
                    </span>
                    <span
                        className={`text-[11px] font-mono truncate ${error ? 'text-bad' : 'text-ink-secondary'}`}
                        data-testid="variant-cluster-summary"
                    >
                        {headerText(summary, loading, error)}
                    </span>
                    {summary.state === STATE_CLUSTER && (
                        <span className="text-[10px] text-ink-muted font-mono shrink-0">
                            {summary.auto} auto · {summary.suggested} suggested
                        </span>
                    )}
                    {loading && summary.state !== STATE_UNSCANNED && (
                        <Loader2 size={11} className="animate-spin text-ink-muted shrink-0" />
                    )}
                </button>
                <button
                    type="button"
                    onClick={scan}
                    disabled={scanning || !libraryLoaded}
                    className="flex items-center gap-1.5 px-2 py-0.5 rounded-sm text-[11px] text-ink-secondary hover:text-amber2 hover:bg-white/5 transition-colors disabled:opacity-40 shrink-0"
                    title="Scan the whole library for versions (titles only, writes nothing to Rekordbox)"
                >
                    <RotateCw size={11} className={scanning ? 'animate-spin' : ''} />
                    {summary.state === STATE_UNSCANNED ? 'Scan library' : 'Rescan'}
                </button>
            </div>
            {expanded && (
                <div className="max-h-48 overflow-y-auto px-3 pb-2">
                    <table className="w-full table-fixed border-collapse">
                        <tbody>
                            {rows.map((m) => (
                                <MemberRow
                                    key={m.track_id}
                                    member={m}
                                    selected={m.track_id === trackId}
                                    busy={pinning === m.track_id}
                                    onPin={pin}
                                />
                            ))}
                        </tbody>
                    </table>
                    {summary.auto === 0 && summary.state === STATE_CLUSTER && (
                        <p className="pt-1.5 text-[10px] text-ink-muted">
                            Same title by different artists: check before treating these as one
                            work.
                        </p>
                    )}
                </div>
            )}
        </section>
    );
};

export default VariantClusterPanel;
