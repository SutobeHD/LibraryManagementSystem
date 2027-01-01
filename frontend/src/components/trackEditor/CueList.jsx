import React from 'react';
import { Repeat, Trash2 } from 'lucide-react';
import { HOT_CUE_SLOTS } from './cueModel';
import { formatClock } from './editorModel';

/**
 * Memory cues and memory loops, plus hot cues past H that have no pad. A click jumps and
 * selects; the bin of the selected row removes it (`onRemove(id)`).
 */
const CueList = ({ markers, notice, locked, selectedId, onJump, onRemove }) => {
    const rows = markers.filter((m) => m.kind === 'memory' || m.slot >= HOT_CUE_SLOTS);
    return (
        <section className="w-[260px] shrink-0 flex flex-col border-r border-line-subtle">
            <h2 className="h-8 px-[10px] flex items-center text-[10px] font-bold uppercase tracking-wider text-ink-muted">
                Memory Cues &amp; Loops
            </h2>
            {rows.length === 0 ? (
                <p className="px-[10px] text-[11px] text-ink-muted">{notice}</p>
            ) : (
                <div className="flex-1 min-h-0 overflow-y-auto">
                    {rows.map((m) => {
                        const selected = m.id === selectedId;
                        return (
                            <div
                                key={m.id}
                                className={`h-6 flex items-center border-b border-line-subtle ${selected ? 'bg-mx-selected' : 'hover:bg-mx-hover'}`}
                            >
                                <button
                                    type="button"
                                    aria-pressed={selected}
                                    onClick={() => onJump(m)}
                                    className="flex-1 min-w-0 h-full pl-[10px] pr-1 flex items-center gap-2 text-left text-[11px]"
                                >
                                    <span className="w-3 shrink-0 flex justify-center font-semibold">
                                        {m.letter ? (
                                            <span style={{ color: m.color }}>{m.letter}</span>
                                        ) : (
                                            <span
                                                className="block w-0 h-0 border-x-[4px] border-x-transparent border-b-[7px]"
                                                style={{ borderBottomColor: m.color }}
                                            />
                                        )}
                                    </span>
                                    <span className="font-mono text-ink-secondary shrink-0">
                                        {formatClock(m.start)}
                                    </span>
                                    {m.end !== null && (
                                        <span className="flex items-center gap-1 font-mono text-ink-muted shrink-0">
                                            <Repeat size={10} />
                                            {(m.end - m.start).toFixed(2)} s
                                        </span>
                                    )}
                                    <span className="truncate text-ink-primary">{m.name}</span>
                                </button>
                                {selected && !m.readonly && (
                                    <button
                                        type="button"
                                        title="Remove (Delete)"
                                        aria-label="Remove"
                                        disabled={locked}
                                        onClick={() => onRemove(m.id)}
                                        className="h-full px-2 text-ink-muted hover:text-bad disabled:opacity-35"
                                    >
                                        <Trash2 size={12} />
                                    </button>
                                )}
                            </div>
                        );
                    })}
                </div>
            )}
        </section>
    );
};

export default CueList;
