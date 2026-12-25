import { HOT_CUE_COLORS } from '../../audio/dawState/helpers.js';

// Cues and loops as wavesurfer regions: a hot cue is a line with a flag, a memory cue a
// small triangle at the bottom edge, a loop a shaded range.

export const MEMORY_COLOR = 'rgb(255, 255, 255)';
const LOOP_ALPHA = 0.17;
const FLAG_HEIGHT = 17;
// Flag width: letter block, then the name at ~6.2 px per character (11 px font).
const LETTER_PX = 18;
const NAME_PADDING_PX = 8;
const NAME_CHAR_PX = 6.2;
const NAME_MAX_CHARS = 24;

const css = ([r, g, b]) => `rgb(${r}, ${g}, ${b})`;
const withAlpha = (color, a) => color.replace('rgb(', 'rgba(').replace(')', `, ${a})`);

export const slotLetter = (slot) => String.fromCharCode(65 + slot);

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

function buildFlag(marker, onJump) {
    const flag = div({
        position: 'absolute',
        top: `${FLAG_HEIGHT}px`,
        left: '0',
        height: `${FLAG_HEIGHT}px`,
        display: 'flex',
        alignItems: 'center',
        background: marker.color,
        color: '#0A0C10',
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
    // A click on the wave below would seek to the pointer instead of the cue.
    flag.addEventListener('click', (e) => {
        e.stopPropagation();
        onJump(marker);
    });
    return { flag, name };
}

const buildTriangle = (marker) =>
    div({
        position: 'absolute',
        bottom: '0',
        left: '-5px',
        width: '0',
        height: '0',
        borderLeft: '5px solid transparent',
        borderRight: '5px solid transparent',
        borderBottom: `8px solid ${marker.color}`,
    });

/**
 * Draws the markers on the regions plugin of a wave that is `ready` (before that a
 * region lands at 0). Returns `{ showNames(fitIds), clear() }`.
 */
export function drawMarkers(regions, markers, onJump) {
    const names = new Map();
    const drawn = [];
    const add = (options) => {
        const region = regions.addRegion({ drag: false, resize: false, ...options });
        // Clicks go through to the wave: a loop must not swallow a seek.
        if (region.element) region.element.style.pointerEvents = 'none';
        drawn.push(region);
        return region.element;
    };
    for (const m of markers) {
        if (m.end !== null) {
            add({ start: m.start, end: m.end, color: withAlpha(m.color, LOOP_ALPHA) });
        }
        const el = add({ start: m.start, end: m.start, color: m.color });
        if (!el) continue;
        if (m.kind === 'hot') {
            const { flag, name } = buildFlag(m, onJump);
            names.set(m.id, name);
            el.append(flag);
        } else {
            el.style.borderLeft = 'none';
            el.append(buildTriangle(m));
        }
    }
    return {
        showNames(fit) {
            names.forEach((el, id) => {
                el.style.display = fit.has(id) ? 'block' : 'none';
            });
        },
        clear() {
            drawn.forEach((region) => region.remove());
        },
    };
}
