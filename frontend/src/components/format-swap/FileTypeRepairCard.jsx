/**
 * FileTypeRepairCard: one-time repair of AIFF tracks that earlier versions of this app
 * stored with FileType 6 (Rekordbox uses 12).
 *
 * Backend: app/filetype_repair.py, /api/library/format-swap/file-type-repair. A run is a
 * background job (about 0.2 s per track); a reload picks a running one up again.
 * The card is absent without anything to repair or undo, and for an XML library.
 *
 * Props: busy (a format conversion runs).
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Loader2, RefreshCw, Undo2, Wrench } from 'lucide-react';
import api from '../../api/api';
import {
    FILE_TYPE_REPAIR_START_TIMEOUT_MS,
    FILE_TYPE_REPAIR_TRIAL_COUNT,
} from '../../config/constants';
import { useTaskPolling } from '../../hooks/useTaskPolling';
import { confirmModal } from '../ConfirmModal';
import { useToast } from '../ToastContext';
import {
    COUNTS,
    afterPoll,
    cardContent,
    isCardVisible,
    isJobRunning,
    progressText,
    repairConfirm,
    resultLine,
    undoConfirm,
} from './fileTypeRepair';

const ENDPOINT = '/api/library/format-swap/file-type-repair';
const JOB_ENDPOINT = `${ENDPOINT}/job`;
const BUTTON =
    'px-3 py-2 text-tiny font-medium bg-amber2/10 hover:bg-amber2/20 disabled:opacity-40 border border-amber2/30 rounded-mx-sm transition-colors';

const FileTypeRepairCard = ({ busy }) => {
    const toast = useToast();
    const [scan, setScan] = useState(null);
    const [counts, setCounts] = useState(COUNTS.CURRENT);
    const [job, setJob] = useState(null);
    const [starting, setStarting] = useState(false);
    // State lands a render later, a second click can come before that.
    const startingRef = useRef(false);
    const running = isJobRunning(job);

    const load = useCallback(async () => {
        setCounts(COUNTS.LOADING);
        try {
            const { data } = await api.get(ENDPOINT);
            setScan(data);
            setJob(data.job ?? null);
            setCounts(COUNTS.CURRENT);
        } catch (err) {
            setCounts(COUNTS.FAILED);
            console.warn('[FileTypeRepair] check failed', err);
        }
    }, []);

    useEffect(() => {
        load();
    }, [load]);

    const { data: polled } = useTaskPolling(running ? JOB_ENDPOINT : null, {
        isActive: (data) => isJobRunning(data?.job),
    });
    useEffect(() => {
        if (!polled) return;
        const next = afterPoll(polled);
        setJob(next.job);
        if (next.reload) load();
    }, [polled, load]);

    const start = async (question, url, body) => {
        if (startingRef.current) return;
        startingRef.current = true;
        setStarting(true);
        try {
            if (!(await confirmModal(question))) return;
            const { data } = await api.post(url, body, {
                timeout: FILE_TYPE_REPAIR_START_TIMEOUT_MS,
            });
            setJob(data.job);
        } catch (err) {
            console.error('[FileTypeRepair] start failed', err);
            toast.error(err.response?.data?.detail || err.message);
            // The numbers can be old, or the run started although the answer got lost.
            load();
        } finally {
            startingRef.current = false;
            setStarting(false);
        }
    };

    if (!isCardVisible(scan, job, counts)) return null;

    // A start while the counts load would lose its job to their answer.
    const locked = running || starting || busy || counts === COUNTS.LOADING;
    const { text, repair, undo, retry } = cardContent(
        scan,
        job,
        counts,
        FILE_TYPE_REPAIR_TRIAL_COUNT
    );
    const result = job?.finished ? resultLine(job) : null;

    return (
        <div className="mx-card p-5 space-y-3">
            <h2 className="text-[14px] font-semibold flex items-center gap-2">
                <Wrench size={14} className="text-amber2" />
                AIFF type code
            </h2>
            {text && <p className="text-tiny text-ink-secondary leading-relaxed">{text}</p>}
            {running && (
                <p className="text-tiny text-ink-secondary flex items-center gap-1.5" role="status">
                    <Loader2 size={12} className="animate-spin text-amber2" />
                    {progressText(job)}. Keep Rekordbox closed until this is finished.
                </p>
            )}
            {result && (
                <p className="text-tiny text-ink-secondary flex items-start gap-1.5" role="status">
                    {result.ok ? (
                        <CheckCircle2 size={12} className="text-ok shrink-0 mt-0.5" />
                    ) : (
                        <AlertTriangle size={12} className="text-amber2 shrink-0 mt-0.5" />
                    )}
                    <span className="min-w-0 break-words">{result.text}</span>
                </p>
            )}
            <div className="flex flex-wrap items-center gap-2">
                {repair.map((b) => (
                    <button
                        key={b.label}
                        className={BUTTON}
                        disabled={locked}
                        onClick={() =>
                            start(
                                repairConfirm(b.count),
                                ENDPOINT,
                                b.limit ? { limit: b.limit } : {}
                            )
                        }
                    >
                        {b.label}
                    </button>
                ))}
                {retry && (
                    <button className={BUTTON} disabled={locked} onClick={load}>
                        <RefreshCw size={12} className="inline mr-1.5" />
                        Count again
                    </button>
                )}
                {undo && (
                    <button
                        className={BUTTON}
                        disabled={locked}
                        title={`Set the last ${undo.count.toLocaleString('en-US')} repaired tracks back`}
                        onClick={() =>
                            start(undoConfirm(undo.count), `${ENDPOINT}/${undo.id}/undo`)
                        }
                    >
                        <Undo2 size={12} className="inline mr-1.5" />
                        Undo
                    </button>
                )}
            </div>
        </div>
    );
};

export default FileTypeRepairCard;
