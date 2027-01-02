import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { SEVERAL_TEMPOS, formatBpm, parseBpm } from './gridModel.js';
import { Action, Separator, Toggle } from './TransportBar';

const SHIFTS_MS = [-10, -1, 1, 10];
const HOLD_DELAY_MS = 400;
const HOLD_STEP_MS = 80;

/** One step per press, more while it is held; `onRelease` when it is let go. */
const ShiftButton = ({ ms, disabled, onShift, onRelease }) => {
    const timerRef = useRef(null);
    const actionsRef = useRef({ onShift, onRelease });
    useEffect(() => {
        actionsRef.current = { onShift, onRelease };
    });
    const stop = useCallback(() => {
        if (timerRef.current === null) return;
        clearTimeout(timerRef.current);
        timerRef.current = null;
        actionsRef.current.onRelease();
    }, []);
    // A button that is switched off or goes away gets no pointerup.
    useEffect(() => {
        if (disabled) stop();
        return stop;
    }, [disabled, stop]);

    const press = (e) => {
        if (e.button !== 0 || disabled) return;
        e.currentTarget.setPointerCapture(e.pointerId);
        const repeat = () => {
            actionsRef.current.onShift(ms);
            timerRef.current = setTimeout(repeat, HOLD_STEP_MS);
        };
        clearTimeout(timerRef.current);
        onShift(ms);
        timerRef.current = setTimeout(repeat, HOLD_DELAY_MS);
    };
    const size = Math.abs(ms);
    const side = ms < 0 ? 'earlier' : 'later';
    const keys = size === 10 ? ` (Alt+${ms < 0 ? 'Left' : 'Right'})` : '';
    return (
        <Action
            title={`Move the whole grid ${size} ms ${side}${keys}. Hold to go on.`}
            disabled={disabled}
            onPointerDown={press}
            onPointerUp={stop}
            onPointerCancel={stop}
            onLostPointerCapture={stop}
            // Pressed by a screen reader: no pointer.
            onClick={(e) => {
                if (e.detail !== 0) return;
                onShift(ms);
                onRelease();
            }}
        >
            {ms > 0 ? `+${ms}` : ms}
        </Action>
    );
};

/**
 * Row for the beatgrid. `beats` is the shown grid, [] without one; `tempoAt(seconds)` its
 * BPM there, `trackBpm` that of the library for a new grid. `locked` while nothing can be
 * edited. `onShift(ms)` are the steps of a held button, `onRelease` ends them;
 * `metronome` clicks along while the track plays. `onBpm(bpmX100)` and `onNewGrid(bpmX100)` get null for a text that is no number.
 */
const GridBar = ({
    beats,
    severalTempos,
    tempoAt,
    trackBpm,
    playhead,
    locked,
    canDiscard,
    metronome,
    onShift,
    onRelease,
    onBpm,
    onScale,
    onNewGrid,
    onToPlayhead,
    onFirstBeat,
    onMetronome,
    onDiscard,
}) => {
    // What is typed, null while the field shows the grid.
    const [draft, setDraft] = useState(null);
    const tempo = useSyncExternalStore(playhead.subscribe, () => tempoAt(playhead.getTime()));
    const hasGrid = beats.length > 0;
    const shown = hasGrid ? tempo : trackBpm;
    const text = draft ?? (shown > 0 ? formatBpm(shown * 100) : '');
    const noGrid = locked || !hasGrid;
    const noTempo = noGrid || severalTempos;
    const why = severalTempos ? SEVERAL_TEMPOS : '';

    const makeGrid = () => {
        if (onNewGrid(parseBpm(text))) setDraft(null);
    };
    const onKeyDown = (e) => {
        // The browser would go back a page.
        if (e.altKey && e.key.startsWith('Arrow')) e.preventDefault();
        if (e.key === 'Escape') {
            e.stopPropagation();
            setDraft(null);
        }
        if (e.key !== 'Enter') return;
        if (hasGrid) e.currentTarget.blur();
        else makeGrid();
    };
    const onBlur = () => {
        // Without a grid the text is for the button next to it.
        if (!hasGrid || draft === null) return;
        setDraft(null);
        onBpm(parseBpm(draft));
    };

    return (
        <div
            role="toolbar"
            aria-label="Beatgrid"
            className="h-8 shrink-0 px-[10px] flex items-center gap-2 bg-mx-shell border-t border-line-subtle overflow-x-auto"
        >
            <span className="text-[11px] text-ink-muted whitespace-nowrap">Grid ms</span>
            {SHIFTS_MS.map((ms) => (
                <ShiftButton
                    key={ms}
                    ms={ms}
                    disabled={noGrid}
                    onShift={onShift}
                    onRelease={onRelease}
                />
            ))}
            <Separator />
            <label className="flex items-center gap-1.5 text-[11px] text-ink-muted">
                BPM
                <input
                    type="text"
                    inputMode="decimal"
                    value={text}
                    disabled={locked || severalTempos}
                    title={why || 'BPM of the whole grid; the beat at the playhead stays'}
                    onChange={(e) => setDraft(e.target.value)}
                    onKeyDown={onKeyDown}
                    onBlur={onBlur}
                    className="w-[64px] h-[26px] px-1.5 bg-mx-input border border-line rounded-mx-sm font-mono text-[11px] text-ink-primary tabular-nums focus:outline-none focus:border-amber2 disabled:opacity-35"
                />
            </label>
            <Action
                title={why || 'Half the BPM: every second beat'}
                disabled={noTempo}
                onClick={() => onScale(0.5)}
            >
                /2
            </Action>
            <Action
                title={why || 'Twice the BPM: a beat in between'}
                disabled={noTempo}
                onClick={() => onScale(2)}
            >
                x2
            </Action>
            <Separator />
            {hasGrid ? (
                <Action
                    title="The nearest beat moves to the playhead and takes all others along. Switch Quantize off to put the playhead between two beats."
                    disabled={locked}
                    onClick={onToPlayhead}
                >
                    Grid to playhead
                </Action>
            ) : (
                <Action
                    title="An even grid of this BPM with the first beat of a bar at the playhead"
                    disabled={locked}
                    onClick={makeGrid}
                >
                    New grid at playhead
                </Action>
            )}
            <Action
                title="The beat nearest to the playhead becomes the first of its bar"
                disabled={noGrid}
                onClick={onFirstBeat}
            >
                This beat is 1
            </Action>
            <Separator />
            <Toggle
                on={metronome}
                onClick={onMetronome}
                title="A click on every beat while the track plays, the first of a bar higher"
            >
                Metronome
            </Toggle>
            <span className="flex-1" />
            <Action
                title="Back to the beatgrid of Rekordbox; cues and loops stay"
                disabled={!canDiscard}
                onClick={onDiscard}
            >
                Discard my grid edits
            </Action>
        </div>
    );
};

export default GridBar;
