/**
 * MetadataSyncPanel — collapsible per-device metadata sync controls.
 *
 * The button runs POST /api/usb/sync sync_type=metadata: PC -> stick, every
 * category the backend writes, into exportLibrary.db, export.pdb and
 * rekordbox.xml for the tracks of the stick's last sync. No audio is copied.
 * Smart / manual mode, "USB is Main" and the category choice are not built:
 * shown disabled so the panel does not promise what the sync does not do.
 */
import React, { useState } from 'react';
import toast from 'react-hot-toast';
import { ChevronDown, ChevronRight, ArrowUpDown, Zap, Database, Usb, Loader2 } from 'lucide-react';
import api from '../../api/api';

const NOT_BUILT = 'Not built yet: the sync always writes PC -> stick, the fields ticked here.';

// `written`: what the metadata sync really puts on the stick today.
const METADATA_CATEGORIES = [
    { id: 'play_counts', label: 'Play Counts', desc: 'Not written yet', written: false },
    { id: 'ratings', label: 'Ratings', desc: 'Star ratings (0-5)', written: true },
    { id: 'tags', label: 'Tags & Comments', desc: 'Comment field', written: true },
    { id: 'color', label: 'Color Labels', desc: 'Track color assignments', written: true },
    { id: 'hot_cues', label: 'Hot Cues', desc: 'Hot cue points (A-H)', written: true },
    { id: 'memory_cues', label: 'Memory Cues', desc: 'Memory cue and loop points', written: true },
    { id: 'beat_grids', label: 'Beat Grids', desc: 'Beat grid and BPM data', written: true },
];

const MetadataSyncPanel = ({ device }) => {
    const [open, setOpen] = useState(false);
    const [syncing, setSyncing] = useState(false);
    const [result, setResult] = useState(null);
    const syncMode = 'manual';
    const mainSource = 'pc';

    const runSync = async () => {
        if (!device?.device_id || syncing) return;
        setSyncing(true);
        setResult(null);
        try {
            const res = await api.post(
                '/api/usb/sync',
                { device_id: device.device_id, sync_type: 'metadata' },
                { timeout: 0 }
            );
            const r = res.data?.result || {};
            const ok = res.data?.status === 'success';
            setResult({ ok, message: r.message || '' });
            if (ok) toast.success(r.message || 'Metadata synced');
            else toast.error(r.message || 'Metadata sync failed');
        } catch (e) {
            console.error('[MetadataSyncPanel] metadata sync failed', e);
            const detail = e.response?.data?.detail;
            const msg = (typeof detail === 'string' && detail) || e.message;
            setResult({ ok: false, message: msg });
            toast.error('Metadata sync failed: ' + msg);
        } finally {
            setSyncing(false);
        }
    };

    return (
        <div className="mx-card rounded-mx-md">
            <button
                className="w-full flex items-center justify-between px-4 py-3 hover:bg-mx-hover rounded-mx-md transition-colors"
                onClick={() => setOpen((o) => !o)}
            >
                <div className="flex items-center gap-2">
                    <ArrowUpDown size={14} className="text-teal-400" />
                    <span className="text-[12px] font-semibold text-ink-primary">
                        Metadata Sync
                    </span>
                </div>
                {open ? (
                    <ChevronDown size={14} className="text-ink-muted" />
                ) : (
                    <ChevronRight size={14} className="text-ink-muted" />
                )}
            </button>

            {open && (
                <div className="px-4 pb-4 border-t border-line-subtle pt-3 space-y-3">
                    {/* Sync Mode */}
                    <div className="grid grid-cols-2 gap-2">
                        <button
                            disabled
                            title={NOT_BUILT}
                            className={`disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 p-2.5 rounded-mx-sm border transition-all text-left ${
                                syncMode === 'smart'
                                    ? 'bg-amber2/10 border-amber2/50 text-amber2'
                                    : 'bg-mx-input border-line-subtle text-ink-secondary hover:bg-mx-hover'
                            }`}
                        >
                            <Zap size={13} />
                            <div>
                                <div className="text-[11px] font-semibold">Smart</div>
                                <div className="text-[9px] text-ink-muted">Auto-detect newest</div>
                            </div>
                        </button>
                        <button
                            disabled
                            title={NOT_BUILT}
                            className={`disabled:cursor-not-allowed flex items-center gap-2 p-2.5 rounded-mx-sm border transition-all text-left ${
                                syncMode === 'manual'
                                    ? 'bg-amber2/10 border-amber2/50 text-amber2'
                                    : 'bg-mx-input border-line-subtle text-ink-secondary hover:bg-mx-hover'
                            }`}
                        >
                            <ArrowUpDown size={13} />
                            <div>
                                <div className="text-[11px] font-semibold">Manual</div>
                                <div className="text-[9px] text-ink-muted">Pick main source</div>
                            </div>
                        </button>
                    </div>

                    {/* Manual source picker */}
                    {syncMode === 'manual' && (
                        <div className="grid grid-cols-2 gap-2">
                            <button
                                disabled
                                title={NOT_BUILT}
                                className={`disabled:cursor-not-allowed flex items-center gap-2 p-2 rounded-mx-xs border transition-all text-[11px] font-medium ${
                                    mainSource === 'pc'
                                        ? 'bg-teal-400/10 border-teal-400/50 text-teal-400'
                                        : 'border-line-subtle text-ink-muted hover:bg-mx-hover'
                                }`}
                            >
                                <Database size={12} /> PC is Main
                            </button>
                            <button
                                disabled
                                title={NOT_BUILT}
                                className={`disabled:opacity-50 disabled:cursor-not-allowed flex items-center gap-2 p-2 rounded-mx-xs border transition-all text-[11px] font-medium ${
                                    mainSource === 'usb'
                                        ? 'bg-teal-400/10 border-teal-400/50 text-teal-400'
                                        : 'border-line-subtle text-ink-muted hover:bg-mx-hover'
                                }`}
                            >
                                <Usb size={12} /> USB is Main
                            </button>
                        </div>
                    )}

                    {/* Categories */}
                    <div className="space-y-0.5">
                        <div className="text-[10px] text-ink-muted uppercase tracking-wider font-semibold mb-1.5">
                            Sync Categories
                        </div>
                        {METADATA_CATEGORIES.map((cat) => (
                            <label
                                key={cat.id}
                                className="flex items-center justify-between p-1.5 rounded-mx-xs transition-all"
                            >
                                <div className="flex flex-col">
                                    <span className="text-[11px] text-ink-primary">
                                        {cat.label}
                                    </span>
                                    <span className="text-[9px] text-ink-muted">{cat.desc}</span>
                                </div>
                                <input
                                    type="checkbox"
                                    checked={cat.written}
                                    disabled
                                    readOnly
                                    title={NOT_BUILT}
                                    className="accent-amber2 w-3.5 h-3.5"
                                />
                            </label>
                        ))}
                    </div>

                    {/* Action */}
                    <div className="text-[10px] text-ink-muted">
                        Writes the PC library into exportLibrary.db, export.pdb and rekordbox.xml
                        for the tracks of the last sync. No audio is copied; tracks not on the stick
                        yet are left out. Nothing is read back from the stick.
                    </div>
                    <button
                        onClick={runSync}
                        disabled={syncing || !device?.device_id}
                        className="btn-primary text-[11px] py-1.5 px-3 flex items-center gap-1.5 w-full justify-center disabled:opacity-50"
                    >
                        {syncing ? (
                            <Loader2 size={11} className="animate-spin" />
                        ) : (
                            <ArrowUpDown size={11} />
                        )}
                        {syncing
                            ? 'Syncing metadata...'
                            : `Sync Metadata to ${device?.label || 'USB'}`}
                    </button>
                    {result && (
                        <div
                            className={`text-[11px] rounded-mx-sm px-3 py-2 border ${
                                result.ok
                                    ? 'text-ok bg-ok/5 border-ok/20'
                                    : 'text-bad bg-bad/5 border-bad/20'
                            }`}
                        >
                            {result.message}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

export default MetadataSyncPanel;
