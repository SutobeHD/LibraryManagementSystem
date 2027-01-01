import React from 'react';
import { Repeat } from 'lucide-react';
import { MARKER_INK } from './cueMarkers';
import { activeLoopHint } from './cueMenus';

/** Marks the active loop of the track, also a read-only one; nothing for other cues. */
const ActiveLoopBadge = ({ marker, label = '', className = '' }) => {
    const hint = activeLoopHint(marker);
    if (!hint) return null;
    return (
        <span
            role="img"
            title={hint}
            aria-label={hint}
            className={`shrink-0 flex items-center gap-1 rounded-mx-sm px-1 py-[2px] text-[10px] leading-none font-semibold ${className}`}
            style={{ background: marker.color, color: MARKER_INK }}
        >
            <Repeat size={11} />
            {label}
        </span>
    );
};

export default ActiveLoopBadge;
