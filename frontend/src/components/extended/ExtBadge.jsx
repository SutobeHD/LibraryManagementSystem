/**
 * ExtBadge — the small "EXT" mark next to a title in the shared TrackTable: a longer
 * version of this track is known. Green = sure or confirmed, yellow = probable, nothing
 * otherwise. A click opens the dialog. It reads its own mark, so new marks do not render the table again.
 */
import { useExtBadge } from '../../hooks/useExtendedVersions';
import { extBadgeTitle } from '../../utils/extendedVersions';
import { BAND_STYLE } from './bandStyle';
import { extendedVersionsModal } from './ExtendedVersionsModal';

const stop = (event) => event.stopPropagation();

const ExtBadge = ({ track, trackId }) => {
    const band = useExtBadge(trackId);
    if (!band) return null;
    return (
        <button
            type="button"
            title={extBadgeTitle(band)}
            aria-label={extBadgeTitle(band)}
            // The row under it selects on click and plays on double-click.
            onClick={(event) => {
                stop(event);
                extendedVersionsModal({ track });
            }}
            onDoubleClick={stop}
            className={`shrink-0 px-1 rounded-mx-xs border text-[9px] leading-[14px] font-bold tracking-wider hover:brightness-125 ${BAND_STYLE[band]}`}
        >
            EXT
        </button>
    );
};

export default ExtBadge;
