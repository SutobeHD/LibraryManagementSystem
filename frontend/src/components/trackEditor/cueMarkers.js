import { HOT_CUE_COLORS } from '../../audio/dawState/helpers.js';
import { slotLetter } from './cueModel.js';
import { makeDraggable } from './markerDrag.js';

// Cues and loops as wavesurfer regions: a hot cue is a line with a flag, a memory cue a
// small triangle at the bottom edge, a loop a shaded range. Flag and triangle are the
// handles: a click jumps, a drag moves the cue.

export const MEMORY_COLOR = 'rgb(255, 255, 255)';
/** Text and icons on top of a cue colour. */
export const MARKER_INK = '#0A0C10';
const GRIP_PX = 6;
const GRIP_ALPHA = 0.4;
// A grip at the lowest zoom (10 px a second).
const GRIP_ROOM_S = 0.6;
const LOOP_ALPHA = 0.17;
const FLAG_HEIGHT = 17;
// Flag width: letter block, then the name at ~6.2 px per character (11 px font).
const LETTER_PX = 18;
const NAME_PADDING_PX = 8;
const NAME_CHAR_PX = 6.2;
const NAME_MAX_CHARS = 24;
const TRIANGLE_BOX_PX = 14;

const css = ([r, g, b]) => `rgb(${r}, ${g}, ${b})`;
const withAlpha = (color, a) => color.replace('rgb(', 'rgba(').replace(')', `, ${a})`);

/** Colour of a cue; a hot cue without one gets the Studio's colour of its slot. */
export function cueColor(cue) {
    if (Array.isArray(cue.rgb)) return css(cue.rgb);
    if (cue.slot < 0) return MEMORY_COLOR;
    const c = HOT_CUE_COLORS[cue.slot % HOT_CUE_COLORS.length];
    return css([c.red, c.green, c.blue]);
}

/** `/api/track-edits` cue items -> markers in seconds, by time. */
export function buildMarkers(items) {
    return (items || [])
        .map((cue) => ({
            id: String(cue.id),
            kind: cue.slot >= 0 ? 'hot' : 'memory',
            slot: cue.slot,
            letter: cue.slot >= 0 ? slotLetter(cue.slot) : '',
            name: (cue.name || '').trim(),
            start: cue.in_ms / 1000,
            end: cue.out_ms != null && cue.out_ms > cue.in_ms ? cue.out_ms / 1000 : null,
            color: cueColor(cue),
            readonly: !!cue.readonly,
            active_loop: !!cue.active_loop,
        }))
        .sort((a, b) => a.start - b.start || a.slot - b.slot);
}

const shownName = (m) => m.name.slice(0, NAME_MAX_CHARS);

/**
 * Ids of the hot cues whose name fits before the next flag at `pxPerSec`. The others
 * keep their letter only.
 */
export function namesThatFit(markers, pxPerSec) {
    const flags = markers.filter((m) => m.kind === 'hot');
    const fit = new Set();
    flags.forEach((m, i) => {
        if (!m.name) return;
        const width = LETTER_PX + NAME_PADDING_PX + shownName(m).length * NAME_CHAR_PX;
        const next = flags[i + 1];
        if (!next || (next.start - m.start) * pxPerSec >= width) fit.add(m.id);
    });
    return fit;
}

const div = (style, text = '') => {
    const el = document.createElement('div');
    Object.assign(el.style, style);
    el.textContent = text;
    return el;
};

function buildFlag(marker) {
    const flag = div({
        position: 'absolute',
        top: `${FLAG_HEIGHT}px`,
        left: '0',
        height: `${FLAG_HEIGHT}px`,
        display: 'flex',
        alignItems: 'center',
        background: marker.color,
        color: MARKER_INK,
        font: '600 11px Inter, system-ui, sans-serif',
        whiteSpace: 'nowrap',
        borderRadius: '0 2px 2px 0',
        cursor: 'pointer',
        pointerEvents: 'auto',
        zIndex: '5',
    });
    flag.title = marker.name ? `${marker.letter}  ${marker.name}` : marker.letter;
    const letter = div({ width: `${LETTER_PX}px`, textAlign: 'center' }, marker.letter);
    const name = div({ paddingRight: `${NAME_PADDING_PX}px` }, shownName(marker));
    name.style.display = 'none';
    flag.append(letter, name);
    return { flag, name };
}

// The box around the triangle is what the pointer can grab.
function buildTriangle(marker) {
    const box = div({
        position: 'absolute',
        bottom: '0',
        left: `-${TRIANGLE_BOX_PX / 2}px`,
        width: `${TRIANGLE_BOX_PX}px`,
        height: `${TRIANGLE_BOX_PX}px`,
        display: 'flex',
        alignItems: 'flex-end',
        justifyContent: 'center',
        cursor: 'pointer',
        pointerEvents: 'auto',
        zIndex: '5',
    });
    box.title = marker.name || (marker.end === null ? 'Memory cue' : 'Memory loop');
    box.append(
        div({
            width: '0',
            height: '0',
            borderLeft: '5px solid transparent',
            borderRight: '5px solid transparent',
            borderBottom: `8px solid ${marker.color}`,
        })
    );
    return box;
}

// What the pointer can grab at either end of a loop, beside it: a short loop is only a few
// px wide. Close to the ends of the track there is no room outside, then it lies inside.
function buildGrip(marker, edge) {
    const isIn = edge === 'in';
    const grip = div({
        position: 'absolute',
        top: '0',
        width: `${GRIP_PX}px`,
        height: '100%',
        background: withAlpha(marker.color, GRIP_ALPHA),
        cursor: 'ew-resize',
        pointerEvents: 'auto',
        // Below the flags and triangles.
        zIndex: '4',
    });
    grip.title = `Loop ${isIn ? 'start' : 'end'} - drag to change (Alt: off the grid)`;
    const place = (start, end, duration) => {
        const inside = isIn ? start < GRIP_ROOM_S : end > duration - GRIP_ROOM_S;
        grip.style[isIn ? 'left' : 'right'] = inside ? '0' : 'auto';
        grip.style[isIn ? 'right' : 'left'] = inside ? 'auto' : '100%';
    };
    return { grip, place };
}

/**
 * Draws the markers on the regions plugin of a wave that is `ready` (before that a
 * region lands at 0). Returns `{ showNames(fitIds), clear() }`.
 *
 * `onJump(marker)` is a click on a handle, `onMove(marker, time)` the release of a drag;
 * `timeAt`, `snap`, `onStart` and `onEnd` are those of makeDraggable. The edges of a loop
 * have their own handles: `snapEdge(marker, edge, time, free)` and `onEdge(marker, edge,
 * time)`, `edge` being 'in' or 'out'; `duration` is the length of the wave.
 */
export function drawMarkers(
    regions,
    markers,
    { onJump, onMove, onEdge, snapEdge, duration, ...drag }
) {
    const names = new Map();
    const drawn = [];
    const cancels = [];
    const add = (options) => {
        const region = regions.addRegion({ drag: false, resize: false, ...options });
        // Clicks go through to the wave: a loop must not swallow a seek.
        if (region.element) region.element.style.pointerEvents = 'none';
        drawn.push(region);
        return region;
    };
    for (const m of markers) {
        const area =
            m.end === null
                ? null
                : add({ start: m.start, end: m.end, color: withAlpha(m.color, LOOP_ALPHA) });
        const line = add({ start: m.start, end: m.start, color: m.color });
        const el = line.element;
        if (!el) continue;
        let handle = null;
        if (m.kind === 'hot') {
            const { flag, name } = buildFlag(m);
            names.set(m.id, name);
            handle = flag;
        } else {
            el.style.borderLeft = 'none';
            handle = buildTriangle(m);
        }
        el.append(handle);
        if (m.readonly) {
            handle.addEventListener('click', (e) => {
                e.stopPropagation();
                onJump(m);
            });
            continue;
        }
        cancels.push(
            makeDraggable(handle, {
                ...drag,
                start: m.start,
                show(time) {
                    line.setOptions({ start: time, end: time });
                    area?.setOptions({ start: time, end: time + m.end - m.start });
                },
                onDrop: (time) => onMove(m, time),
                onClick: () => onJump(m),
            })
        );
        if (!area?.element) continue;
        for (const edge of ['in', 'out']) {
            const { grip, place } = buildGrip(m, edge);
            place(m.start, m.end, duration);
            area.element.append(grip);
            cancels.push(
                makeDraggable(grip, {
                    ...drag,
                    start: edge === 'in' ? m.start : m.end,
                    snap: (time, free) => snapEdge(m, edge, time, free),
                    show(time) {
                        const start = edge === 'in' ? time : m.start;
                        const end = edge === 'in' ? m.end : time;
                        area.setOptions({ start, end });
                        if (edge === 'in') line.setOptions({ start, end: start });
                        place(start, end, duration);
                    },
                    onDrop: (time) => onEdge(m, edge, time),
                    onClick: () => onJump(m),
                })
            );
        }
    }
    return {
        showNames(fit) {
            names.forEach((el, id) => {
                el.style.display = fit.has(id) ? 'block' : 'none';
            });
        },
        clear() {
            cancels.forEach((cancel) => cancel());
            drawn.forEach((region) => region.remove());
        },
    };
}
