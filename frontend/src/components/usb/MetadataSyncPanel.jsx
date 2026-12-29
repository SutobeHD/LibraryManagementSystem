/**
 * MetadataSyncPanel — collapsible per-device metadata sync controls.
 *
 * POST /api/usb/sync sync_type=metadata with the panel's choice (app/usb_metadata_sync.py).
 * No audio is copied; tracks of the stick's last sync whose file is not on it are left out.
 *   Smart  — per value the side that changed since the last metadata sync wins; both
 *            changed: the newer side. Cue / grid edits made on the stick stay there.
 *   Manual — PC is Main: ticked categories PC -> stick, unticked ones keep the stick's
 *            values. USB is Main: ticked ratings / colours / comments go into the
 *            Rekordbox library (master.db); cues and beat grids cannot go that way.
 * Preview = dry run, nothing written. A sync that would write into master.db asks first.
 */
import { useEffect, useState } from 'react';
import toast from 'react-hot-toast';
import {
    ChevronDown,
    ChevronRight,
    ArrowUpDown,
    Zap,
    Database,
    Usb,
    Loader2,
    Eye,
} from 'lucide-react';
import api from '../../api/api';
import { confirmModal } from '../ConfirmModal';
import {
    USB_METADATA_SYNC_TIMEOUT_MS,
    USB_SYNC_NOTICE_TOAST_MS,
    METADATA_SYNC_CONFLICT_ROWS,
} from '../../config/constants';

// `row`: stored in the database rows (can go stick -> PC); else ANLZ (cues / grid).
const CATEGORIES = [
    { id: 'ratings', label: 'Ratings', desc: 'Star ratings (0-5)', row: true },
    { id: 'tags', label: 'Tags & Comments', desc: 'Comment field', row: true },
    { id: 'color', label: 'Color Labels', desc: 'Track color assignments', row: true },
    { id: 'hot_cues', label: 'Hot Cues', desc: 'Hot cue points (A-H)', row: false },
    { id: 'memory_cues', label: 'Memory Cues', desc: 'Memory cue and loop points', row: false },
    { id: 'beat_grids', label: 'Beat Grids', desc: 'Beat grid and BPM data', row: false },
];
const ALL_IDS = CATEGORIES.map((c) => c.id);
const ROW_IDS = CATEGORIES.filter((c) => c.row).map((c) => c.id);
const LABELS = Object.fromEntries(CATEGORIES.map((c) => [c.id, c.label]));
// Rekordbox colour ids 0-8 (0 = none).
const COLOR_NAMES = ['None', 'Pink', 'Red', 'Orange', 'Yellow', 'Green', 'Aqua', 'Blue', 'Purple'];

const NO_CUE_WRITER =
    'USB is Main cannot carry cues or beat grids: writing them into Rekordbox is not built.';

const HINTS = {
    smart: 'Per value, the side that changed since the last metadata sync wins; both changed: the newer side wins. Cue and grid edits made on the stick stay on the stick.',
    pc: "Ticked categories go PC -> stick. Unticked ones keep the stick's own values.",
    usb: 'Ticked categories go stick -> Rekordbox library (master.db, snapshot first). The stick is not written. Close Rekordbox first.',
};

// The profile keeps the last choice (`metadata_sync`, saved by the backend after a sync).
const savedChoice = (device) => {
    const saved = device?.metadata_sync || {};
    return {
        mode: saved.mode === 'smart' ? 'smart' : 'manual',
        main: saved.main === 'usb' ? 'usb' : 'pc',
        categories: Array.isArray(saved.categories)
            ? saved.categories.filter((c) => ALL_IDS.includes(c))
            : ALL_IDS,
    };
};

const total = (counts) => Object.values(counts || {}).reduce((a, b) => a + b, 0);

// FastAPI's string `detail` ("Rekordbox is running. ...") beats axios' "status code 409".
const errorText = (e) => {
    const detail = e?.response?.data?.detail;
    return (typeof detail === 'string' && detail) || e?.message || 'Metadata sync failed';
};

const formatValue = (category, value) => {
    if (value === null || value === undefined) return 'changed';
    if (category === 'ratings') return `${value} ★`;
    if (category === 'color') return COLOR_NAMES[value] || String(value);
    return value === '' ? '(empty)' : String(value);
};

const CountLine = ({ label, counts }) => {
    const n = total(counts);
    return (
        <div className="flex flex-col">
            <span className="text-ink-muted">
                {label}: <span className="text-ink-primary font-semibold">{n}</span>
            </span>
            {n > 0 && (
                <span className="text-[9px] text-ink-muted">
                    {Object.entries(counts)
                        .map(([cat, c]) => `${LABELS[cat] || cat} ${c}`)
                        .join(' · ')}
                </span>
            )}
        </div>
    );
};

const PlanResult = ({ result }) => {
    const plan = result.plan;
    const details = plan?.conflict_details || [];
    const shown = details.slice(0, METADATA_SYNC_CONFLICT_ROWS);
    const skipped = Object.keys(plan?.skipped_categories || {});
    return (
        <div
            className={`text-[11px] rounded-mx-sm px-3 py-2 border space-y-2 ${
                result.ok ? 'text-ok bg-ok/5 border-ok/20' : 'text-bad bg-bad/5 border-bad/20'
            }`}
        >
            <div>{result.message}</div>
            {plan && (
                <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-[10px]">
                    <CountLine label="To stick" counts={plan.to_stick} />
                    <CountLine label="Into library" counts={plan.to_pc} />
                    <CountLine label="Kept on stick" counts={plan.kept_on_stick} />
                    <div className="text-ink-muted">
                        Conflicts:{' '}
                        <span className="text-ink-primary font-semibold">{plan.conflicts}</span>
                    </div>
                </div>
            )}
            {skipped.length > 0 && (
                <div className="text-[10px] text-ink-muted">
                    Not carried stick {'->'} PC: {skipped.map((c) => LABELS[c] || c).join(', ')}
                </div>
            )}
            {shown.length > 0 && (
                <table className="w-full text-[10px] text-ink-secondary">
                    <thead>
                        <tr className="text-ink-muted text-left">
                            <th className="font-medium">Track</th>
                            <th className="font-medium">Field</th>
                            <th className="font-medium">PC</th>
                            <th className="font-medium">Stick</th>
                            <th className="font-medium">Won</th>
                        </tr>
                    </thead>
                    <tbody>
                        {shown.map((c) => (
                            <tr key={`${c.track_id}-${c.category}`}>
                                <td className="truncate max-w-[110px]" title={c.title}>
                                    {c.title}
                                </td>
                                <td>{LABELS[c.category] || c.category}</td>
                                <td className="truncate max-w-[70px]" title={String(c.pc ?? '')}>
                                    {formatValue(c.category, c.pc)}
                                </td>
                                <td className="truncate max-w-[70px]" title={String(c.stick ?? '')}>
                                    {formatValue(c.category, c.stick)}
                                </td>
                                <td>{c.winner === 'stick' ? 'Stick' : 'PC'}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            )}
            {details.length > shown.length && (
                <div className="text-[10px] text-ink-muted">
                    + {details.length - shown.length} more conflict(s)
                </div>
            )}
        </div>
    );
};

const MetadataSyncPanel = ({ device }) => {
    const [open, setOpen] = useState(false);
    const [busy, setBusy] = useState(null); // null | 'preview' | 'sync'
    const [result, setResult] = useState(null);
    const [choice, setChoice] = useState(() => savedChoice(device));
    const { mode, main, categories } = choice;

    useEffect(() => {
        setResult(null);
    }, [device?.device_id]);

    // UsbView hands over the bare scanned drive first and the stored profile (with the
    // remembered choice) when /api/usb/profiles answers: re-apply when it arrives.
    const savedKey = JSON.stringify(device?.metadata_sync ?? null);
    useEffect(() => {
        setChoice(savedChoice(device));
    }, [device?.device_id, savedKey]); // eslint-disable-line react-hooks/exhaustive-deps

    const usbMain = mode === 'manual' && main === 'usb';
    const writesLibrary = mode === 'smart' || usbMain;
    const active = usbMain ? categories.filter((c) => ROW_IDS.includes(c)) : categories;
    const hint = mode === 'smart' ? HINTS.smart : HINTS[main];

    const update = (patch) => {
        setChoice((c) => ({ ...c, ...patch }));
        setResult(null);
    };
    const toggle = (id) =>
        update({
            categories: categories.includes(id)
                ? categories.filter((c) => c !== id)
                : ALL_IDS.filter((c) => c === id || categories.includes(c)),
        });

    const post = (dryRun) =>
        api.post(
            '/api/usb/sync',
            {
                device_id: device.device_id,
                sync_type: 'metadata',
                metadata_mode: mode,
                metadata_main: main,
                metadata_categories: categories,
                dry_run: dryRun,
            },
            { timeout: USB_METADATA_SYNC_TIMEOUT_MS }
        );

    const show = (res, preview) => {
        const r = res.data?.result || {};
        const ok = res.data?.status === 'success';
        const warnings = r.warnings || [];
        const text = [r.message, ...warnings]
            .filter(Boolean)
            .map((part) => part.replace(/\.$/, ''))
            .join('. ');
        setResult({ ok, message: text, plan: r.plan || null });
        if (!ok) toast.error(text || 'Metadata sync failed');
        else if (warnings.length) toast(text, { duration: USB_SYNC_NOTICE_TOAST_MS });
        else if (!preview) toast.success(text || 'Metadata synced');
        return ok;
    };

    // A sync that would write into master.db runs the preview first and asks.
    const confirmLibraryWrite = async () => {
        const pre = await post(true);
        if (!show(pre, true)) return false;
        const n = total(pre.data.result.plan?.to_pc);
        if (n === 0) return true;
        return confirmModal({
            title: 'Write stick values into the library?',
            message: `${n} value(s) from the stick go into your Rekordbox library (master.db). A snapshot of master.db is taken first. Rekordbox must be closed.`,
            confirmLabel: 'Write into library',
        });
    };

    const run = async (dryRun) => {
        if (!device?.device_id || busy || active.length === 0) return;
        setBusy(dryRun ? 'preview' : 'sync');
        setResult(null);
        try {
            if (!dryRun && writesLibrary && !(await confirmLibraryWrite())) return;
            show(await post(dryRun), dryRun);
        } catch (e) {
            console.error('[MetadataSyncPanel] metadata sync failed', e);
            const msg = errorText(e);
            setResult({ ok: false, message: msg, plan: null });
            toast.error(msg);
        } finally {
            setBusy(null);
        }
    };

    const stickName = device?.label || 'USB';
    const syncLabel =
        mode === 'smart'
            ? `Smart Sync with ${stickName}`
            : usbMain
              ? `Sync Metadata from ${stickName}`
              : `Sync Metadata to ${stickName}`;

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
                        {[
                            { id: 'smart', icon: Zap, label: 'Smart', sub: 'Auto-detect newest' },
                            {
                                id: 'manual',
                                icon: ArrowUpDown,
                                label: 'Manual',
                                sub: 'Pick main source',
                            },
                        ].map(({ id, icon: Icon, label, sub }) => (
                            <button
                                key={id}
                                onClick={() => update({ mode: id })}
                                disabled={!!busy}
                                aria-pressed={mode === id}
                                className={`flex items-center gap-2 p-2.5 rounded-mx-sm border transition-all text-left disabled:cursor-not-allowed ${
                                    mode === id
                                        ? 'bg-amber2/10 border-amber2/50 text-amber2'
                                        : 'bg-mx-input border-line-subtle text-ink-secondary hover:bg-mx-hover'
                                }`}
                            >
                                <Icon size={13} />
                                <div>
                                    <div className="text-[11px] font-semibold">{label}</div>
                                    <div className="text-[9px] text-ink-muted">{sub}</div>
                                </div>
                            </button>
                        ))}
                    </div>

                    {/* Manual source picker */}
                    {mode === 'manual' && (
                        <div className="grid grid-cols-2 gap-2">
                            {[
                                { id: 'pc', icon: Database, label: 'PC is Main' },
                                { id: 'usb', icon: Usb, label: 'USB is Main' },
                            ].map(({ id, icon: Icon, label }) => (
                                <button
                                    key={id}
                                    onClick={() => update({ main: id })}
                                    disabled={!!busy}
                                    aria-pressed={main === id}
                                    className={`flex items-center gap-2 p-2 rounded-mx-xs border transition-all text-[11px] font-medium disabled:cursor-not-allowed ${
                                        main === id
                                            ? 'bg-teal-400/10 border-teal-400/50 text-teal-400'
                                            : 'border-line-subtle text-ink-muted hover:bg-mx-hover'
                                    }`}
                                >
                                    <Icon size={12} /> {label}
                                </button>
                            ))}
                        </div>
                    )}

                    <div className="text-[10px] text-ink-muted">{hint}</div>

                    {/* Categories */}
                    <div className="space-y-0.5">
                        <div className="text-[10px] text-ink-muted uppercase tracking-wider font-semibold mb-1.5">
                            Sync Categories
                        </div>
                        {CATEGORIES.map((cat) => {
                            const blocked = usbMain && !cat.row;
                            return (
                                <label
                                    key={cat.id}
                                    title={blocked ? NO_CUE_WRITER : undefined}
                                    className={`flex items-center justify-between p-1.5 rounded-mx-xs transition-all ${
                                        blocked
                                            ? 'opacity-50 cursor-not-allowed'
                                            : 'cursor-pointer hover:bg-mx-hover'
                                    }`}
                                >
                                    <div className="flex flex-col">
                                        <span className="text-[11px] text-ink-primary">
                                            {cat.label}
                                        </span>
                                        <span className="text-[9px] text-ink-muted">
                                            {blocked ? 'Not stick -> PC' : cat.desc}
                                        </span>
                                    </div>
                                    <input
                                        type="checkbox"
                                        checked={!blocked && categories.includes(cat.id)}
                                        disabled={blocked || !!busy}
                                        onChange={() => toggle(cat.id)}
                                        className="accent-amber2 w-3.5 h-3.5"
                                    />
                                </label>
                            );
                        })}
                        <div
                            className="flex items-center justify-between p-1.5 opacity-50"
                            title="Play counts have their own panel (Play Count Sync)."
                        >
                            <div className="flex flex-col">
                                <span className="text-[11px] text-ink-primary">Play Counts</span>
                                <span className="text-[9px] text-ink-muted">
                                    Own panel: Play Count Sync
                                </span>
                            </div>
                            <input
                                type="checkbox"
                                checked={false}
                                disabled
                                readOnly
                                className="accent-amber2 w-3.5 h-3.5"
                            />
                        </div>
                    </div>

                    {/* Actions */}
                    <div className="text-[10px] text-ink-muted">
                        No audio is copied; tracks of the last sync whose file is not on the stick
                        yet are left out. Preview writes nothing.
                    </div>
                    <div className="grid grid-cols-[auto_1fr] gap-2">
                        <button
                            onClick={() => run(true)}
                            disabled={!!busy || !device?.device_id || active.length === 0}
                            className="btn-secondary text-[11px] py-1.5 px-3 flex items-center gap-1.5 justify-center disabled:opacity-50"
                        >
                            {busy === 'preview' ? (
                                <Loader2 size={11} className="animate-spin" />
                            ) : (
                                <Eye size={11} />
                            )}
                            Preview
                        </button>
                        <button
                            onClick={() => run(false)}
                            disabled={!!busy || !device?.device_id || active.length === 0}
                            className="btn-primary text-[11px] py-1.5 px-3 flex items-center gap-1.5 justify-center disabled:opacity-50"
                        >
                            {busy === 'sync' ? (
                                <Loader2 size={11} className="animate-spin" />
                            ) : (
                                <ArrowUpDown size={11} />
                            )}
                            {busy === 'sync' ? 'Syncing metadata...' : syncLabel}
                        </button>
                    </div>
                    {active.length === 0 && (
                        <div className="text-[10px] text-ink-muted">
                            Tick at least one category.
                        </div>
                    )}
                    {result && <PlanResult result={result} />}
                </div>
            )}
        </div>
    );
};

export default MetadataSyncPanel;
