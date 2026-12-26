/**
 * FileTypeRepairCard: one-time repair of AIFF tracks that earlier versions of this app
 * stored with FileType 6 (Rekordbox uses 12).
 *
 * Backend: app/filetype_repair.py, /api/library/format-swap/file-type-repair. A run is a
 * background job (about 0.1 s per track); a reload picks a running one up again.
 * The card is absent without anything to repair or undo, and for an XML library.
 *
 * Props: busy (a format conversion runs).
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, CheckCircle2, Loader2, Undo2, Wrench } from 'lucide-react';
import api from '../../api/api';
import {
    FILE_TYPE_REPAIR_START_TIMEOUT_MS,
    FILE_TYPE_REPAIR_TRIAL_COUNT,
} from '../../config/constants';
import { useTaskPolling } from '../../hooks/useTaskPolling';
import { confirmModal } from '../ConfirmModal';
import { useToast } from '../ToastContext';
import {
    introText,
    isCardVisible,
    isJobRunning,
    progressText,
    repairButtons,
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
    const [job, setJob] = useState(null);
    const [starting, setStarting] = useState(false);
    // State lands a render later, a second click can come before that.
    const startingRef = useRef(false);
    const running = isJobRunning(job);

    const load = useCallback(async () => {
        try {
            const { data } = await api.get(ENDPOINT);
            setScan(data);
            setJob(data.job ?? null);
        } catch (err) {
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
        if (isJobRunning(polled.job)) setJob(polled.job);
        // Finished, or gone because the server restarted: ask for the new counts.
        else load();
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

    if (!isCardVisible(scan, job)) return null;

    const locked = running || starting || busy;
    const batch = scan?.last_batch?.can_undo ? scan.last_batch : null;
    const result = job?.finished ? resultLine(job) : null;

    return (
        <div className="mx-card p-5 space-y-3">
            <h2 className="text-[14px] font-semibold flex items-center gap-2">
                <Wrench size={14} className="text-amber2" />
                AIFF type code
            </h2>
            {!running && (
                <p className="text-tiny text-ink-secondary leading-relaxed">
                    {introText(scan.to_repair)}
                </p>
            )}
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
                {repairButtons(scan?.to_repair, FILE_TYPE_REPAIR_TRIAL_COUNT).map((b) => (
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
                {batch && (
                    <button
                        className={BUTTON}
                        disabled={locked}
                        title={`Set the last ${batch.count.toLocaleString('en-US')} repaired tracks back`}
                        onClick={() =>
                            start(undoConfirm(batch.count), `${ENDPOINT}/${batch.id}/undo`)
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
