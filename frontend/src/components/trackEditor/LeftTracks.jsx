import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { inTurn } from './useLostEdits';

const CONTROLS = 'button, [tabindex="0"]';

/** Names the tracks, nothing else: their edits stay stored. */
const LeftTracksDialog = ({ rows, onClose }) => {
    const boxRef = useRef(null);
    useEffect(() => boxRef.current?.focus(), []);

    const onKeyDown = (e) => {
        if (e.key === 'Escape') {
            e.stopPropagation();
            onClose();
            return;
        }
        if (e.key !== 'Tab') return;
        // The focus stays in here.
        const all = [...boxRef.current.querySelectorAll(CONTROLS)];
        const at = all.indexOf(document.activeElement);
        e.preventDefault();
        const next = e.shiftKey ? (at > 0 ? at - 1 : all.length - 1) : (at + 1) % all.length;
        all[next]?.focus();
    };

    return createPortal(
        <div
            className="fixed inset-0 z-[200] flex items-center justify-center bg-black/60"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose();
            }}
        >
            <div
                ref={boxRef}
                role="dialog"
                aria-modal="true"
                aria-label="Tracks with edits that are no longer in the library"
                tabIndex={-1}
                onKeyDown={onKeyDown}
                className="w-[36rem] max-w-[90vw] max-h-[70vh] flex flex-col bg-mx-shell border border-line rounded-mx-md shadow-2xl focus:outline-none"
            >
                <div className="shrink-0 px-4 pt-3 pb-2 flex items-start gap-3">
                    <div className="flex-1 min-w-0">
                        <h3 className="text-[13px] font-semibold text-ink-primary">
                            No longer in the library
                        </h3>
                        <p className="text-[11px] text-ink-secondary">
                            The cue edits of these tracks are kept in this app.
                        </p>
                    </div>
                    <button
                        type="button"
                        aria-label="Close"
                        onClick={onClose}
                        className="text-ink-secondary hover:text-ink-primary"
                    >
                        <X size={16} />
                    </button>
                </div>
                <ul
                    tabIndex={0}
                    aria-label="Tracks"
                    className="min-h-0 overflow-y-auto border-t border-line-subtle px-4 py-1 focus:outline-none"
                >
                    {rows.map((row) => (
                        <li key={row.content_id} className="py-1.5">
                            <div className="text-[12px] text-ink-primary truncate">
                                {[row.artist, row.title].filter(Boolean).join(' - ') ||
                                    `Track ${row.content_id}`}
                            </div>
                            <div className="text-[11px] font-mono text-ink-muted break-all">
                                {row.path || 'No file path stored'}
                            </div>
                        </li>
                    ))}
                </ul>
            </div>
        </div>,
        document.body
    );
};

/** Last line of the track list: how many stored edits have no track any more. */
const LeftTracks = ({ rows, active }) => {
    // `{ done }` while the list is open; `done` lets the next dialog of the page come.
    const [open, setOpen] = useState(null);
    const activeRef = useRef(active);
    useEffect(() => {
        activeRef.current = active;
        return () => {
            activeRef.current = false;
        };
    }, [active]);
    useEffect(() => () => open?.done(), [open]);
    // Else it would lie on top of another page.
    if (open && (!active || !rows.length)) setOpen(null);

    if (!rows.length) return null;
    const show = () => inTurn(() => activeRef.current && new Promise((done) => setOpen({ done })));
    return (
        <div className="h-6 shrink-0 px-[10px] flex items-center border-t border-line-subtle">
            <button
                type="button"
                onClick={show}
                className="text-[11px] text-ink-muted hover:text-ink-primary hover:underline"
            >
                {rows.length === 1
                    ? '1 track with edits is no longer in the library'
                    : `${rows.length} tracks with edits are no longer in the library`}
            </button>
            {open && <LeftTracksDialog rows={rows} onClose={() => setOpen(null)} />}
        </div>
    );
};

export default LeftTracks;
