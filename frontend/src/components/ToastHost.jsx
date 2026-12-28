import { isValidElement, useCallback, useEffect, useRef, useState } from 'react';
import toast, { resolveValue } from 'react-hot-toast';
import { AlertCircle, AlertTriangle, CheckCircle, Info, Loader2, X } from 'lucide-react';
import { useToastStack } from '../hooks/useToastStack';
import { levelOf, plainText, splitVisible } from '../utils/toastRules';
import { TOAST_COPIED_MS } from '../config/constants';

const LEVELS = {
    success: { Icon: CheckCircle, edge: 'border-l-ok', ink: 'text-ok' },
    info: { Icon: Info, edge: 'border-l-info', ink: 'text-info' },
    warning: { Icon: AlertTriangle, edge: 'border-l-amber2', ink: 'text-amber2' },
    error: { Icon: AlertCircle, edge: 'border-l-bad', ink: 'text-bad' },
    loading: { Icon: Loader2, edge: 'border-l-ink-secondary', ink: 'text-ink-secondary' },
};

const FOCUS_RING =
    'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-amber2';

// A removed node sends no mouseleave; the browser corrects `:hover` shortly after.
const HOVER_RECHECK_MS = 100;

const messageContent = (box) => {
    const content = resolveValue(box.message, box);
    if (isValidElement(content) || content == null) return content;
    return plainText(content) ?? 'Unknown error';
};

const COPY_LABELS = { idle: 'Copy', done: 'Copied', failed: 'Copy failed' };

/** Fold-out under the message: plain text for a bug report, with a button to copy it. */
const ToastDetails = ({ text }) => {
    const [state, setState] = useState('idle');

    useEffect(() => {
        if (state === 'idle') return undefined;
        const timer = setTimeout(() => setState('idle'), TOAST_COPIED_MS);
        return () => clearTimeout(timer);
    }, [state]);

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(text);
            setState('done');
        } catch (err) {
            console.error('[ToastHost] clipboard write failed', err);
            setState('failed');
        }
    };

    return (
        <details data-toast-details className="mt-1 text-xs text-ink-secondary">
            <summary
                className={`w-fit cursor-pointer rounded-mx-xs hover:text-ink-primary ${FOCUS_RING}`}
            >
                Details
            </summary>
            <pre className="mt-1.5 max-h-[40vh] select-text overflow-y-auto whitespace-pre-wrap rounded-mx-xs border border-line-subtle bg-mx-input p-2 font-mono text-[11px] leading-4 [overflow-wrap:anywhere]">
                {text}
            </pre>
            <button
                type="button"
                data-toast-copy
                onClick={copy}
                className={`mt-2 rounded-mx-xs border border-line-interactive bg-mx-card px-2.5 py-1 text-xs text-ink-primary hover:bg-mx-hover ${FOCUS_RING}`}
            >
                <span aria-live="polite">{COPY_LABELS[state]}</span>
            </button>
        </details>
    );
};

const ToastBox = ({ box, onClose }) => {
    const level = levelOf(box);
    const { Icon, edge, ink } = LEVELS[level] ?? LEVELS.info;
    const isError = level === 'error';
    return (
        <div
            data-toast={level}
            className={`pointer-events-auto shrink-0 flex items-start gap-2 bg-mx-panel border border-line border-l-[3px] ${edge} rounded-mx-sm py-2 pl-3 pr-2 text-[13px] leading-5 text-ink-primary shadow-mx-md motion-safe:animate-toast-in`}
        >
            <span className={`flex h-5 w-4 shrink-0 items-center justify-center ${ink}`}>
                {box.icon ?? (
                    <Icon
                        size={15}
                        aria-hidden="true"
                        className={level === 'loading' ? 'motion-safe:animate-spin' : ''}
                    />
                )}
            </span>
            <div className="min-w-0 flex-1">
                <div
                    role={isError ? 'alert' : 'status'}
                    aria-live={isError ? 'assertive' : 'polite'}
                    className="max-h-[40vh] overflow-y-auto whitespace-pre-line [overflow-wrap:anywhere]"
                >
                    {messageContent(box)}
                </div>
                {typeof box.details === 'string' && <ToastDetails text={box.details} />}
            </div>
            {box.count > 1 && (
                <span
                    data-toast-count={box.count}
                    className={`shrink-0 font-mono text-xxs border border-line rounded-mx-xs px-1 mt-0.5 ${ink}`}
                >
                    &times;&nbsp;{box.count}
                </span>
            )}
            <button
                type="button"
                data-toast-close
                aria-label="Close message"
                onClick={(event) => onClose(box.id, event.currentTarget)}
                className={`shrink-0 -my-0.5 rounded-mx-xs p-[5px] text-ink-secondary hover:text-ink-primary ${FOCUS_RING}`}
            >
                <X size={14} aria-hidden="true" />
            </button>
        </div>
    );
};

/**
 * The one place for all short messages: top right, below the 40 px bar with the window
 * buttons. Mount once, outside of the app tree.
 */
export const ToastHost = () => {
    const { toasts, hold } = useToastStack();
    const [expanded, setExpanded] = useState(false);
    const stackRef = useRef(null);
    const reasons = useRef({ hover: false, focus: false });

    const holdFor = useCallback(
        (change) => {
            Object.assign(reasons.current, change);
            hold(reasons.current.hover || reasons.current.focus);
        },
        [hold]
    );

    const split = splitVisible(toasts);
    const canExpand = split.hidden.length > 0;
    const visible = expanded ? [...split.visible, ...split.hidden] : split.visible;
    const shownIds = visible.map((box) => box.id).join();

    useEffect(() => {
        if (!canExpand) setExpanded(false);
    }, [canExpand]);

    // The box under the pointer or with the focus may just have gone.
    useEffect(() => {
        const timer = setTimeout(() => {
            const stack = stackRef.current;
            holdFor({
                hover: Boolean(stack?.matches(':hover')),
                focus: Boolean(document.hasFocus() && stack?.querySelector(':focus-visible')),
            });
        }, HOVER_RECHECK_MS);
        return () => clearTimeout(timer);
    }, [shownIds, holdFor]);

    const close = (id, button) => {
        if (button.matches(':focus-visible')) {
            const buttons = [...stackRef.current.querySelectorAll('[data-toast-close]')];
            const at = buttons.indexOf(button);
            (buttons[at + 1] ?? buttons[at - 1])?.focus();
        }
        toast.dismiss(id);
    };

    if (!toasts.length) return null;
    return (
        <div
            ref={stackRef}
            data-toast-stack
            onMouseEnter={() => holdFor({ hover: true })}
            onMouseLeave={() => holdFor({ hover: false })}
            // Only keyboard focus: a mouse click on "N more" must not stop the time for good.
            onFocus={(event) => holdFor({ focus: event.target.matches(':focus-visible') })}
            onBlur={(event) => {
                if (!event.currentTarget.contains(event.relatedTarget)) holdFor({ focus: false });
            }}
            // An open dialog takes Enter on the window as "confirm"; here it presses the button.
            onKeyDown={(event) => {
                if (event.key === 'Enter' || event.key === ' ') event.stopPropagation();
            }}
            className="fixed top-10 right-0 z-[9999] flex max-h-[calc(100vh-40px)] w-[min(384px,100vw)] flex-col gap-2 overflow-y-auto px-3 pb-3 pt-2 pointer-events-none"
        >
            {visible.map((box) => (
                <ToastBox key={box.boxKey ?? box.id} box={box} onClose={close} />
            ))}
            {canExpand && (
                <button
                    type="button"
                    data-toast-more
                    aria-expanded={expanded}
                    onClick={() => setExpanded(!expanded)}
                    className={`pointer-events-auto shrink-0 self-end rounded-mx-sm border border-line bg-mx-card px-2.5 py-0.5 text-xs text-ink-secondary hover:bg-mx-hover hover:text-ink-primary ${FOCUS_RING}`}
                >
                    {expanded ? 'Show less' : `${split.hidden.length} more`}
                </button>
            )}
        </div>
    );
};
