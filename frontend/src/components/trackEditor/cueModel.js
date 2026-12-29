// Edits of a track's cue list (`cues.items` of /api/track-edits), pure. Every edit takes
// the list and answers `{ items }` with a new one or `{ error }` with a text for the user.
// The limits are those of app/track_edits/model.py: a list made here is never refused.

export const HOT_CUE_SLOTS = 8;
export const MEMORY_SLOT = -1;
export const MAX_CUES = 500;
export const MAX_NAME = 256;
// Rekordbox knows the length in whole seconds; a cue may sit this far behind it.
export const END_TOLERANCE_MS = 1000;

export const slotLetter = (slot) => String.fromCharCode(65 + slot);

export const newCueId = () => `app-${crypto.randomUUID()}`;

/** Last position a cue may have (ms), Infinity while the length is unknown. */
export const lastPosition = (durationS) =>
    durationS > 0 ? Math.round(durationS * 1000) + END_TOLERANCE_MS : Infinity;

const sorted = (items) =>
    [...items].sort((a, b) => a.in_ms - b.in_ms || a.slot - b.slot || (a.id < b.id ? -1 : 1));

const FIELDS = ['slot', 'in_ms', 'out_ms', 'name', 'active_loop', 'readonly'];
const sameCue = (a, b) =>
    FIELDS.every((f) => (a[f] ?? null) === (b[f] ?? null)) && String(a.rgb) === String(b.rgb);

/** Same cues in any order. `raw` does not count: the server never takes it from us. */
export function sameCues(a, b) {
    if (a === b) return true;
    if (!a || !b || a.length !== b.length) return false;
    const byId = new Map(b.map((c) => [c.id, c]));
    return a.every((c) => byId.has(c.id) && sameCue(c, byId.get(c.id)));
}

/**
 * `items` with the read-only cues of `source`. They belong to Rekordbox: a list saved on
 * another base, or an old one brought back by Undo, must carry the ones of that base.
 */
export function withReadonly(items, source) {
    const own = items.filter((c) => !c.readonly);
    const theirs = (source || []).filter((c) => c.readonly);
    if (!theirs.length && own.length === items.length) return items;
    return sorted([...own, ...theirs]);
}

function positionError({ in_ms: start, out_ms: end }, last) {
    if (!Number.isFinite(start) || (end !== null && !Number.isFinite(end)))
        return 'This position is not on the track';
    if (start < 0) return 'A cue cannot start before the track';
    if (end !== null && end <= start) return 'The loop end must be after its start';
    if (Math.max(start, end ?? 0) > last) return 'A cue cannot sit behind the end of the track';
    return '';
}

/**
 * New hot cue (`slot` 0-7) or memory cue (`slot` -1), with `out_ms` as a loop. A slot that
 * is taken is refused: a cue is never overwritten.
 */
export function addCue(
    items,
    { slot, in_ms, out_ms = null, name = '', id = newCueId() },
    durationS
) {
    if (!Number.isInteger(slot) || slot < MEMORY_SLOT || slot >= HOT_CUE_SLOTS)
        return { error: 'There is no such pad' };
    const cue = {
        id,
        slot,
        in_ms: Math.round(in_ms),
        out_ms: out_ms === null ? null : Math.round(out_ms),
        name: name.slice(0, MAX_NAME),
        active_loop: false,
        rgb: null,
        readonly: false,
        raw: {},
    };
    const error = positionError(cue, lastPosition(durationS));
    if (error) return { error };
    if (items.length >= MAX_CUES) return { error: `A track can hold ${MAX_CUES} cues` };
    if (items.some((c) => c.id === id)) return { error: 'This cue is already there' };
    if (slot >= 0 && items.some((c) => c.slot === slot))
        return { error: `Hot cue ${slotLetter(slot)} is already set` };
    if (
        slot === MEMORY_SLOT &&
        items.some((c) => c.slot < 0 && c.in_ms === cue.in_ms && c.out_ms === cue.out_ms)
    )
        return { error: 'There is already a memory cue here' };
    return { items: sorted([...items, cue]) };
}

const READONLY_ERROR = 'This cue can only be changed in Rekordbox';

/** Moves a cue; a loop keeps its length. A position outside of the track ends at its edge. */
export function moveCue(items, id, in_ms, durationS) {
    const cue = items.find((c) => c.id === id);
    if (!cue) return { error: 'This cue is gone' };
    if (cue.readonly) return { error: READONLY_ERROR };
    const length = cue.out_ms === null ? 0 : cue.out_ms - cue.in_ms;
    const last = lastPosition(durationS) - length;
    const start = Math.round(Math.max(0, Math.min(in_ms, last)));
    if (start === cue.in_ms) return { items };
    const moved = {
        ...cue,
        in_ms: start,
        out_ms: cue.out_ms === null ? null : start + length,
    };
    const error = positionError(moved, lastPosition(durationS));
    if (error) return { error };
    return { items: sorted(items.map((c) => (c === cue ? moved : c))) };
}

export function removeCue(items, id) {
    const cue = items.find((c) => c.id === id);
    if (!cue) return { error: 'This cue is gone' };
    if (cue.readonly) return { error: READONLY_ERROR };
    return { items: items.filter((c) => c !== cue) };
}
