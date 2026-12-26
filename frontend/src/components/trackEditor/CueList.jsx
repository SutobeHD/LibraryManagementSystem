import React from 'react';
import { Repeat } from 'lucide-react';
import { formatClock } from './editorModel';

const PAD_COUNT = 8;

/** Memory cues and memory loops, plus hot cues past H that have no pad; a click jumps. */
const CueList = ({ markers, notice, onJump }) => {
    const rows = markers.filter((m) => m.kind === 'memory' || m.slot >= PAD_COUNT);
    return (
        <section className="w-[260px] shrink-0 flex flex-col border-r border-line-subtle">
            <h2 className="h-8 px-[10px] flex items-center text-[10px] font-bold uppercase tracking-wider text-ink-muted">
                Memory Cues &amp; Loops
            </h2>
            {rows.length === 0 ? (
                <p className="px-[10px] text-[11px] text-ink-muted">{notice}</p>
            ) : (
                <div className="flex-1 min-h-0 overflow-y-auto">
                    {rows.map((m) => (
                        <button
                            key={m.id}
                            type="button"
                            onClick={() => onJump(m)}
                            className="w-full h-6 px-[10px] flex items-center gap-2 text-left text-[11px] hover:bg-mx-hover"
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
                    ))}
                </div>
            )}
        </section>
    );
};

export default CueList;
