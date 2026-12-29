import React from 'react';
import { Repeat } from 'lucide-react';
import { slotLetter } from './cueMarkers';
import { formatClock } from './editorModel';

const PAD_COUNT = 8;

/** Hot cues A-H; a click jumps. */
const CuePads = ({ markers, notice, onJump }) => {
    const bySlot = new Map(markers.filter((m) => m.kind === 'hot').map((m) => [m.slot, m]));
    return (
        <section className="w-[300px] shrink-0 flex flex-col border-r border-line-subtle">
            <h2 className="h-8 px-[10px] flex items-center justify-between text-[10px] font-bold uppercase tracking-wider text-ink-muted">
                Hot Cues
                {bySlot.size === 0 && (
                    <span className="font-normal normal-case tracking-normal">{notice}</span>
                )}
            </h2>
            <div className="flex-1 min-h-0 grid grid-cols-4 grid-rows-2 gap-[6px] px-[10px] pb-[10px]">
                {Array.from({ length: PAD_COUNT }, (_, slot) => {
                    const m = bySlot.get(slot);
                    const letter = slotLetter(slot);
                    if (!m) {
                        return (
                            <div
                                key={slot}
                                className="rounded-mx-sm border border-dashed border-line-subtle p-[6px] text-[13px] font-semibold text-ink-placeholder"
                            >
                                {letter}
                            </div>
                        );
                    }
                    return (
                        <button
                            key={slot}
                            type="button"
                            onClick={() => onJump(m)}
                            title={`${letter}  ${m.name || formatClock(m.start)}  (key ${slot + 1})`}
                            className="relative min-w-0 rounded-mx-sm p-[6px] flex flex-col text-left hover:brightness-125 transition-[filter]"
                            style={{
                                borderLeft: `3px solid ${m.color}`,
                                background: `color-mix(in srgb, ${m.color} 11%, var(--mx-card))`,
                            }}
                        >
                            <span
                                className="text-[13px] font-semibold leading-none"
                                style={{ color: m.color }}
                            >
                                {letter}
                            </span>
                            {m.end !== null && (
                                <Repeat
                                    size={11}
                                    className="absolute top-[6px] right-[6px]"
                                    style={{ color: m.color }}
                                />
                            )}
                            <span className="mt-1 text-[11px] text-ink-primary truncate w-full">
                                {m.name}
                            </span>
                            <span className="mt-auto text-[10px] font-mono text-ink-secondary">
                                {formatClock(m.start)}
                            </span>
                        </button>
                    );
                })}
            </div>
        </section>
    );
};

export default CuePads;
