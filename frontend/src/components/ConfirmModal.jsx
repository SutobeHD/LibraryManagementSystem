import React, { useState, useEffect, useCallback, useRef } from 'react';
import ReactDOM from 'react-dom';
import { X, Check, AlertTriangle } from 'lucide-react';
import { dialogKeyAction, tabTarget } from '../utils/dialogKeys';

// Module-level subscriber registry so a single mounted <ConfirmModalRoot />
// instance fields every confirmModal() call from anywhere in the app.
let pushRequest = null;
let dropRequest = null;
const pendingQueue = [];
let nextSeq = 0;

/**
 * Promise-based replacement for window.confirm().
 *
 *   const ok = await confirmModal({
 *     title: 'Delete file?',
 *     message: 'This cannot be undone.',
 *     confirmLabel: 'Delete',
 *     cancelLabel: 'Cancel',
 *     danger: true,
 *   });
 *
 * Resolves to true on confirm, false on cancel / Escape / click-outside.
 *
 * With `options` ([{ id, label, sub }]) the dialog shows a radio list preselected
 * to `defaultOption` and resolves to the chosen id instead of true.
 *
 * `defaultButton: 'cancel'` gives the focus and Enter to the cancel button, for a question
 * that comes up where Space or Enter is already in use.
 *
 * Aborting `signal` (AbortSignal) closes the dialog as if it was cancelled.
 *
 * With `discardLabel` there is a third button between the two; it resolves to 'discard'.
 */
export function confirmModal(opts = {}) {
    return new Promise((resolve) => {
        const req = {
            title: opts.title || 'Confirm',
            message: opts.message || '',
            confirmLabel: opts.confirmLabel || 'Confirm',
            cancelLabel: opts.cancelLabel || 'Cancel',
            discardLabel: opts.discardLabel || null,
            danger: !!opts.danger,
            defaultButton: opts.defaultButton === 'cancel' ? 'cancel' : 'confirm',
            options: Array.isArray(opts.options) && opts.options.length ? opts.options : null,
            defaultOption: opts.defaultOption ?? null,
            seq: ++nextSeq,
            resolve,
        };
        opts.signal?.addEventListener('abort', () => {
            resolve(false);
            dropRequest?.(req);
        });
        if (pushRequest) {
            pushRequest(req);
        } else {
            // Root not yet mounted — buffer until it is.
            pendingQueue.push(req);
        }
    });
}

const ConfirmDialog = ({ request, onDone }) => {
    const defaultBtnRef = useRef(null);
    const dialogRef = useRef(null);
    const [choice, setChoice] = useState(
        request.options?.some((o) => o.id === request.defaultOption)
            ? request.defaultOption
            : (request.options?.[0]?.id ?? null)
    );

    const handleConfirm = useCallback(() => {
        request.resolve(request.options ? choice : true);
        onDone();
    }, [request, choice, onDone]);

    const handleCancel = useCallback(() => {
        request.resolve(false);
        onDone();
    }, [request, onDone]);

    const handleDiscard = useCallback(() => {
        request.resolve('discard');
        onDone();
    }, [request, onDone]);

    useEffect(() => {
        const onKey = (e) => {
            if (e.key === 'Tab') {
                const next = tabTarget(dialogRef.current, document.activeElement, e.shiftKey);
                if (next) {
                    e.preventDefault();
                    next.focus();
                }
                return;
            }
            const action = dialogKeyAction(e, dialogRef.current, request.defaultButton);
            if (!action) return;
            e.stopPropagation();
            if (action === 'block') e.preventDefault();
            else if (action === 'cancel') handleCancel();
            else handleConfirm();
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [request, handleCancel, handleConfirm]);

    // Autofocus the default button so Enter / Space work without tabbing. Only when the
    // dialog opens: a changed radio choice must keep the focus on the radio list.
    useEffect(() => {
        const timer = setTimeout(() => defaultBtnRef.current?.focus(), 0);
        return () => clearTimeout(timer);
    }, []);

    const danger = request.danger;
    const confirmClasses = danger
        ? 'px-4 py-2 text-sm font-medium bg-red-500 hover:bg-red-600 text-white rounded-lg transition-colors flex items-center gap-2'
        : 'px-4 py-2 text-sm font-medium bg-amber2 hover:bg-amber2 text-white rounded-lg transition-colors flex items-center gap-2';

    return (
        <div
            className="fixed inset-0 z-[300] flex items-center justify-center bg-black/60 backdrop-blur-sm animate-fade-in"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) handleCancel();
            }}
        >
            <div
                ref={dialogRef}
                className="bg-mx-shell border border-white/10 rounded-xl p-6 w-[28rem] max-w-[90vw] shadow-2xl scale-100 animate-in fade-in zoom-in duration-200"
            >
                <div className="flex justify-between items-center mb-4">
                    <div className="flex items-center gap-2">
                        {danger && <AlertTriangle size={18} className="text-red-400" />}
                        <h3 className="text-lg font-bold text-white">{request.title}</h3>
                    </div>
                    <button
                        onClick={handleCancel}
                        className="text-ink-secondary hover:text-white"
                        aria-label="Close"
                    >
                        <X size={20} />
                    </button>
                </div>
                {request.message && (
                    <p
                        className={`text-sm text-ink-secondary whitespace-pre-wrap leading-relaxed ${
                            request.options ? 'mb-3' : 'mb-6'
                        }`}
                    >
                        {request.message}
                    </p>
                )}
                {request.options && (
                    <div className="mb-6 space-y-1.5">
                        {request.options.map((opt) => {
                            const on = opt.id === choice;
                            return (
                                <label
                                    key={opt.id}
                                    className={`flex items-start gap-3 px-3 py-2 rounded-xl border cursor-pointer transition-colors ${
                                        on
                                            ? 'bg-amber2/10 border-amber2/50'
                                            : 'bg-mx-card/40 border-white/5 hover:border-amber2/30'
                                    }`}
                                >
                                    <input
                                        type="radio"
                                        name="confirm-modal-option"
                                        checked={on}
                                        onChange={() => setChoice(opt.id)}
                                        className="accent-amber2 mt-1"
                                    />
                                    <span className="flex-1 min-w-0">
                                        <span
                                            className={`block text-sm font-bold ${on ? 'text-white' : 'text-ink-secondary'}`}
                                        >
                                            {opt.label}
                                        </span>
                                        {opt.sub && (
                                            <span className="block text-xs text-ink-muted mt-0.5 leading-relaxed">
                                                {opt.sub}
                                            </span>
                                        )}
                                    </span>
                                </label>
                            );
                        })}
                    </div>
                )}
                <div className="flex justify-end gap-3">
                    <button
                        ref={request.defaultButton === 'cancel' ? defaultBtnRef : null}
                        onClick={handleCancel}
                        className="px-4 py-2 text-sm font-medium text-ink-secondary hover:text-white transition-colors"
                    >
                        {request.cancelLabel}
                    </button>
                    {request.discardLabel && (
                        <button
                            onClick={handleDiscard}
                            className="px-4 py-2 text-sm font-medium text-red-400 border border-red-500/40 hover:bg-red-500/10 rounded-lg transition-colors"
                        >
                            {request.discardLabel}
                        </button>
                    )}
                    <button
                        ref={request.defaultButton === 'confirm' ? defaultBtnRef : null}
                        onClick={handleConfirm}
                        className={confirmClasses}
                    >
                        <Check size={16} /> {request.confirmLabel}
                    </button>
                </div>
            </div>
        </div>
    );
};

/**
 * Singleton portal host. Mount once near the app root (next to <Toaster />).
 * Maintains a FIFO of pending requests so back-to-back confirmModal() calls
 * never collide visually — only the head of the queue is rendered.
 */
export const ConfirmModalRoot = () => {
    const [queue, setQueue] = useState([]);

    useEffect(() => {
        pushRequest = (req) => setQueue((q) => [...q, req]);
        dropRequest = (req) => setQueue((q) => q.filter((r) => r !== req));
        // Drain anything that was requested before the root mounted.
        if (pendingQueue.length) {
            setQueue((q) => [...q, ...pendingQueue.splice(0)]);
        }
        return () => {
            pushRequest = null;
            dropRequest = null;
        };
    }, []);

    if (queue.length === 0) return null;

    const current = queue[0];
    const handleDone = () => setQueue((q) => q.slice(1));

    return ReactDOM.createPortal(
        <ConfirmDialog key={current.seq} request={current} onDone={handleDone} />,
        document.body
    );
};

export default ConfirmDialog;
