/**
 * extendedVersionsModal — the longer versions of one track, from the EXT mark, the track
 * menu or the overview.
 *
 *   extendedVersionsModal({ track });   // any row with `id` or `ID`
 *
 * Hits in the own library can be played, hits on SoundCloud open there. "Confirm" and
 * "Dismiss" only mark a hit; nothing is downloaded and no file or playlist changes.
 *
 * Mount `<ExtendedVersionsRoot />` once inside the App (it needs the player and the
 * library status); it also keeps the EXT marks up to date with the library.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import ReactDOM from 'react-dom';
import {
    AlertTriangle,
    Check,
    ExternalLink,
    Library,
    Loader2,
    Maximize2,
    Play,
    RotateCcw,
    Search,
    Square,
    X,
} from 'lucide-react';

import { decideExtended, fetchExtendedTrack, fetchLibraryRow } from '../../api/extendedFinder';
import { extendedStore, useExtendedState } from '../../hooks/useExtendedVersions';
import {
    BAND_TEXT,
    extendedErrorText,
    hitKey,
    isDoubtful,
    isRunning,
    jobSummary,
    lengthText,
    longerText,
    progressOf,
    visibleHits,
} from '../../utils/extendedVersions';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { log } from '../../utils/log';
import { openExternal } from '../../utils/openExternal';
import { useToast } from '../ToastContext';
import { BAND_STYLE } from './bandStyle';

let showRequest = null;

/** Opens the dialog; a second call shows the other track in it. */
export const extendedVersionsModal = ({ track }) => showRequest?.({ track });

const ICON_BUTTON =
    'p-1.5 rounded-mx-sm border border-line-subtle text-ink-secondary hover:text-ink-primary hover:border-line-interactive disabled:opacity-40 transition-colors';

const HitRow = ({ hit, busy, onPlay, onOpen, onDecide }) => {
    const dismissed = hit.decision === 'dismissed';
    const accepted = hit.decision === 'accepted';
    const local = hit.source === 'library';
    return (
        <li
            className={`flex items-center gap-3 px-3 py-2 rounded-mx-sm border ${
                accepted
                    ? 'border-emerald-400/40 bg-emerald-400/5'
                    : 'border-line-subtle bg-mx-card'
            } ${dismissed ? 'opacity-60' : ''}`}
        >
            <span
                title={`${BAND_TEXT[hit.band].tip} (${hit.reason})`}
                className={`shrink-0 w-14 text-center py-[1px] rounded-mx-xs text-[10px] border ${BAND_STYLE[hit.band]}`}
            >
                {BAND_TEXT[hit.band].label}
            </span>
            <div className="min-w-0 flex-1">
                <div className="text-[13px] text-ink-primary truncate" title={hit.title}>
                    {hit.title}
                </div>
                <div className="text-[11px] text-ink-muted truncate">
                    {hit.artist || '?'} · {local ? 'in your library' : 'SoundCloud'}
                    {!local && hit.in_library_id ? ', also in your library' : ''}
                    {hit.copies > 0 ? ` · ${hit.copies} more like it` : ''}
                    {dismissed ? ' · dismissed' : ''}
                </div>
            </div>
            <div className="shrink-0 text-right font-mono">
                <div className="text-[12px] text-ink-primary">{lengthText(hit.duration_s)}</div>
                <div className="text-[10px] text-emerald-400">{longerText(hit.longer_by_s)}</div>
            </div>
            <div className="shrink-0 flex items-center gap-1">
                {hit.in_library_id && (
                    <button
                        type="button"
                        className={ICON_BUTTON}
                        disabled={busy}
                        title="Play this version from your library"
                        aria-label="Play this version from your library"
                        onClick={() => onPlay(hit)}
                    >
                        <Play size={13} />
                    </button>
                )}
                {hit.url && (
                    <button
                        type="button"
                        className={ICON_BUTTON}
                        title="Open on SoundCloud"
                        aria-label="Open on SoundCloud"
                        onClick={() => onOpen(hit)}
                    >
                        <ExternalLink size={13} />
                    </button>
                )}
                {!dismissed && (
                    <button
                        type="button"
                        className={`${ICON_BUTTON} ${accepted ? 'text-emerald-400' : ''}`}
                        disabled={busy}
                        aria-pressed={accepted}
                        title={
                            accepted
                                ? 'Confirmed. Click to take it back.'
                                : 'Confirm: this is the longer version'
                        }
                        aria-label={accepted ? 'Take the confirmation back' : 'Confirm'}
                        onClick={() => onDecide(hit, 'accept', accepted)}
                    >
                        <Check size={13} />
                    </button>
                )}
                <button
                    type="button"
                    className={ICON_BUTTON}
                    disabled={busy}
                    title={dismissed ? 'Show it again' : 'Dismiss: not a longer version'}
                    aria-label={dismissed ? 'Show it again' : 'Dismiss'}
                    onClick={() => onDecide(hit, 'dismiss', dismissed)}
                >
                    {dismissed ? <RotateCcw size={13} /> : <X size={13} />}
                </button>
            </div>
        </li>
    );
};

const Toggle = ({ checked, onChange, children }) => (
    <label className="flex items-center gap-1.5 text-[11px] text-ink-secondary cursor-pointer">
        <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
        {children}
    </label>
);

const ExtendedVersionsDialog = ({ track, onPlayTrack, onClose }) => {
    const trackId = String(track.id ?? track.ID);
    const toast = useToast();
    const { job, stopping, version } = useExtendedState();
    const [data, setData] = useState(null); // { item, soundcloud }
    const [error, setError] = useState(null);
    const [busy, setBusy] = useState(false);
    const [showLow, setShowLow] = useState(false);
    const [showDismissed, setShowDismissed] = useState(false);
    const [searched, setSearched] = useState(false); // from here, so its result shows here
    const asked = useRef(0);

    const load = useCallback(async () => {
        const mine = (asked.current += 1);
        try {
            const next = await fetchExtendedTrack(trackId);
            if (asked.current !== mine) return;
            setData(next);
            setError(null);
        } catch (err) {
            if (asked.current !== mine) return;
            log.warn('[extended] versions of a track failed', err);
            setError(extendedErrorText(err, 'The longer versions could not be loaded.'));
        }
    }, [trackId]);

    // `version`: a search ended or a hit was marked.
    useEffect(() => {
        load();
        return () => {
            asked.current += 1;
        };
    }, [load, version]);

    // On the window: the button that had the focus may be gone after a click.
    useEffect(() => {
        const onKey = (event) => {
            if (event.key === 'Escape') onClose();
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [onClose]);

    const play = async (hit) => {
        setBusy(true);
        try {
            onPlayTrack(await fetchLibraryRow(hit.in_library_id));
        } catch (err) {
            log.warn('[extended] library track failed', err);
            toast.error('This track could not be loaded from the library.');
        } finally {
            setBusy(false);
        }
    };

    const open = (hit) =>
        openExternal(hit.url).catch((err) => {
            log.warn('[extended] link not opened', err);
            toast.error('The link could not be opened.');
        });

    const decide = async (hit, decision, undo) => {
        setBusy(true);
        try {
            const saved = await decideExtended(trackId, hit, decision, undo);
            const patch = (h) =>
                hitKey(h) === hitKey(hit) ? { ...h, decision: saved.decision } : h;
            setData((old) => ({
                ...old,
                item: { ...old.item, hits: old.item.hits.map(patch) },
            }));
            extendedStore.changed();
        } catch (err) {
            log.warn('[extended] decision not saved', err);
            toast.error(extendedErrorText(err, 'This could not be saved.'));
        } finally {
            setBusy(false);
        }
    };

    const search = async () => {
        try {
            await extendedStore.start({ track_ids: [trackId], force_rescan: true });
            setSearched(true);
        } catch (err) {
            log.warn('[extended] search not started', err);
            toast.error(extendedErrorText(err, 'The search could not be started.'));
        }
    };

    const stopSearch = () =>
        extendedStore.stop().catch((err) => {
            log.warn('[extended] stop failed', err);
            toast.error('The search could not be stopped.');
        });

    const all = data?.item?.hits ?? [];
    const hits = visibleHits(all, { showLow, showDismissed });
    const lowCount = all.filter(isDoubtful).length;
    const dismissedCount = all.filter((h) => h.decision === 'dismissed').length;
    const running = isRunning(job);
    const note = data?.soundcloud?.note;
    const own = data?.item?.track;

    return (
        <div
            className="fixed inset-0 z-[300] flex items-center justify-center bg-black/60 backdrop-blur-sm animate-fade-in"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose();
            }}
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-label="Longer versions"
                className="bg-mx-shell border border-white/10 rounded-xl p-5 w-[42rem] max-w-[92vw] max-h-[80vh] flex flex-col shadow-2xl"
            >
                <div className="flex justify-between items-start gap-3 mb-3">
                    <div className="min-w-0">
                        <h3 className="text-lg font-bold text-white flex items-center gap-2">
                            <Maximize2 size={18} className="text-amber2" /> Longer versions
                        </h3>
                        <p className="text-[12px] text-ink-muted truncate mt-0.5">
                            {own?.artist || track.Artist || '?'} –{' '}
                            {own?.title || track.Title || '?'}
                            {own ? ` · ${lengthText(own.duration_s)}` : ''}
                        </p>
                    </div>
                    <button
                        type="button"
                        autoFocus
                        onClick={onClose}
                        aria-label="Close"
                        className="p-1 text-ink-muted hover:text-white"
                    >
                        <X size={18} />
                    </button>
                </div>

                <div className="flex-1 min-h-[7rem] overflow-y-auto">
                    {error ? (
                        <div className="py-6 text-center text-[12px] text-ink-secondary">
                            <AlertTriangle size={20} className="mx-auto mb-2 text-amber2" />
                            <p className="mb-3">{error}</p>
                            <button type="button" onClick={load} className="btn-secondary">
                                Try again
                            </button>
                        </div>
                    ) : !data ? (
                        <div className="py-8 flex justify-center">
                            <Loader2 className="animate-spin text-amber2" size={22} />
                        </div>
                    ) : hits.length === 0 ? (
                        <div className="py-6 text-center text-[12px] text-ink-secondary">
                            <Library size={20} className="mx-auto mb-2 opacity-40" />
                            {all.length
                                ? 'Only doubtful or dismissed versions. Use the switches below to see them.'
                                : 'No longer version known. Your library has none; a SoundCloud search may find one.'}
                        </div>
                    ) : (
                        <ul className="space-y-1.5">
                            {hits.map((hit) => (
                                <HitRow
                                    key={hitKey(hit)}
                                    hit={hit}
                                    busy={busy}
                                    onPlay={play}
                                    onOpen={open}
                                    onDecide={decide}
                                />
                            ))}
                        </ul>
                    )}
                </div>

                {(lowCount > 0 || dismissedCount > 0) && (
                    <div className="flex gap-4 mt-3">
                        {lowCount > 0 && (
                            <Toggle checked={showLow} onChange={setShowLow}>
                                Show doubtful ({lowCount})
                            </Toggle>
                        )}
                        {dismissedCount > 0 && (
                            <Toggle checked={showDismissed} onChange={setShowDismissed}>
                                Show dismissed ({dismissedCount})
                            </Toggle>
                        )}
                    </div>
                )}

                <div className="flex items-center justify-between gap-3 mt-4 pt-3 border-t border-line-subtle">
                    <p className="min-w-0 text-[11px] text-ink-muted">
                        {running
                            ? `Searching SoundCloud, ${progressOf(job, stopping).text}`
                            : searched
                              ? jobSummary(job)
                              : note}
                    </p>
                    {running ? (
                        <button
                            type="button"
                            onClick={stopSearch}
                            disabled={stopping}
                            className="btn-secondary shrink-0 flex items-center gap-1.5"
                        >
                            <Square size={12} /> Stop
                        </button>
                    ) : (
                        <button
                            type="button"
                            onClick={search}
                            title="Searches SoundCloud for longer versions of this one track"
                            className="btn-secondary shrink-0 flex items-center gap-1.5"
                        >
                            <Search size={12} /> Search SoundCloud
                        </button>
                    )}
                </div>
            </div>
        </div>
    );
};

export const ExtendedVersionsRoot = ({ libraryStatus, onPlayTrack }) => {
    const [request, setRequest] = useState(null);
    const { loaded, mode, tracks } = libraryStatus;

    useEffect(() => {
        showRequest = setRequest;
        return () => {
            showRequest = null;
        };
    }, []);

    // The marks belong to the loaded library: another one or another number of tracks
    // means reading them again. `refreshJob` finds a search that a reload left running.
    useEffect(() => {
        if (!loaded) {
            extendedStore.clearBadges();
            return undefined;
        }
        extendedStore.changed();
        return onLibraryTracksChanged(() => extendedStore.changed());
    }, [loaded, mode, tracks]);

    useEffect(() => {
        if (loaded) extendedStore.refreshJob();
    }, [loaded]);

    const close = useCallback(() => setRequest(null), []);
    if (!request) return null;
    return ReactDOM.createPortal(
        <ExtendedVersionsDialog
            key={String(request.track.id ?? request.track.ID)}
            track={request.track}
            onPlayTrack={onPlayTrack}
            onClose={close}
        />,
        document.body
    );
};
