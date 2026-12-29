/**
 * PlayCountSync — collapsible section inside UsbView.
 *
 * With sessions a player recorded on the stick (`source: "history"`): the tracks played
 * since the last sync, added to the PC play counts with one click.
 * Otherwise the stick's XML (`source: "xml"`): auto-resolved count summary and a conflict
 * table with per-track strategy dropdowns. Two-step commit: "Review" → "Write Sync".
 *
 * Props:
 *   deviceId    — id of the stick; the server refuses when another one is on usbRoot
 *   usbRoot     — root path of the mounted USB drive (e.g. "E:\")
 *   usbXmlPath  — path to the Rekordbox XML on the USB, used when it has no history
 */
import { useState } from 'react';
import toast from 'react-hot-toast';
import {
    ArrowUpDown,
    RefreshCw,
    Loader2,
    AlertTriangle,
    ChevronDown,
    ChevronRight,
} from 'lucide-react';
import api from '../../api/api';
import { confirmModal } from '../ConfirmModal';
import { USB_STICK_READ_TIMEOUT_MS, USB_STICK_WRITE_TIMEOUT_MS } from '../../config/constants';

// FastAPI's string `detail` ("Rekordbox is running. ...") beats axios' "status code 409";
// a 422 detail is a list of objects and would not render.
const errorText = (e, fallback) => {
    const detail = e?.response?.data?.detail;
    return (typeof detail === 'string' && detail) || e?.message || fallback;
};

const formatTs = (ts) => {
    if (!ts || ts === 0) return 'Never';
    return new Date(ts * 1000).toLocaleDateString();
};

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

const HISTORY_GRID = 'grid grid-cols-[1fr_64px_64px_64px_96px] gap-1 px-3';

/** Tracks played on the stick since the last sync, with the button that adds them. */
const HistoryPlays = ({ data, busy, onApply }) => {
    const { sessions, new_plays: newPlays, unmatched } = data.history;
    const tracks = data.auto || [];

    const newSessions = sessions.filter((s) => s.new_plays > 0).length;

    return (
        <div className="space-y-2">
            <p className="text-[11px] text-ink-secondary">
                {newPlays > 0
                    ? `Played since the last sync: ${plural(newPlays, 'play')} in ${plural(newSessions, 'session')}`
                    : `No new plays of library tracks in ${plural(sessions.length, 'session')} on the stick`}
            </p>

            {tracks.length > 0 && (
                <div className="border border-line-subtle rounded-mx-sm overflow-hidden">
                    <div
                        className={`${HISTORY_GRID} py-1.5 bg-mx-base text-[10px] text-ink-muted font-semibold uppercase tracking-wider border-b border-line-subtle`}
                    >
                        <span>Track</span>
                        <span className="text-right">PC</span>
                        <span className="text-right">New</span>
                        <span className="text-right">Total</span>
                        <span className="text-right">Last played</span>
                    </div>
                    <div className="max-h-56 overflow-y-auto divide-y divide-line-subtle">
                        {tracks.map((t) => (
                            <div
                                key={t.track_id}
                                className={`${HISTORY_GRID} py-2 items-center hover:bg-mx-hover`}
                            >
                                <div className="min-w-0">
                                    <p className="text-[11px] text-ink-primary truncate">
                                        {t.title || t.track_id}
                                    </p>
                                    {t.artist && (
                                        <p className="text-[10px] text-ink-muted truncate">
                                            {t.artist}
                                        </p>
                                    )}
                                </div>
                                <span className="text-right text-[11px] font-mono text-info">
                                    {t.pc_count}
                                </span>
                                <span className="text-right text-[11px] font-mono text-amber2">
                                    +{t.new_plays}
                                </span>
                                <span className="text-right text-[11px] font-mono text-ok">
                                    {t.resolved_count}
                                </span>
                                <span className="text-right text-[10px] font-mono text-ink-muted">
                                    {t.resolved_last_played
                                        ? formatTs(t.resolved_last_played)
                                        : '—'}
                                </span>
                            </div>
                        ))}
                    </div>
                </div>
            )}

            {unmatched.length > 0 && (
                <details className="text-[11px] text-ink-muted">
                    <summary className="cursor-pointer text-amber2">
                        {plural(unmatched.length, 'played track')} not in the PC library (not
                        counted)
                    </summary>
                    <ul className="mt-1 max-h-32 overflow-y-auto">
                        {unmatched.map((u) => (
                            <li key={u.path} className="truncate" title={u.path}>
                                {u.title || u.path} ({u.plays})
                            </li>
                        ))}
                    </ul>
                </details>
            )}

            {newPlays > 0 && (
                <div className="flex items-center gap-2 pt-1">
                    <button
                        onClick={onApply}
                        disabled={busy || !data.can_apply}
                        className="btn-primary text-[11px] py-1.5 px-3 flex items-center gap-1.5 disabled:opacity-50"
                    >
                        {busy && <Loader2 size={11} className="animate-spin" />}
                        Add {plural(newPlays, 'play')} to the library
                    </button>
                    {!data.can_apply && (
                        <span className="text-[10px] text-ink-muted">
                            Needs the live Rekordbox library (mode &quot;Rekordbox Live&quot;).
                        </span>
                    )}
                </div>
            )}
        </div>
    );
};

const PlayCountSync = ({ deviceId, usbRoot, usbXmlPath }) => {
    const [open, setOpen] = useState(false);
    const [loading, setLoading] = useState(false);
    const [diffData, setDiffData] = useState(null); // {auto, conflicts, last_sync_ts}
    const [error, setError] = useState(null);
    const [strategies, setStrategies] = useState({}); // {track_id: strategy}
    const [committing, setCommitting] = useState(false);
    const [commitResult, setCommitResult] = useState(null);
    const [confirmStep, setConfirmStep] = useState(0); // 0=idle 1=confirm 2=confirmed

    const log = (level, msg, data) => console[level]?.(`[PlayCountSync] ${msg}`, data ?? '');

    const fetchDiff = async () => {
        if (!usbRoot) {
            setError('No stick selected. Select a USB device first.');
            return;
        }
        setLoading(true);
        setError(null);
        setDiffData(null);
        setCommitResult(null);
        setConfirmStep(0);
        log('info', 'fetchDiff', { usbRoot, usbXmlPath });
        try {
            const res = await api.get('/api/usb/playcount/diff', {
                params: { usb_root: usbRoot, usb_xml_path: usbXmlPath, device_id: deviceId },
                timeout: USB_STICK_READ_TIMEOUT_MS,
            });
            if (res.data?.status !== 'ok') throw new Error(res.data?.message || 'Unknown error');
            const data = res.data.data;
            setDiffData(data);
            // Default strategy for every conflict: take_max
            const initStrategies = {};
            (data.conflicts || []).forEach((c) => {
                initStrategies[c.track_id] = 'take_max';
            });
            setStrategies(initStrategies);
            log('info', 'diff loaded', {
                auto: data.auto?.length,
                conflicts: data.conflicts?.length,
            });
        } catch (e) {
            log('error', 'fetchDiff failed', e);
            setError(errorText(e, 'Failed to load diff'));
        } finally {
            setLoading(false);
        }
    };

    const applyHistory = async () => {
        if (
            diffData.warnings.length > 0 &&
            !(await confirmModal({
                title: 'Add plays anyway?',
                message: diffData.warnings.join('\n'),
                confirmLabel: 'Add plays',
            }))
        )
            return;
        setCommitting(true);
        setError(null);
        try {
            const res = await api.post(
                '/api/usb/playcount/resolve',
                { usb_root: usbRoot, device_id: deviceId, history: true },
                { timeout: USB_STICK_WRITE_TIMEOUT_MS }
            );
            const done = res.data.data;
            await fetchDiff();
            setCommitResult(done);
            toast.success(`${plural(done.new_plays, 'play')} added`);
        } catch (e) {
            log('error', 'adding plays failed', e);
            setError(errorText(e, 'Adding the plays failed'));
        } finally {
            setCommitting(false);
        }
    };

    const isHistory = diffData?.source === 'history';

    const setAllMax = () => {
        const next = {};
        (diffData?.conflicts || []).forEach((c) => {
            next[c.track_id] = 'take_max';
        });
        setStrategies(next);
    };

    const handleCommit = async () => {
        if (confirmStep === 0) {
            setConfirmStep(1);
            return;
        }
        if (confirmStep === 1) {
            setConfirmStep(2);
            return;
        }

        // Step 2 — actually commit
        setCommitting(true);
        setError(null);
        log('info', 'committing resolutions');
        try {
            const resolutions = (diffData?.conflicts || []).map((c) => ({
                track_id: c.track_id,
                strategy: strategies[c.track_id] || 'take_max',
                pc_count: c.pc_count,
                usb_count: c.usb_count,
                pc_last_played: c.pc_last_played,
                usb_last_played: c.usb_last_played,
            }));
            // Auto rows changed on one side only: that side's count goes to the other.
            (diffData?.auto || [])
                .filter((a) => a.source === 'pc' || a.source === 'usb')
                .forEach((a) => {
                    const fromPc = a.source === 'pc';
                    resolutions.push({
                        track_id: a.track_id,
                        strategy: fromPc ? 'take_pc' : 'take_usb',
                        pc_count: fromPc ? a.resolved_count : 0,
                        usb_count: fromPc ? 0 : a.resolved_count,
                        pc_last_played: fromPc ? a.resolved_last_played : 0,
                        usb_last_played: fromPc ? 0 : a.resolved_last_played,
                    });
                });
            const res = await api.post(
                '/api/usb/playcount/resolve',
                {
                    resolutions,
                    usb_root: usbRoot,
                    usb_xml_path: usbXmlPath,
                    device_id: deviceId,
                },
                { timeout: USB_STICK_WRITE_TIMEOUT_MS }
            );
            if (res.data?.status !== 'ok') throw new Error(res.data?.message || 'Commit failed');
            setCommitResult(res.data.data);
            setConfirmStep(0);
            log('info', 'commit result', res.data.data);
        } catch (e) {
            log('error', 'commit failed', e);
            setError(errorText(e, 'Commit failed'));
            setConfirmStep(0);
        } finally {
            setCommitting(false);
        }
    };

    const pendingAuto = (diffData?.auto || []).filter(
        (a) => a.source === 'pc' || a.source === 'usb'
    ).length;

    return (
        <div className="mx-card rounded-mx-md mt-4">
            {/* Header toggle */}
            <button
                className="w-full flex items-center justify-between px-4 py-3 hover:bg-mx-hover rounded-mx-md transition-colors"
                onClick={() => setOpen((o) => !o)}
                aria-expanded={open}
            >
                <div className="flex items-center gap-2">
                    <ArrowUpDown size={14} className="text-amber2" />
                    <span className="text-[12px] font-semibold text-ink-primary">
                        Play Count Sync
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
                    {/* Controls row */}
                    <div className="flex items-center gap-2">
                        <button
                            onClick={fetchDiff}
                            disabled={loading}
                            className="btn-primary text-[11px] py-1.5 px-3 flex items-center gap-1.5"
                        >
                            {loading ? (
                                <Loader2 size={11} className="animate-spin" />
                            ) : (
                                <RefreshCw size={11} />
                            )}
                            Analyse Counts
                        </button>
                        {diffData?.last_sync_ts !== undefined && (
                            <span className="text-[10px] text-ink-muted font-mono">
                                Last sync: {formatTs(diffData.last_sync_ts)}
                            </span>
                        )}
                    </div>

                    <p className="text-[10px] text-ink-muted">
                        Reads the sessions a player recorded on the stick. A USB sync empties the
                        history list some players show, but plays you have not counted yet stay on
                        the stick and can still be counted. Skip this if Rekordbox already imported
                        the history of this stick, or those plays count twice.
                    </p>

                    {/* Error */}
                    {error && (
                        <div className="text-bad text-[11px] bg-bad/5 border border-bad/20 rounded-mx-sm px-3 py-2 flex items-center gap-2">
                            <AlertTriangle size={12} /> {error}
                        </div>
                    )}

                    {/* Commit result */}
                    {commitResult && (
                        <div className="text-ok text-[11px] bg-ok/5 border border-ok/20 rounded-mx-sm px-3 py-2">
                            {commitResult.new_plays !== undefined
                                ? `${plural(commitResult.new_plays, 'play')} added to ${plural(commitResult.committed, 'track')} in the PC library.`
                                : commitResult.pc_db_skipped
                                  ? `Sync written to the USB stick — ${commitResult.usb_updated ?? 0} track(s) updated. PC library is XML, so no Rekordbox database was changed.`
                                  : `Sync written — ${commitResult.committed} track(s) in the PC library, ${commitResult.usb_updated ?? 0} in the stick XML.`}
                            {(commitResult.errors || []).length > 0 && (
                                <span
                                    className="text-amber2 ml-2"
                                    title={commitResult.errors.join('\n')}
                                >
                                    {commitResult.errors.length} warning(s)
                                </span>
                            )}
                        </div>
                    )}

                    {(diffData?.warnings || []).map((w) => (
                        <div key={w} className="text-amber2 text-[11px] flex items-center gap-2">
                            <AlertTriangle size={12} className="shrink-0" /> {w}
                        </div>
                    ))}

                    {isHistory && (
                        <HistoryPlays data={diffData} busy={committing} onApply={applyHistory} />
                    )}

                    {diffData?.source === 'none' && (
                        <p className="text-[11px] text-ink-muted">
                            No recorded session and no play counts on this stick.
                        </p>
                    )}

                    {diffData?.source === 'xml' && (
                        <>
                            {/* Auto-resolved summary */}
                            <div className="flex items-center gap-4 text-[11px] font-mono">
                                <span className="text-ink-secondary">
                                    One side changed:{' '}
                                    <span className="text-ok font-semibold">{pendingAuto}</span>
                                </span>
                                <span className="text-ink-secondary">
                                    Equal:{' '}
                                    <span className="text-ok font-semibold">
                                        {(diffData.auto || []).length - pendingAuto}
                                    </span>
                                </span>
                                <span className="text-ink-secondary">
                                    Conflicts:{' '}
                                    <span
                                        className={
                                            diffData.conflicts?.length > 0
                                                ? 'text-amber2 font-semibold'
                                                : 'text-ok font-semibold'
                                        }
                                    >
                                        {(diffData.conflicts || []).length}
                                    </span>
                                </span>
                            </div>

                            {/* Conflict table */}
                            {(diffData.conflicts || []).length > 0 && (
                                <div className="space-y-2">
                                    <div className="flex items-center justify-between">
                                        <span className="text-[10px] uppercase tracking-wider text-ink-muted font-semibold">
                                            Conflicts
                                        </span>
                                        <button
                                            onClick={setAllMax}
                                            className="text-[10px] text-amber2 hover:underline"
                                        >
                                            Set All to MAX
                                        </button>
                                    </div>

                                    <div className="border border-line-subtle rounded-mx-sm overflow-hidden">
                                        {/* Table header */}
                                        <div className="grid grid-cols-[1fr_72px_72px_120px] gap-1 px-3 py-1.5 bg-mx-base text-[10px] text-ink-muted font-semibold uppercase tracking-wider border-b border-line-subtle">
                                            <span>Track</span>
                                            <span className="text-right">PC</span>
                                            <span className="text-right">USB</span>
                                            <span className="text-center">Strategy</span>
                                        </div>
                                        {/* Rows */}
                                        <div className="max-h-56 overflow-y-auto divide-y divide-line-subtle">
                                            {diffData.conflicts.map((c) => (
                                                <div
                                                    key={c.track_id}
                                                    className="grid grid-cols-[1fr_72px_72px_120px] gap-1 px-3 py-2 items-center hover:bg-mx-hover"
                                                >
                                                    <div className="min-w-0">
                                                        <p className="text-[11px] text-ink-primary truncate">
                                                            {c.title || c.track_id}
                                                        </p>
                                                        {c.artist && (
                                                            <p className="text-[10px] text-ink-muted truncate">
                                                                {c.artist}
                                                            </p>
                                                        )}
                                                    </div>
                                                    <span className="text-right text-[11px] font-mono text-info">
                                                        {c.pc_count}
                                                    </span>
                                                    <span className="text-right text-[11px] font-mono text-amber2">
                                                        {c.usb_count}
                                                    </span>
                                                    <select
                                                        value={strategies[c.track_id] || 'take_max'}
                                                        onChange={(e) =>
                                                            setStrategies((s) => ({
                                                                ...s,
                                                                [c.track_id]: e.target.value,
                                                            }))
                                                        }
                                                        className="input-glass text-[10px] py-0.5 px-1.5 rounded-mx-xs"
                                                    >
                                                        <option value="take_max">Take MAX</option>
                                                        <option value="take_pc">Take PC</option>
                                                        <option value="take_usb">Take USB</option>
                                                        <option value="sum">Sum Both</option>
                                                    </select>
                                                </div>
                                            ))}
                                        </div>
                                    </div>
                                </div>
                            )}

                            {/* Commit button — double-confirm */}
                            {(diffData.conflicts || []).length + pendingAuto > 0 && (
                                <div className="flex items-center gap-2 pt-1">
                                    {confirmStep === 0 && (
                                        <button
                                            onClick={handleCommit}
                                            className="btn-secondary text-[11px] py-1.5 px-3"
                                        >
                                            Write Sync
                                        </button>
                                    )}
                                    {confirmStep === 1 && (
                                        <>
                                            <span className="text-amber2 text-[11px]">
                                                This will modify both PC DB and USB XML.
                                            </span>
                                            <button
                                                onClick={handleCommit}
                                                className="btn-secondary text-[11px] py-1.5 px-3"
                                            >
                                                Confirm
                                            </button>
                                            <button
                                                onClick={() => setConfirmStep(0)}
                                                className="text-[10px] text-ink-muted hover:text-ink-secondary"
                                            >
                                                Cancel
                                            </button>
                                        </>
                                    )}
                                    {confirmStep === 2 && (
                                        <>
                                            <span className="text-bad text-[11px] font-semibold">
                                                Last chance — this cannot be undone.
                                            </span>
                                            <button
                                                onClick={handleCommit}
                                                disabled={committing}
                                                className="btn-primary text-[11px] py-1.5 px-3 flex items-center gap-1.5"
                                            >
                                                {committing ? (
                                                    <Loader2 size={11} className="animate-spin" />
                                                ) : null}
                                                Write Now
                                            </button>
                                            <button
                                                onClick={() => setConfirmStep(0)}
                                                className="text-[10px] text-ink-muted hover:text-ink-secondary"
                                            >
                                                Cancel
                                            </button>
                                        </>
                                    )}
                                </div>
                            )}

                            {(diffData.conflicts || []).length === 0 && (
                                <p className="text-ok text-[11px]">
                                    {pendingAuto > 0
                                        ? `No conflicts — ${pendingAuto} count(s) changed on one side only; Write Sync copies them to the other side.`
                                        : 'Nothing to write — PC and stick counts are equal.'}
                                </p>
                            )}
                        </>
                    )}
                </div>
            )}
        </div>
    );
};

export default PlayCountSync;
