import React, { useSyncExternalStore } from 'react';
import { Minus, Pause, Play, Plus, SkipBack, SkipForward, Volume2 } from 'lucide-react';
import { formatBeats, formatClock } from './editorModel';
import { BEAT_LOOP_LENGTHS } from './loopModel';

const BUTTON =
    'h-[26px] px-[9px] rounded-mx-sm border text-[11px] flex items-center justify-center gap-1 disabled:opacity-35 disabled:pointer-events-none transition-colors';
const PLAIN = 'border-line bg-mx-card text-ink-primary hover:bg-mx-hover';
const ON = 'border-amber2-dim bg-amber2/15 text-amber2';

export const Separator = () => <span className="w-px h-[18px] bg-line-subtle" />;

// Subscribes on its own: the page does not re-render with the playhead.
const Clock = ({ playhead, duration }) => {
    const time = useSyncExternalStore(playhead.subscribe, playhead.getTime);
    return (
        <span className="font-mono text-[13px] text-ink-primary tabular-nums whitespace-nowrap">
            {formatClock(time)}
            <span className="text-ink-muted"> / {formatClock(duration)}</span>
        </span>
    );
};

export const Toggle = ({ on, onClick, title, children }) => (
    <button
        type="button"
        aria-pressed={on}
        title={title}
        onClick={onClick}
        className={`${BUTTON} ${on ? ON : PLAIN}`}
    >
        {children}
    </button>
);

/** The rest of the props goes to the button. */
export const Action = ({ title, disabled, children, ...handlers }) => (
    <button
        type="button"
        title={title}
        disabled={disabled}
        className={`${BUTTON} ${PLAIN} whitespace-nowrap`}
        {...handlers}
    >
        {children}
    </button>
);

/**
 * In, Out and Loop, and the loop of a fixed number of beats. `loop` as in loopModel.js;
 * `hasBeats` is false without a beatgrid, which the beat loop needs.
 */
const LoopControls = ({
    loop,
    ready,
    hasBeats,
    beatLength,
    onLoopIn,
    onLoopOut,
    onLoop,
    onBeatLength,
    onBeatLoop,
    onResize,
}) => {
    const off = !ready || !hasBeats;
    const why = hasBeats ? '' : ' - needs a beatgrid';
    return (
        <>
            <Action title="Loop start at the playhead (I)" disabled={!ready} onClick={onLoopIn}>
                In
            </Action>
            <Action title="Loop end at the playhead (O)" disabled={!ready} onClick={onLoopOut}>
                Out
            </Action>
            <Toggle on={loop.on} onClick={onLoop} title="Repeat between In and Out (L)">
                Loop
            </Toggle>
            <Separator />
            <span className="text-[11px] text-ink-muted whitespace-nowrap">Beat loop</span>
            <Action title={`Half the length${why}`} disabled={off} onClick={() => onResize(-1)}>
                /2
            </Action>
            <select
                value={beatLength}
                disabled={off}
                aria-label="Beat loop length"
                title={`Length of the beat loop${why}`}
                onChange={(e) => {
                    onBeatLength(Number(e.target.value));
                    // Gives the keys back to the page.
                    e.currentTarget.blur();
                }}
                className="w-[80px] h-[26px] px-1 bg-mx-input border border-line rounded-mx-sm text-[11px] text-ink-primary focus:outline-none focus:border-amber2 disabled:opacity-35"
            >
                {BEAT_LOOP_LENGTHS.map((n) => (
                    <option key={n} value={n}>
                        {formatBeats(n)}
                    </option>
                ))}
            </select>
            <Action title={`Twice the length${why}`} disabled={off} onClick={() => onResize(1)}>
                x2
            </Action>
            <Action
                title={`Loop this many beats from the playhead${why}`}
                disabled={off}
                onClick={onBeatLoop}
            >
                Set
            </Action>
        </>
    );
};

const TransportBar = ({
    playhead,
    duration,
    playing,
    ready,
    hasPrevious,
    hasNext,
    volume,
    quantize,
    follow,
    gridOpen,
    zoom,
    canZoomOut,
    canZoomIn,
    onPrevious,
    onNext,
    onToggle,
    onVolume,
    onQuantize,
    onFollow,
    onGrid,
    onZoom,
    locked,
    onMemory,
    ...loopProps
}) => (
    <div className="min-h-9 py-1 shrink-0 px-[10px] flex flex-wrap items-center gap-x-2 gap-y-1 bg-mx-shell border-y border-line-subtle">
        <button
            type="button"
            title="Previous track (Page Up)"
            disabled={!hasPrevious}
            onClick={onPrevious}
            className={`${BUTTON} ${PLAIN}`}
        >
            <SkipBack size={12} />
        </button>
        <button
            type="button"
            title={playing ? 'Pause (Space)' : 'Play (Space)'}
            aria-label={playing ? 'Pause' : 'Play'}
            disabled={!ready}
            onClick={onToggle}
            className="h-[26px] w-[34px] rounded-mx-sm bg-amber2 hover:bg-amber2-hover text-mx-deepest flex items-center justify-center disabled:opacity-35 disabled:pointer-events-none"
        >
            {playing ? (
                <Pause size={14} className="fill-current" />
            ) : (
                <Play size={14} className="fill-current" />
            )}
        </button>
        <button
            type="button"
            title="Next track (Page Down)"
            disabled={!hasNext}
            onClick={onNext}
            className={`${BUTTON} ${PLAIN}`}
        >
            <SkipForward size={12} />
        </button>
        <Separator />
        <Clock playhead={playhead} duration={duration} />
        <Separator />
        <Volume2 size={13} className="text-ink-muted" />
        <input
            type="range"
            min="0"
            max="1"
            step="0.01"
            value={volume}
            aria-label="Volume"
            title={`Volume ${Math.round(volume * 100)} %`}
            onChange={(e) => onVolume(parseFloat(e.target.value))}
            // Gives the arrow keys back to the wave.
            onPointerUp={(e) => e.currentTarget.blur()}
            className="w-[74px] accent-amber2"
        />
        <span className="flex-1" />
        <Toggle
            on={quantize}
            onClick={onQuantize}
            title="Clicks on the main waveform, new cues, loop points and moved cues land on the nearest beat (Q)"
        >
            Quantize
        </Toggle>
        <Toggle on={follow} onClick={onFollow} title="Keep the playhead in view while playing">
            Follow
        </Toggle>
        <Toggle on={gridOpen} onClick={onGrid} title="Show the row that edits the beatgrid">
            Grid
        </Toggle>
        <Separator />
        <button
            type="button"
            title="Zoom out (-)"
            disabled={!canZoomOut}
            onClick={() => onZoom(-1)}
            className={`${BUTTON} ${PLAIN}`}
        >
            <Minus size={12} />
        </button>
        <span className="w-[54px] text-center font-mono text-[11px] text-ink-secondary whitespace-nowrap">
            {zoom} px/s
        </span>
        <button
            type="button"
            title="Zoom in (+)"
            disabled={!canZoomIn}
            onClick={() => onZoom(1)}
            className={`${BUTTON} ${PLAIN}`}
        >
            <Plus size={12} />
        </button>
        <Separator />
        <LoopControls ready={ready} {...loopProps} />
        <Separator />
        <Action
            title="Memory cue at the playhead; the loop while one is on (M)"
            disabled={!ready || locked}
            onClick={onMemory}
        >
            <Plus size={12} />
            Memory cue
        </Action>
    </div>
);

export default TransportBar;
