import React from 'react';
import { Repeat } from 'lucide-react';
import ActiveLoopBadge from './ActiveLoopBadge';
import CueNameField from './CueNameField';
import { HOT_CUE_SLOTS, slotLetter } from './cueModel';
import { activeLoopHint } from './cueMenus';
import { formatBeats, formatClock } from './editorModel';
import { loopBeats } from './loopModel';
import { useCueClicks } from './useCueClicks';

/**
 * Hot cues A-H. A click jumps to the cue (`onJump`) or sets an empty pad (`onSet(slot)`),
 * Shift+click clears it (`onClear(slot)`), a double click renames it (`onRename(id)`), a
 * right click opens its menu (`onMenu(event, marker)`). `beats`: the grid, for the length
 * of a loop. `renaming`: the cue whose name is a field, `{ id, name, onSave, onCancel }`.
 */
const CuePads = ({
    markers,
    beats,
    notice,
    locked,
    selectedId,
    renaming,
    onJump,
    onSet,
    onClear,
    onRename,
    onMenu,
}) => {
    const clicks = useCueClicks(onRename);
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
                {Array.from({ length: HOT_CUE_SLOTS }, (_, slot) => {
                    const m = bySlot.get(slot);
                    const letter = slotLetter(slot);
                    if (!m) {
                        return (
                            <button
                                key={slot}
                                type="button"
                                disabled={locked}
                                {...clicks(null, () => onSet(slot))}
                                title={`Set hot cue ${letter} at the playhead (key ${slot + 1})`}
                                className="rounded-mx-sm border border-dashed border-line-subtle p-[6px] flex items-start text-[13px] leading-none font-semibold text-ink-placeholder enabled:hover:bg-mx-hover enabled:hover:text-ink-secondary transition-colors"
                            >
                                {letter}
                            </button>
                        );
                    }
                    const length =
                        m.end === null ? null : loopBeats(beats, { in: m.start, out: m.end });
                    const isRenamed = m.id === renaming?.id;
                    // A field inside of a button would press it with Space.
                    const Pad = isRenamed ? 'div' : 'button';
                    const actions = isRenamed
                        ? {}
                        : {
                              type: 'button',
                              'aria-pressed': m.id === selectedId,
                              onContextMenu: (e) => onMenu(e, m),
                              title: `${letter}  ${[m.name || formatClock(m.start), activeLoopHint(m)].filter(Boolean).join('  ')}  (key ${slot + 1}, Shift clears, double click renames)`,
                              ...clicks(m.id, (e) => (e.shiftKey ? onClear(slot) : onJump(m))),
                          };
                    return (
                        <Pad
                            key={slot}
                            {...actions}
                            className={`relative min-w-0 rounded-mx-sm p-[6px] flex flex-col text-left ${isRenamed ? 'ring-1 ring-ink-secondary' : 'aria-pressed:ring-1 aria-pressed:ring-ink-secondary hover:brightness-125 transition-[filter]'}`}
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
                            <ActiveLoopBadge
                                marker={m}
                                className="absolute top-[4px] right-[4px]"
                            />
                            {m.end !== null && !activeLoopHint(m) && (
                                <Repeat
                                    size={11}
                                    className="absolute top-[6px] right-[6px]"
                                    style={{ color: m.color }}
                                />
                            )}
                            {isRenamed ? (
                                <CueNameField {...renaming} />
                            ) : (
                                <span className="mt-1 text-[11px] text-ink-primary truncate w-full">
                                    {m.name}
                                </span>
                            )}
                            {length !== null && (
                                <span className="text-[10px] text-ink-muted truncate w-full">
                                    {formatBeats(length)}
                                </span>
                            )}
                            <span className="mt-auto text-[10px] font-mono text-ink-secondary">
                                {formatClock(m.start)}
                            </span>
                        </Pad>
                    );
                })}
            </div>
        </section>
    );
};

export default CuePads;
