// The right-click menu of a cue, on its pad or its row of the list (shared/ContextMenu.jsx
// draws it). Pure: what an entry does comes in as `actions`.
import { ArrowRightLeft, Flag, MousePointer2, Pencil, Repeat, Trash2 } from 'lucide-react';
import { SEPARATOR } from '../shared/contextMenuModel.js';
import { HOT_CUE_SLOTS, MEMORY_SLOT, slotLetter } from './cueModel.js';

/** Says that `marker` is the active loop of the track, '' when it is not. */
export function activeLoopHint(marker) {
    if (!marker.active_loop || marker.end === null) return '';
    return marker.readonly ? 'Active loop (can only be changed in Rekordbox)' : 'Active loop';
}

/**
 * `marker` is one of `markers` (buildMarkers); `editable`: the list may be changed now.
 * `actions`: jump(marker), rename(id), toSlot(id, slot), setActive(id, on), remove(id).
 */
export function cueMenuItems(marker, { markers, editable, actions }) {
    const { id, slot } = marker;
    const jump = {
        id: 'jump',
        label: 'Jump',
        icon: MousePointer2,
        onSelect: () => actions.jump(marker),
    };
    const activeLoop = marker.end !== null && {
        id: 'active-loop',
        label: 'Active loop',
        icon: Repeat,
        checked: marker.active_loop,
        onSelect: () => actions.setActive(id, !marker.active_loop),
    };
    if (!editable || marker.readonly)
        return activeLoopHint(marker) ? [jump, { ...activeLoop, disabled: true }] : [jump];
    const isHot = marker.kind === 'hot';
    const pads = Array.from({ length: HOT_CUE_SLOTS }, (_, pad) => {
        const other = markers.find((m) => m.slot === pad && m.id !== id);
        return {
            id: `pad-${slotLetter(pad)}`,
            label: slotLetter(pad),
            hint: other ? 'swap' : undefined,
            disabled: pad === slot || !!other?.readonly,
            onSelect: () => actions.toSlot(id, pad),
        };
    });
    return [
        jump,
        {
            id: 'rename',
            label: 'Rename',
            icon: Pencil,
            hint: 'F2',
            onSelect: () => actions.rename(id),
        },
        { id: 'to-pad', label: 'Move to pad', icon: ArrowRightLeft, children: pads },
        isHot && {
            id: 'to-memory',
            label: 'Move to memory cues',
            icon: Flag,
            onSelect: () => actions.toSlot(id, MEMORY_SLOT),
        },
        activeLoop,
        SEPARATOR,
        {
            id: 'remove',
            label: isHot ? 'Clear' : 'Delete',
            icon: Trash2,
            danger: true,
            onSelect: () => actions.remove(id),
        },
    ].filter(Boolean);
}
