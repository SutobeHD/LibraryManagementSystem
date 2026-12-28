/**
 * ExtendedVersionsView — Utilities → "Longer Versions" (feature extended-remix-finder).
 *
 * Every track with a known longer version (Extended, Club, 12") in the library's own track
 * table, plus the version it is about. A click on that version opens the dialog. Versions
 * inside the library are found without any search; SoundCloud is asked only by the button.
 *
 * Backend: app/extended_finder/routes.py. Nothing here downloads or changes a track.
 */
import { useCallback, useDeferredValue, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Loader2, Maximize2, Music, Search, Square } from 'lucide-react';

import { fetchLibraryTracks } from '../../api/api';
import { fetchExtendedList } from '../../api/extendedFinder';
import { EXTENDED_LIST_REFRESH_MS } from '../../config/constants';
import { extendedStore, useExtendedState } from '../../hooks/useExtendedVersions';
import {
    BANDS,
    BAND_TEXT,
    extendedErrorText,
    isRunning,
    jobSummary,
    libraryRowsOf,
    longerText,
    overviewRows,
    progressOf,
} from '../../utils/extendedVersions';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { log } from '../../utils/log';
import { trackIdOf } from '../../utils/rowOverrides';
import { useToast } from '../ToastContext';
import TrackTable from '../TrackTable';
import { BAND_STYLE } from './bandStyle';
import { extendedVersionsModal } from './ExtendedVersionsModal';

const TABLE_COLUMNS_KEY = 'extended_track_table_columns';
const TABLE_COLUMNS = ['index', 'preview', 'artwork', 'Title', 'Artist', 'BPM', 'Key', 'TotalTime'];

const stop = (event) => event.stopPropagation();

const VersionCell = ({ track, row }) => {
    const { best, hits } = row;
    const more = hits.length - 1;
    return (
        <button
            type="button"
            title={`${best.artist} – ${best.title}. Click for all versions.`}
            onClick={(event) => {
                stop(event);
                extendedVersionsModal({ track });
            }}
            onDoubleClick={stop}
            className={`w-full flex items-center gap-2 text-left text-ink-secondary hover:text-amber2 ${
                best.decision === 'dismissed' ? 'opacity-50' : ''
            }`}
        >
            <span
                className={`shrink-0 w-14 text-center rounded-mx-xs text-[10px] border ${BAND_STYLE[best.band]}`}
            >
                {BAND_TEXT[best.band].label}
            </span>
            <span className="truncate">{best.title}</span>
            <span className="shrink-0 ml-auto text-[10px] text-ink-muted">
                {best.source === 'library' ? 'library' : 'SoundCloud'}
                {more > 0 ? ` +${more}` : ''}
            </span>
        </button>
    );
};

/** The two columns of this view. `rowOf(track)` is the overview row of a library track. */
const versionColumns = (rowOf) => [
    {
        id: 'longer_version',
        label: 'Longer version',
        width: '340px',
        render: (track) => {
            const row = rowOf(track);
            return row && <VersionCell track={track} row={row} />;
        },
    },
    {
        id: 'longer_by',
        label: 'Longer by',
        width: '72px',
        render: (track) => (
            <span className="font-mono text-[11px] text-emerald-400">
                {longerText(rowOf(track)?.best.longer_by_s)}
            </span>
        ),
    },
];

const SearchControls = ({ job, stopping, onSearch, onStop }) => {
    if (isRunning(job)) {
        const { pct, text } = progressOf(job, stopping);
        return (
            <div className="flex items-center gap-3 min-w-0">
                <div className="w-72">
                    <div className="flex justify-between text-[10px] font-mono text-ink-muted mb-1">
                        <span className="truncate">Searching SoundCloud</span>
                        <span className="shrink-0 ml-2">{text}</span>
                    </div>
                    <div
                        role="progressbar"
                        aria-valuenow={pct}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        className="h-1.5 bg-mx-input rounded-full overflow-hidden"
                    >
                        <div
                            className="h-full bg-amber2 transition-all"
                            style={{ width: `${pct}%` }}
                        />
                    </div>
                </div>
                <button
                    type="button"
                    onClick={onStop}
                    disabled={stopping}
                    className="flex items-center gap-1.5 px-3 py-1.5 rounded-mx-sm border border-line-default text-[11px] text-ink-secondary hover:text-ink-primary disabled:opacity-40"
                >
                    <Square size={12} /> Stop
                </button>
            </div>
        );
    }
    return (
        <button
            type="button"
            onClick={onSearch}
            className="shrink-0 flex items-center gap-1.5 px-3 py-1.5 rounded-mx-sm bg-amber2 text-mx-deepest text-[11px] font-semibold hover:brightness-110"
            title="Search SoundCloud for longer versions of every track that looks like a short one (runs in the background, can be stopped)"
        >
            <Search size={13} /> Search SoundCloud
        </button>
    );
};

const Chip = ({ active, onClick, title, children }) => (
    <button
        type="button"
        title={title}
        aria-pressed={active}
        onClick={onClick}
        className={`px-2.5 py-1 rounded-mx-sm border text-[11px] transition-colors ${
            active
                ? 'bg-amber2/15 text-amber2 border-amber2/40'
                : 'text-ink-secondary border-line-subtle hover:text-ink-primary'
        }`}
    >
        {children}
    </button>
);

const Centered = ({ icon: Icon, children }) => (
    <div className="h-full flex flex-col items-center justify-center text-ink-muted text-center px-6">
        <Icon size={48} className="mb-3 opacity-20" />
        {children}
    </div>
);

const ExtendedVersionsView = ({ libraryStatus, onSelectTrack, onEditTrack, onPlayTrack }) => {
    const toast = useToast();
    const { job, stopping, version } = useExtendedState();
    const { loaded, mode, tracks: trackCount } = libraryStatus;
    const [list, setList] = useState(null);
    const [library, setLibrary] = useState(null);
    const [errors, setErrors] = useState({}); // per list: one answer must not hide the other's error
    const [band, setBand] = useState(null);
    const [showLow, setShowLow] = useState(false);
    const [showDismissed, setShowDismissed] = useState(false);
    const [search, setSearch] = useState('');
    const text = useDeferredValue(search);
    const asked = useRef({ list: 0, library: 0 });

    // One reader per list; only the newest answer counts.
    const read = useCallback(async (what, fetch, set) => {
        const mine = (asked.current[what] += 1);
        const current = () => asked.current[what] === mine;
        try {
            const next = await fetch();
            if (!current()) return;
            set(next);
            setErrors((old) => ({ ...old, [what]: null }));
        } catch (err) {
            if (!current()) return;
            log.warn(`[extended] ${what} failed`, err);
            const text = extendedErrorText(err, 'The list could not be loaded.');
            setErrors((old) => ({ ...old, [what]: text }));
        }
    }, []);
    const loadList = useCallback(
        () => read('list', () => fetchExtendedList({ include_dismissed: true }), setList),
        [read]
    );
    const loadLibrary = useCallback(
        () => read('library', () => fetchLibraryTracks().then((res) => res.data), setLibrary),
        [read]
    );

    // `version`: a search ended, a hit was marked or the library changed.
    useEffect(() => {
        if (loaded) loadList();
    }, [loaded, mode, trackCount, version, loadList]);

    useEffect(() => {
        if (!loaded) return undefined;
        loadLibrary();
        return onLibraryTracksChanged(loadLibrary);
    }, [loaded, mode, trackCount, loadLibrary]);

    const running = isRunning(job);
    useEffect(() => {
        if (!running || !loaded) return undefined;
        const timer = setInterval(loadList, EXTENDED_LIST_REFRESH_MS);
        return () => clearInterval(timer);
    }, [running, loaded, loadList]);

    const { rows, counts } = useMemo(
        () => overviewRows(list?.items, { band, showLow, showDismissed, text }),
        [list, band, showLow, showDismissed, text]
    );
    const tracks = useMemo(() => libraryRowsOf(rows, library), [rows, library]);
    const columns = useMemo(() => {
        const byId = new Map(rows.map((row) => [row.track.id, row]));
        return versionColumns((track) => byId.get(String(trackIdOf(track))));
    }, [rows]);

    const startSearch = () =>
        extendedStore.start({}).catch((err) => {
            log.warn('[extended] search not started', err);
            toast.error(extendedErrorText(err, 'The search could not be started.'));
        });
    const stopSearch = () =>
        extendedStore.stop().catch((err) => {
            log.warn('[extended] stop failed', err);
            toast.error('The search could not be stopped.');
        });
    const retry = () => {
        setErrors({});
        loadList();
        loadLibrary();
    };
    const toggleLow = () => {
        // The "Low" filter would leave an empty list behind.
        if (showLow && band === 'low') setBand(null);
        setShowLow(!showLow);
    };

    if (!loaded) {
        return (
            <Centered icon={Maximize2}>
                <p className="text-[13px] font-medium">Load a library to see its longer versions</p>
            </Centered>
        );
    }

    const total = counts.high + counts.medium + counts.low;
    // Confirmed low versions are listed without "Show doubtful" too.
    const chips = BANDS.filter((b) => b !== 'low' || showLow || counts.low > 0 || band === 'low');
    const ready = list && library;
    const error = errors.list || errors.library;
    const summary = jobSummary(job) || list?.soundcloud?.note;

    return (
        <div className="h-full flex flex-col p-6 bg-mx-deepest animate-fade-in">
            <div className="flex items-center justify-between mb-4 gap-4">
                <div className="flex items-center gap-2.5">
                    <div className="p-2 bg-amber2/10 rounded-mx-md border border-amber2-dim">
                        <Maximize2 size={18} className="text-amber2" />
                    </div>
                    <div>
                        <h1 className="text-[18px] font-semibold tracking-tight">
                            Longer Versions
                        </h1>
                        <span className="font-mono text-tiny text-amber2">
                            {ready
                                ? `${total} ${total === 1 ? 'track' : 'tracks'} with a longer version`
                                : '…'}
                        </span>
                    </div>
                </div>
                <SearchControls
                    job={job}
                    stopping={stopping}
                    onSearch={startSearch}
                    onStop={stopSearch}
                />
            </div>

            <div className="flex items-center justify-between gap-3 mb-3">
                <div className="flex flex-wrap items-center gap-1.5">
                    {chips.map((b) => (
                        <Chip
                            key={b}
                            active={band === b}
                            title={BAND_TEXT[b].tip}
                            onClick={() => setBand(band === b ? null : b)}
                        >
                            {BAND_TEXT[b].label} <span className="font-mono">{counts[b]}</span>
                        </Chip>
                    ))}
                    <span className="w-px h-4 bg-line-subtle mx-1" />
                    <Chip
                        active={showLow}
                        title="Also show doubtful versions, often another track"
                        onClick={toggleLow}
                    >
                        Show doubtful
                    </Chip>
                    <Chip
                        active={showDismissed}
                        title="Also show the versions you dismissed"
                        onClick={() => setShowDismissed(!showDismissed)}
                    >
                        Show dismissed
                    </Chip>
                </div>
                <div className="relative w-56 shrink-0">
                    <Search
                        size={14}
                        className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted"
                    />
                    <input
                        className="input-glass w-full pl-9 text-tiny"
                        placeholder="Search title or artist..."
                        value={search}
                        onChange={(e) => setSearch(e.target.value)}
                    />
                </div>
            </div>

            {error && ready && (
                <div className="mb-3 px-3 py-2 bg-amber2/5 border border-amber2/20 rounded-mx-sm flex items-center gap-2 text-tiny text-ink-secondary">
                    <AlertTriangle size={13} className="text-amber2 shrink-0" />
                    <span className="flex-1">{error}</span>
                    <button type="button" onClick={retry} className="text-amber2 hover:underline">
                        Try again
                    </button>
                </div>
            )}

            <div className="flex-1 min-h-0 mx-card overflow-hidden">
                {!ready && error ? (
                    <Centered icon={AlertTriangle}>
                        <p className="text-[12px] text-ink-secondary mb-3">{error}</p>
                        <button type="button" onClick={retry} className="btn-secondary">
                            Try again
                        </button>
                    </Centered>
                ) : !ready ? (
                    <div className="h-full flex items-center justify-center">
                        <Loader2 className="animate-spin text-amber2" size={24} />
                    </div>
                ) : tracks.length === 0 ? (
                    <Centered icon={Music}>
                        <p className="text-[12px] font-medium text-ink-secondary">
                            {total > 0 || text
                                ? 'No tracks match this filter.'
                                : 'No longer version found in your library. A SoundCloud search may find some.'}
                        </p>
                    </Centered>
                ) : (
                    <TrackTable
                        tracks={tracks}
                        onSelectTrack={onSelectTrack}
                        onEditTrack={onEditTrack}
                        onPlay={onPlayTrack}
                        playlistId="EXTENDED_VERSIONS"
                        customColumns={columns}
                        columnsStorageKey={TABLE_COLUMNS_KEY}
                        defaultColumnIds={TABLE_COLUMNS}
                    />
                )}
            </div>

            <div className="mt-3 px-3 py-2 bg-amber2/5 border border-amber2/15 rounded-mx-sm flex items-center gap-2">
                <Maximize2 size={13} className="text-amber2 shrink-0" />
                <p className="text-tiny text-ink-secondary leading-relaxed">
                    {summary ? `${summary} ` : ''}
                    Click a longer version to play it, open it on SoundCloud, confirm or dismiss it.
                    Nothing is downloaded and your tracks stay as they are.
                </p>
            </div>
        </div>
    );
};

export default ExtendedVersionsView;
