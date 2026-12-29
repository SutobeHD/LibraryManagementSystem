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

// The server takes no control characters, and no half of an emoji the cut has left.
const cleanName = (name) => name.slice(0, MAX_NAME).replace(/[\p{Cc}\p{Cs}]/gu, '');

const READONLY_ERROR = 'This cue can only be changed in Rekordbox';
const ACTIVE_ERROR = 'The active loop of this track can only be changed in Rekordbox';
const GONE_ERROR = 'This cue is gone';
const MEMORY_ERROR = 'There is already a memory cue here';
const takenError = (slot) => `Hot cue ${slotLetter(slot)} is already set`;

const isPad = (slot) => Number.isInteger(slot) && slot >= 0 && slot < HOT_CUE_SLOTS;

const isDoubleMemory = (items, cue) =>
    items.some((c) => c !== cue && c.slot < 0 && c.in_ms === cue.in_ms && c.out_ms === cue.out_ms);

/**
 * What the server asks of every new or changed cue, `others` being the rest of the list:
 * `{ cue }` with a clean name, or `{ error }`.
 */
function checked(cue, others, durationS) {
    if (cue.slot !== MEMORY_SLOT && !isPad(cue.slot)) return { error: 'There is no such pad' };
    const error = positionError(cue, lastPosition(durationS));
    if (error) return { error };
    if (cue.slot >= 0 && others.some((c) => c.slot === cue.slot))
        return { error: takenError(cue.slot) };
    return { cue: { ...cue, name: cleanName(cue.name || '') } };
}

/** `items` with `changes` (old cue -> new one), every new one checked against the rest. */
function replaced(items, changes, durationS) {
    const next = items.map((c) => changes.get(c) ?? c);
    for (const [i, old] of items.entries()) {
        if (!changes.has(old)) continue;
        const { cue, error } = checked(
            next[i],
            next.filter((_, at) => at !== i),
            durationS
        );
        if (error) return { error };
        next[i] = cue;
    }
    return { items: sorted(next) };
}

/** `{ cue }` that may be changed, or `{ error }`. */
function ownCue(items, id) {
    const cue = items.find((c) => c.id === id);
    if (!cue) return { error: GONE_ERROR };
    return cue.readonly ? { error: READONLY_ERROR } : { cue };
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
    const made = {
        id,
        slot,
        in_ms: Math.round(in_ms),
        out_ms: out_ms === null ? null : Math.round(out_ms),
        name,
        active_loop: false,
        rgb: null,
        readonly: false,
        raw: {},
    };
    const { cue, error } = checked(made, items, durationS);
    if (error) return { error };
    if (items.length >= MAX_CUES) return { error: `A track can hold ${MAX_CUES} cues` };
    if (items.some((c) => c.id === id)) return { error: 'This cue is already there' };
    if (slot === MEMORY_SLOT && isDoubleMemory(items, cue)) return { error: MEMORY_ERROR };
    return { items: sorted([...items, cue]) };
}

/** Moves a cue; a loop keeps its length. A position outside of the track ends at its edge. */
export function moveCue(items, id, in_ms, durationS) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    const length = cue.out_ms === null ? 0 : cue.out_ms - cue.in_ms;
    const last = lastPosition(durationS) - length;
    const start = Math.round(Math.max(0, Math.min(in_ms, last)));
    if (start === cue.in_ms) return { items };
    const moved = {
        ...cue,
        in_ms: start,
        out_ms: cue.out_ms === null ? null : start + length,
    };
    return replaced(items, new Map([[cue, moved]]), durationS);
}

/** Moves one edge (`'in'` / `'out'`) of a loop; it never passes the other one. */
export function resizeCue(items, id, edge, ms, durationS) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    if (cue.out_ms === null) return { error: 'This cue is not a loop' };
    if (!Number.isFinite(ms)) return { error: 'This position is not on the track' };
    const at = Math.round(ms);
    const moved =
        edge === 'in'
            ? { ...cue, in_ms: Math.max(0, Math.min(at, cue.out_ms - 1)) }
            : {
                  ...cue,
                  out_ms: Math.max(cue.in_ms + 1, Math.min(at, lastPosition(durationS))),
              };
    if (moved.in_ms === cue.in_ms && moved.out_ms === cue.out_ms) return { items };
    return replaced(items, new Map([[cue, moved]]), durationS);
}

/** New name of a cue, also an empty one. */
export function renameCue(items, id, name, durationS) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    if (name === cue.name || cleanName(name) === cue.name) return { items };
    return replaced(items, new Map([[cue, { ...cue, name }]]), durationS);
}

/**
 * Puts a cue on a pad (`slot` 0-7) or among the memory cues (-1). The cue of a full pad
 * goes where this one came from.
 */
export function setCueSlot(items, id, slot, durationS) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    if (slot === cue.slot) return { items };
    const other = slot >= 0 ? items.find((c) => c.slot === slot) : null;
    if (other?.readonly) return { error: READONLY_ERROR };
    const changes = new Map([[cue, { ...cue, slot }]]);
    if (other) changes.set(other, { ...other, slot: cue.slot });
    const next = items.map((c) => changes.get(c) ?? c);
    if ([...changes.values()].some((c) => c.slot < 0 && isDoubleMemory(next, c)))
        return { error: MEMORY_ERROR };
    return replaced(items, changes, durationS);
}

/**
 * Makes a loop the active one, the only one of the track, or takes that back. A read-only
 * active loop stays the only one.
 */
export function setActiveLoop(items, id, on, durationS) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    if (cue.out_ms === null) return { error: 'Only a loop can be the active loop' };
    if (on && items.some((c) => c !== cue && c.active_loop && c.readonly))
        return { error: ACTIVE_ERROR };
    const changes = new Map();
    if (!!cue.active_loop !== on) changes.set(cue, { ...cue, active_loop: on });
    if (on)
        items
            .filter((c) => c !== cue && c.active_loop)
            .forEach((c) => changes.set(c, { ...c, active_loop: false }));
    return changes.size ? replaced(items, changes, durationS) : { items };
}

/**
 * The cues of an earlier library entry (`theirs`) in place of the own ones. Their ids and
 * `raw` belong to the old entry and never come along: a cue this track has at the same place
 * too keeps the own ones, and with them its Rekordbox colour, every other one is new.
 * Read-only cues stay with the entry they are in, and only the first active loop stays active.
 * `{ items, taken, left }`: `left` counts the cues that do not fit this track. The list is
 * the same one when none of them fits or nothing would change. Without own cues in `theirs` (both counts 0) the
 * user had removed them all: the own ones go here too.
 */
export function takeOverCues(theirs, items, durationS) {
    const list = items.filter((c) => c.readonly);
    let taken = 0;
    let left = 0;
    for (const { slot, in_ms, out_ms, name, active_loop, rgb, readonly } of theirs || []) {
        if (readonly) continue;
        const own = items.find(
            (c) =>
                !c.readonly &&
                c.slot === slot &&
                c.in_ms === in_ms &&
                (c.out_ms ?? null) === (out_ms ?? null) &&
                !list.some((used) => used.id === c.id)
        );
        const made = {
            id: own?.id ?? newCueId(),
            slot,
            in_ms,
            out_ms: out_ms ?? null,
            name,
            active_loop: !!active_loop && !list.some((c) => c.active_loop),
            rgb: rgb ?? own?.rgb ?? null,
            readonly: false,
            raw: own?.raw ?? {},
        };
        const { cue } = checked(made, list, durationS);
        if (cue && list.length < MAX_CUES) {
            list.push(cue);
            taken += 1;
        } else left += 1;
    }
    const same = taken ? sameCues(list, items) : left > 0 || list.length === items.length;
    return { items: same ? items : sorted(list), taken, left };
}

export function removeCue(items, id) {
    const { cue, error } = ownCue(items, id);
    if (error) return { error };
    return { items: items.filter((c) => c !== cue) };
}
