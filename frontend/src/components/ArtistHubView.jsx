import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
    ArrowLeft,
    Cloud,
    Copy,
    GitMerge,
    ListMusic,
    Loader2,
    Plus,
    RefreshCw,
    RotateCw,
    Search,
    Star,
    StarOff,
    User,
} from 'lucide-react';
import api from '../api/api';
import { confirmModal } from './ConfirmModal';
import { useContextMenu } from './shared/ContextMenu';
import MergeDialog from './artistHub/MergeDialog';
import ProjectionPanel from './artistHub/ProjectionPanel';
import ArtistDetail, { ArtistDetailActions, ArtistDetailSummary } from './artistHub/ArtistDetail';
import LocalTracksPanel from './artistHub/LocalTracksPanel';
import {
    fetchLocalTracks,
    linksErrorMessage,
    setTrackAssignment,
} from './artistHub/artistLinksApi';
import { LOCAL_ROLE_LABEL } from './artistHub/linksCopy';
import { fetchMergeCandidates } from './artistHub/artistHubApi';
import { catalogueErrorMessage, fetchCatalogue } from './artistHub/artistCatalogueApi';
import { splitCatalogue } from './artistHub/catalogueCopy';
import {
    discoveryErrorMessage,
    fetchDiscovery,
    fetchSyncStatus,
    runBackgroundSync,
} from './artistHub/artistDiscoveryApi';
import {
    SYNC_MODE_HINTS,
    callBudgetNote,
    candidateFacts,
    coOccurrenceNote,
    emptyNote,
    exclusionNote,
    idleSentence,
    lastSyncedLabel,
    relatedNote,
    runSummary,
    seedLine,
    syncStateNote,
} from './artistHub/discoveryCopy';
import { ARTIST_SYNC_STATUS_POLL_MS } from '../config/constants';
import { reloadOnLibraryTracksChanged } from '../utils/libraryEvents';
import useArtistCatalogue from './artistHub/useArtistCatalogue';
import useArtistDetailActions from './artistHub/useArtistDetailActions';

/**
 * ArtistHubView — the Artists tab. Left: curated favourites (link state, sync
 * mode, per-artist Update). Right: a three-tab panel — the Tier-1 local backlog,
 * the complete "All artists" list, and the SoundCloud discovery tab.
 *
 * Selecting an artist opens `artistHub/ArtistDetail` — owned beside missing on
 * SoundCloud. A catalogue fetch happens on selection, on the row's Update button, or in
 * the idle background pass — favourited artists only, never speculatively (owner's ToU
 * guardrail).
 *
 * Discovery (`GET /api/artists/discover`) is live: one `/related` hop per linked
 * favourite plus a zero-call co-occurrence pass over already-cached catalogues. The
 * panel renders the per-source state, so an empty list never reads as "nobody found"
 * when a source failed, hit the call cap or was never queried.
 *
 * Background sync (`/api/artists/sync/*`) honours the per-artist Auto / Review / Off
 * mode. It refreshes catalogues and **never downloads** — a download stays a button the
 * user presses. Every sentence about it comes from `artistHub/discoveryCopy.js`, which
 * is unit-tested precisely because this screen has shipped fabricated absence before.
 */

const SYNC_MODES = [
    { id: 'auto', label: 'Auto' },
    { id: 'review', label: 'Review' },
    { id: 'off', label: 'Off' },
];

const SUGGEST_TAB_BACKLOG = 'backlog';
const SUGGEST_TAB_ALL = 'all';
const SUGGEST_TAB_DISCOVER = 'discover';

const BROWSE_SORTS = [
    { id: 'name', label: 'A–Z' },
    { id: 'tracks', label: 'Most tracks' },
];

// One page of GET /api/artists/browse. Matches the route's own default so the
// first page is never shorter than what "Load more" then pages past.
const ARTIST_BROWSE_PAGE_SIZE = 100;

// "Sync now" runs the same idle pass the scheduler runs, on demand. It refreshes the
// catalogues of favourites whose mode is Auto or Review, under one hard call budget, and
// it queues nothing — a download stays a button the user presses.
const SYNC_NOW_TITLE =
    'Refresh the SoundCloud catalogues of your Auto/Review favourites now. Caps: 20 artists ' +
    'and 60 calls per pass. It never downloads anything.';

const SC_NOT_LINKED_REASON =
    'Not linked to SoundCloud yet — open this artist and use "Link SoundCloud profile".';

const linksFavouriteOnlyReason = (name) =>
    `Add ${name || 'this artist'} to your favourites to find and keep their links.`;

const scFavouriteOnlyReason = (name) =>
    `Add ${name || 'this artist'} to your favourites first — a SoundCloud catalogue is only ` +
    'ever fetched for artists you favourited.';

const MAX_INITIALS = 2;

const initialsOf = (name) =>
    String(name || '?')
        .split(/\s+/)
        .filter(Boolean)
        .slice(0, MAX_INITIALS)
        .map((part) => part[0].toUpperCase())
        .join('') || '?';

const artworkUrl = (path) =>
    `${api.defaults.baseURL || ''}/api/artwork?path=${encodeURIComponent(path)}`;

const ArtistAvatar = ({ name, artwork, small = false }) => {
    const box = small ? 'w-8 h-8 text-[10px]' : 'w-10 h-10 text-[12px]';
    return (
        <div
            className={`${box} rounded-full bg-mx-shell border border-white/5 flex items-center justify-center overflow-hidden shrink-0 font-bold text-ink-secondary`}
        >
            {artwork ? (
                <img
                    src={artworkUrl(artwork)}
                    alt={name}
                    className="w-full h-full object-cover"
                    loading="lazy"
                    onError={(e) => {
                        e.target.style.display = 'none';
                    }}
                />
            ) : (
                initialsOf(name)
            )}
        </div>
    );
};

const ScLinkChip = ({ linked }) =>
    linked ? (
        <span className="flex items-center gap-1.5 px-2 py-[3px] rounded-mx-xs text-[10px] text-ok bg-ok/[0.07] border border-ok/30 whitespace-nowrap">
            <span className="w-1.5 h-1.5 rounded-full bg-ok" />
            SC linked
        </span>
    ) : (
        <span className="flex items-center gap-1.5 px-2 py-[3px] rounded-mx-xs text-[10px] text-ink-muted bg-mx-card border border-line-subtle whitespace-nowrap">
            <span className="w-1.5 h-1.5 rounded-full bg-ink-placeholder" />
            not linked
        </span>
    );

const Segmented = ({ options, value, onChange, titleFor }) => (
    <div className="inline-flex rounded-mx-sm overflow-hidden border border-line-subtle bg-mx-input">
        {options.map((option) => {
            const on = value === option.id;
            return (
                <button
                    key={option.id}
                    type="button"
                    title={titleFor ? titleFor(option) : option.label}
                    onClick={(e) => {
                        e.stopPropagation();
                        onChange(option.id);
                    }}
                    className={`px-2 py-[3px] text-[10px] border-r border-line-subtle last:border-r-0 transition-colors ${
                        on
                            ? 'bg-amber2/10 text-amber2 font-semibold'
                            : 'text-ink-muted hover:text-ink-secondary hover:bg-mx-hover'
                    }`}
                >
                    {option.label}
                </button>
            );
        })}
    </div>
);

const SyncModeControl = ({ value, onChange }) => (
    <Segmented
        options={SYNC_MODES}
        value={value || 'off'}
        onChange={onChange}
        titleFor={(mode) => SYNC_MODE_HINTS[mode.id] || `Sync mode: ${mode.label}`}
    />
);

/** One suggestion from `GET /api/artists/discover`. Only measured facts are printed. */
const DiscoveryRow = ({ candidate, busy, onAdd }) => {
    const facts = candidateFacts(candidate);
    const seeds = seedLine(candidate);
    return (
        <div className="flex items-center gap-3 px-3 py-2 mb-1.5 rounded-xl bg-mx-card/40 border border-white/5 transition-all">
            <ArtistAvatar name={candidate.name} artwork="" small />
            <div className="flex-1 min-w-0">
                <div className="flex items-center gap-2 min-w-0">
                    {candidate.permalink_url ? (
                        <a
                            href={candidate.permalink_url}
                            target="_blank"
                            rel="noreferrer"
                            onClick={(e) => e.stopPropagation()}
                            className="font-semibold text-[13px] text-ink-primary truncate hover:text-amber2"
                            title={`Open ${candidate.name} on SoundCloud`}
                        >
                            {candidate.name}
                        </a>
                    ) : (
                        <span className="font-semibold text-[13px] text-ink-primary truncate">
                            {candidate.name}
                        </span>
                    )}
                    {candidate.co_signal > 1 && (
                        <span className="px-1.5 py-[1px] rounded-mx-xs text-[9px] font-semibold uppercase tracking-wider bg-amber2/10 border border-amber2/30 text-amber2 shrink-0">
                            {candidate.co_signal}× seeded
                        </span>
                    )}
                </div>
                {facts.length > 0 && (
                    <div className="mt-0.5 text-[11.5px] text-ink-muted font-mono truncate">
                        {facts.join(' · ')}
                    </div>
                )}
                {seeds && <div className="mt-0.5 text-[11px] text-ink-muted truncate">{seeds}</div>}
            </div>
            <button
                type="button"
                disabled={busy}
                onClick={() => onAdd(candidate)}
                title={`Add ${candidate.name} to your favourite artists`}
                className="flex items-center gap-1.5 px-2.5 py-1 rounded-mx-sm text-[11px] bg-mx-card border border-line-subtle text-ink-primary hover:border-amber2/50 hover:text-amber2 transition-colors disabled:opacity-40 shrink-0"
            >
                {busy ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />}
                Add
            </button>
        </div>
    );
};

/** A source that could not answer. Never rendered as an empty result. */
const SourceNote = ({ children }) =>
    children ? (
        <div className="mb-2 px-2.5 py-2 rounded-mx-sm bg-amber2/[0.06] border border-amber2/25 text-[11.5px] text-ink-secondary leading-relaxed">
            {children}
        </div>
    ) : null;

const PanelHead = ({ label, right }) => (
    <div className="flex items-center gap-2 px-3.5 py-2.5 border-b border-line-subtle">
        <span className="text-[10px] font-semibold uppercase tracking-[0.08em] text-ink-muted">
            {label}
        </span>
        <div className="flex-1" />
        {right}
    </div>
);

const EmptyHint = ({ children }) => (
    <div className="px-3 py-8 text-center text-[12px] text-ink-muted">{children}</div>
);

const AliasNote = ({ names }) => {
    const aliases = (names?.length || 1) - 1;
    if (aliases <= 0) return null;
    return (
        <span>
            · {aliases} {aliases === 1 ? 'alias' : 'aliases'} merged
        </span>
    );
};

/** One row of the right-hand panel. `action` is the trailing control (Add / star). */
const SuggestionRow = ({ row, onOpen, action, onContextMenu }) => (
    <div
        role="button"
        tabIndex={0}
        onClick={() => onOpen(row)}
        onContextMenu={(e) => onContextMenu?.(e, row)}
        onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onOpen(row);
            }
        }}
        className="flex items-center gap-3 px-3 py-2 mb-1.5 rounded-xl bg-mx-card/40 hover:bg-amber2/10 border border-white/5 hover:border-amber2/50 cursor-pointer transition-all"
    >
        <ArtistAvatar name={row.name} artwork={row.artwork} small />
        <div className="flex-1 min-w-0">
            <div className="font-semibold text-[13px] text-ink-primary truncate">{row.name}</div>
            <div className="mt-0.5 flex items-center gap-2 text-[11.5px] text-ink-muted flex-wrap">
                <span className="font-mono">{row.track_count} tracks</span>
                <AliasNote names={row.library_names} />
            </div>
        </div>
        {action}
    </div>
);

const HUB_SEARCH_DEBOUNCE_MS = 250;

const ArtistHubView = ({ active, onSelectTrack, onEditTrack, onPlayTrack, libraryStatus }) => {
    const [favourites, setFavourites] = useState([]);
    const [backlog, setBacklog] = useState([]);
    const [backlogTotal, setBacklogTotal] = useState(0);
    const [isLoading, setIsLoading] = useState(false);
    const [hubRequested, setHubRequested] = useState(false);
    const [searchTerm, setSearchTerm] = useState('');
    const [trackFilter, setTrackFilter] = useState('');
    const [selected, setSelected] = useState(null);
    // GET /api/artists/{id}/local-tracks — every library track that is theirs, with its
    // role. null = not loaded for the selected artist yet.
    const [local, setLocal] = useState(null);
    const [tracksLoading, setTracksLoading] = useState(false);
    // Bumped after a SoundCloud link / unlink so the links strip re-reads that account.
    const [linksRefreshToken, setLinksRefreshToken] = useState(0);
    const [busyId, setBusyId] = useState(null);
    // Which favourite row is currently fetching its catalogue from the Update button.
    const [updatingId, setUpdatingId] = useState(null);
    const [suggestTab, setSuggestTab] = useState(SUGGEST_TAB_BACKLOG);
    const [browseRows, setBrowseRows] = useState([]);
    const [browseTotal, setBrowseTotal] = useState(0);
    const [browseSort, setBrowseSort] = useState(BROWSE_SORTS[0].id);
    const [browseLoading, setBrowseLoading] = useState(false);
    const [browseAppending, setBrowseAppending] = useState(false);
    const [browseError, setBrowseError] = useState(false);
    // null = never fetched. The panel must not render "nothing found" for a source it
    // has not asked yet, so absence of a payload is its own state.
    const [discovery, setDiscovery] = useState(null);
    const [discoveryLoading, setDiscoveryLoading] = useState(false);
    const [discoveryError, setDiscoveryError] = useState('');
    // GET /api/artists/sync/status — idle verdict, opt-in flag and the last run record.
    const [syncStatus, setSyncStatus] = useState(null);
    const [syncBusy, setSyncBusy] = useState(false);
    const [mergeOpen, setMergeOpen] = useState(false);
    const [mergeSeed, setMergeSeed] = useState(null);
    // null = not scanned (or the scan failed) — the affordance stays honest about
    // not knowing instead of rendering a confident "0".
    const [duplicateCount, setDuplicateCount] = useState(null);
    // Bumped whenever something the Rekordbox projection mirrors has changed
    // (a favourite, a merge), so the panel re-reads its state instead of drifting.
    const [projectionToken, setProjectionToken] = useState(0);

    // Browse requests are debounced and "Load more" runs against a moving offset,
    // so a slow earlier response must not overwrite a newer list.
    const browseSeqRef = useRef(0);

    const loadHub = useCallback(async (query = '') => {
        setIsLoading(true);
        try {
            // The backlog is truncated server-side. Filtering only the rows we already
            // hold would silently hide every artist ranked below the limit, so the
            // search term goes to the server and is applied before truncation.
            const res = await api.get('/api/artists/hub', { params: query ? { q: query } : {} });
            setFavourites(res.data?.favourites ?? []);
            setBacklog(res.data?.backlog ?? []);
            setBacklogTotal(res.data?.backlog_total ?? (res.data?.backlog ?? []).length);
        } catch (e) {
            console.error('[ArtistHub] failed to load the hub', e);
            toast.error('Failed to load the artist hub');
        } finally {
            setIsLoading(false);
        }
    }, []);

    // Ambient badge: a failed scan must not toast — the user did not ask for it.
    const loadDuplicateCount = useCallback(async () => {
        try {
            const groups = await fetchMergeCandidates();
            setDuplicateCount(groups.length);
        } catch (e) {
            console.error('[ArtistHub] duplicate scan failed', e);
            setDuplicateCount(null);
        }
    }, []);

    // Discovery costs SoundCloud calls, so it fires when the tab is opened or the
    // reload button is pressed — never on mount, never on a poll.
    const loadDiscovery = useCallback(async () => {
        setDiscoveryLoading(true);
        setDiscoveryError('');
        try {
            setDiscovery(await fetchDiscovery());
        } catch (e) {
            console.error('[ArtistHub] discovery failed', e);
            // The payload is gone, so the panel has no per-source state to show. Keep
            // the previous list rather than replacing it with a misleading empty one.
            setDiscoveryError(
                discoveryErrorMessage(e, 'Could not reach the backend for suggestions.')
            );
        } finally {
            setDiscoveryLoading(false);
        }
    }, []);

    // Read-only and cheap (a probe sweep + one sidecar read); safe to poll while the
    // tab is open so the idle line stays true instead of going stale.
    const loadSyncStatus = useCallback(async () => {
        try {
            setSyncStatus(await fetchSyncStatus());
        } catch (e) {
            console.error('[ArtistHub] sync status failed', e);
            setSyncStatus(null);
        }
    }, []);

    const loadBrowse = useCallback(async ({ query, sort, offset, append }) => {
        const seq = (browseSeqRef.current += 1);
        if (append) {
            setBrowseAppending(true);
        } else {
            setBrowseLoading(true);
            setBrowseAppending(false);
        }
        try {
            const res = await api.get('/api/artists/browse', {
                params: { q: query, sort, limit: ARTIST_BROWSE_PAGE_SIZE, offset },
            });
            if (browseSeqRef.current !== seq) return;
            const rows = res.data?.artists ?? [];
            setBrowseRows((current) => (append ? [...current, ...rows] : rows));
            setBrowseTotal((current) => {
                const total = res.data?.total;
                if (typeof total === 'number') return total;
                return append ? current : rows.length;
            });
            setBrowseError(false);
        } catch (e) {
            if (browseSeqRef.current !== seq) return;
            console.error('[ArtistHub] failed to load the artist list', e);
            toast.error('Failed to load the artist list');
            // An empty list after a failure must not read as "you own no artists".
            setBrowseError(true);
            if (!append) {
                setBrowseRows([]);
                setBrowseTotal(0);
            }
        } finally {
            if (browseSeqRef.current === seq) {
                setBrowseLoading(false);
                setBrowseAppending(false);
            }
        }
    }, []);

    useEffect(() => {
        setSelected(null);
        setLocal(null);
        setHubRequested(false);
        setBrowseRows([]);
        setBrowseTotal(0);
        setDuplicateCount(null);
        // The "already yours" exclusion is measured against the loaded library, so a
        // library swap invalidates the whole discovery payload, not just its counts.
        setDiscovery(null);
        setDiscoveryError('');
    }, [libraryStatus?.loaded]);

    // The view stays mounted behind the other library tabs, so the fetch waits
    // for the tab to actually be shown instead of firing on every app boot.
    useEffect(() => {
        if (!active || hubRequested) return;
        setHubRequested(true);
        loadHub();
        loadDuplicateCount();
        loadSyncStatus();
    }, [active, hubRequested, loadHub, loadDuplicateCount, loadSyncStatus]);

    // Keep the idle line and the last-run record current while the tab is open. Stops
    // the moment the user leaves — there is nothing to explain on a hidden tab.
    useEffect(() => {
        if (!active) return undefined;
        const handle = setInterval(loadSyncStatus, ARTIST_SYNC_STATUS_POLL_MS);
        return () => clearInterval(handle);
    }, [active, loadSyncStatus]);

    // The first visit to the Discover tab fetches; later visits reuse what is loaded
    // until the user presses reload. A tab switch must not spend a call budget.
    useEffect(() => {
        if (!active || suggestTab !== SUGGEST_TAB_DISCOVER) return;
        if (discovery !== null || discoveryLoading || discoveryError) return;
        loadDiscovery();
    }, [active, suggestTab, discovery, discoveryLoading, discoveryError, loadDiscovery]);

    // Re-query the server as the search term changes, debounced so typing does not
    // fire a request per keystroke.
    useEffect(() => {
        if (!active || !hubRequested) return undefined;
        const handle = setTimeout(() => loadHub(searchTerm.trim()), HUB_SEARCH_DEBOUNCE_MS);
        return () => clearTimeout(handle);
    }, [active, hubRequested, searchTerm, loadHub]);

    // "All artists" pages server-side too: the term, the sort and the first page
    // all go to the server, so nothing is filtered a second time in the browser.
    useEffect(() => {
        if (!active || suggestTab !== SUGGEST_TAB_ALL) return undefined;
        setBrowseLoading(true);
        const handle = setTimeout(
            () =>
                loadBrowse({
                    query: searchTerm.trim(),
                    sort: browseSort,
                    offset: 0,
                    append: false,
                }),
            HUB_SEARCH_DEBOUNCE_MS
        );
        return () => clearTimeout(handle);
        // libraryStatus.loaded belongs here: the reset effect clears the rows when the
        // library state flips, and without this dep nothing refetches — the panel then
        // claims "no artists" for a library that is full of them.
    }, [active, suggestTab, searchTerm, browseSort, libraryStatus?.loaded, loadBrowse]);

    // The refresh button must not hand its click event to `loadHub` as a query.
    const refreshPanels = useCallback(() => {
        loadHub(searchTerm.trim());
        loadDuplicateCount();
        loadSyncStatus();
        setProjectionToken((n) => n + 1);
        if (suggestTab === SUGGEST_TAB_ALL) {
            loadBrowse({ query: searchTerm.trim(), sort: browseSort, offset: 0, append: false });
        }
        if (suggestTab === SUGGEST_TAB_DISCOVER) {
            loadDiscovery();
        }
    }, [
        browseSort,
        loadBrowse,
        loadDiscovery,
        loadDuplicateCount,
        loadHub,
        loadSyncStatus,
        searchTerm,
        suggestTab,
    ]);

    const openMergeDialog = useCallback((seed = null) => {
        setMergeSeed(seed);
        setMergeOpen(true);
    }, []);

    // A merge (or a revert) rewrites artist rows, so every cached view of them is
    // stale: the name→`art_N` index, the browse page, the hub and the projection.
    const handleMergeApplied = useCallback(() => {
        setSelected(null);
        setLocal(null);
        setProjectionToken((n) => n + 1);
        loadHub(searchTerm.trim());
        loadDuplicateCount();
        if (suggestTab === SUGGEST_TAB_ALL) {
            loadBrowse({ query: searchTerm.trim(), sort: browseSort, offset: 0, append: false });
        }
    }, [browseSort, loadBrowse, loadDuplicateCount, loadHub, searchTerm, suggestTab]);

    // One backend answer for the local half (owner refinement 2026-09-26): the Artist
    // field across every alias spelling, remix / feature credits and the user's own
    // assignments — the same set the Rekordbox projection mirrors. `seq` drops a slow
    // answer for an artist the user already left.
    const localSeqRef = useRef(0);
    const loadLocal = useCallback(async (row, { quiet = false } = {}) => {
        if (!row?.collection_id) return null;
        const seq = (localSeqRef.current += 1);
        if (!quiet) setTracksLoading(true);
        try {
            const payload = await fetchLocalTracks(row.collection_id);
            if (localSeqRef.current !== seq) return null;
            setLocal(payload);
            return payload;
        } catch (e) {
            if (localSeqRef.current !== seq) return null;
            console.error('[ArtistHub] failed to load artist tracks', e);
            toast.error(linksErrorMessage(e, `Failed to load tracks for ${row.name}`));
            return null;
        } finally {
            if (localSeqRef.current === seq) setTracksLoading(false);
        }
    }, []);

    const openArtist = useCallback(
        (row) => {
            setSelected(row);
            setLocal(null);
            setTrackFilter('');
            loadLocal(row);
        },
        [loadLocal]
    );

    // Smart Rename / Batch Comment change rows while the hub stays mounted but hidden:
    // re-read the open artist's tracks, or Play and Edit get the old file path.
    useEffect(
        () => reloadOnLibraryTracksChanged(selected, (row) => loadLocal(row, { quiet: true })),
        [selected, loadLocal]
    );

    // The three panes show the same artists from different angles, so a favourite
    // change in one of them is written into the browse rows too instead of waiting
    // for a reload — the star must never disagree with the favourites pane.
    const patchBrowseRow = useCallback((collectionId, patch) => {
        setBrowseRows((rows) =>
            rows.map((r) => (r.collection_id === collectionId ? { ...r, ...patch } : r))
        );
    }, []);

    // Both mutators report success as a boolean instead of throwing: the star
    // toggle needs the verdict to roll its optimistic flip back, and the plain
    // buttons have nothing to add to the toast a failure already raised.
    const addFavourite = useCallback(
        async (row) => {
            setBusyId(row.collection_id);
            try {
                // By name, not by id: a backlog/browse row can name an artist the
                // sidecar has never stored, and only the name path creates it.
                const res = await api.post('/api/artists/favourites', { name: row.name });
                const cid = res.data?.collection_id || row.collection_id;
                patchBrowseRow(row.collection_id, { is_favourite: true, collection_id: cid });
                toast.success(`${row.name} added to favourites`);
                setProjectionToken((n) => n + 1);
                await loadHub(searchTerm.trim());
                return true;
            } catch (e) {
                console.error('[ArtistHub] add favourite failed', e);
                toast.error(`Could not add ${row.name}`);
                return false;
            } finally {
                setBusyId(null);
            }
        },
        [loadHub, patchBrowseRow, searchTerm]
    );

    const dropFavourite = useCallback(
        async (row) => {
            setBusyId(row.collection_id);
            try {
                await api.delete(
                    `/api/artists/favourites/${encodeURIComponent(row.collection_id)}`
                );
                patchBrowseRow(row.collection_id, { is_favourite: false });
                toast.success(`${row.name} removed from favourites`);
                setProjectionToken((n) => n + 1);
                await loadHub(searchTerm.trim());
                return true;
            } catch (e) {
                console.error('[ArtistHub] remove favourite failed', e);
                toast.error(`Could not remove ${row.name}`);
                return false;
            } finally {
                setBusyId(null);
            }
        },
        [loadHub, patchBrowseRow, searchTerm]
    );

    const removeFavourite = useCallback(
        async (row) => {
            const ok = await confirmModal({
                title: 'Remove favourite?',
                message: `Remove "${row.name}" from your favourite artists? The tracks stay untouched.`,
                confirmLabel: 'Remove',
            });
            if (!ok) return;
            await dropFavourite(row);
        },
        [dropFavourite]
    );

    // Star toggle in "All artists": flips optimistically, rolls back on failure.
    // No confirm dialog — a toggle is undone by clicking it again, and the left
    // pane's Remove keeps its confirm because it is a one-way button.
    const toggleBrowseFavourite = useCallback(
        async (row) => {
            const next = !row.is_favourite;
            patchBrowseRow(row.collection_id, { is_favourite: next });
            const ok = await (next ? addFavourite(row) : dropFavourite(row));
            if (!ok) patchBrowseRow(row.collection_id, { is_favourite: !next });
        },
        [addFavourite, dropFavourite, patchBrowseRow]
    );

    const changeSyncMode = useCallback(async (row, mode) => {
        if ((row.sync_mode || 'off') === mode) return;
        const previous = row.sync_mode;
        const patch = (value) =>
            setFavourites((rows) =>
                rows.map((r) =>
                    r.collection_id === row.collection_id ? { ...r, sync_mode: value } : r
                )
            );
        patch(mode);
        try {
            await api.post(`/api/artists/${encodeURIComponent(row.collection_id)}/sync-mode`, {
                mode,
            });
        } catch (e) {
            patch(previous);
            console.error('[ArtistHub] sync-mode change failed', e);
            toast.error(`Could not set the sync mode for ${row.name}`);
        }
    }, []);

    // The row-level Update: a real catalogue fetch for one linked artist, reported with
    // the numbers it came back with. It does not open the artist — refreshing a row and
    // drilling into it are two different intents.
    const updateArtistCatalogue = useCallback(async (row) => {
        setUpdatingId(row.collection_id);
        try {
            const payload = await fetchCatalogue(row.collection_id, { refresh: true });
            if (payload?.status !== 'ok') {
                toast.error(payload?.detail || `SoundCloud returned no catalogue for ${row.name}`);
                return;
            }
            const split = splitCatalogue(payload);
            toast.success(
                `${row.name}: ${split.queueable.length} missing and queueable of ` +
                    `${split.total} tracks read`
            );
        } catch (e) {
            console.error('[ArtistHub] per-artist update failed', e);
            toast.error(catalogueErrorMessage(e, `Could not update ${row.name}`));
        } finally {
            setUpdatingId(null);
        }
    }, []);

    // A suggestion has no collection row yet — only a name (and a SoundCloud URN we do
    // NOT auto-bind: linking an account stays a manual, deliberate action).
    const addSuggestedArtist = useCallback(
        async (candidate) => {
            const ok = await addFavourite({
                collection_id: candidate.urn || candidate.name,
                name: candidate.name,
            });
            if (!ok) return;
            setDiscovery((current) =>
                current
                    ? {
                          ...current,
                          suggestions: (current.suggestions ?? []).filter(
                              (s) => s.name !== candidate.name || s.urn !== candidate.urn
                          ),
                      }
                    : current
            );
        },
        [addFavourite]
    );

    // The manual half of the background pass: same code path, same caps, run on demand.
    // `force` only bypasses the opt-in setting — a busy app still gets a refusal, and
    // the toast reports the refusal instead of pretending a sync happened.
    const syncNow = useCallback(async () => {
        setSyncBusy(true);
        try {
            const run = await runBackgroundSync({ force: true });
            const summary = runSummary(run);
            if (run?.artists_synced > 0) toast.success(summary);
            else toast(summary || 'Nothing to refresh right now.');
            await loadHub(searchTerm.trim());
        } catch (e) {
            console.error('[ArtistHub] background sync failed', e);
            toast.error(discoveryErrorMessage(e, 'Could not run the background sync'));
        } finally {
            setSyncBusy(false);
            loadSyncStatus();
        }
    }, [loadHub, loadSyncStatus, searchTerm]);

    const artistMenu = useContextMenu();

    const copyArtistName = useCallback(async (name) => {
        try {
            await navigator.clipboard.writeText(name);
            toast.success(`Copied: ${name}`);
        } catch (err) {
            console.error('[ArtistHubView] clipboard write failed', err);
            toast.error('Clipboard not available');
        }
    }, []);

    const openArtistMenu = useCallback(
        (e, row) => {
            const isFav =
                !!row.is_favourite || favourites.some((f) => f.collection_id === row.collection_id);
            const items = [
                {
                    id: 'open',
                    label: 'Show tracks',
                    icon: ListMusic,
                    onSelect: () => openArtist(row),
                },
                isFav
                    ? {
                          id: 'unfav',
                          label: 'Remove from favourites',
                          icon: StarOff,
                          danger: true,
                          onSelect: () => removeFavourite(row),
                      }
                    : {
                          id: 'fav',
                          label: 'Add to favourites',
                          icon: Star,
                          onSelect: () => addFavourite(row),
                      },
                ...(isFav
                    ? [
                          { separator: true },
                          ...SYNC_MODES.map((mode) => ({
                              id: `sync-${mode.id}`,
                              label: `Sync: ${mode.label}`,
                              hint: row.sync_mode === mode.id ? '✓' : undefined,
                              disabled: row.sync_mode === mode.id,
                              onSelect: () => changeSyncMode(row, mode.id),
                          })),
                      ]
                    : []),
                { separator: true },
                {
                    id: 'merge',
                    label: 'Merge spellings…',
                    icon: GitMerge,
                    onSelect: () => openMergeDialog(row.name),
                },
                {
                    id: 'sc-update',
                    label: 'Update from SoundCloud',
                    icon: Cloud,
                    disabled: !row.sc_linked || updatingId === row.collection_id,
                    hint: row.sc_linked ? undefined : 'not linked',
                    onSelect: () => updateArtistCatalogue(row),
                },
                {
                    id: 'copy',
                    label: 'Copy name',
                    icon: Copy,
                    onSelect: () => copyArtistName(row.name),
                },
            ];
            artistMenu.open(e, items, row.name);
        },
        [
            artistMenu,
            favourites,
            openArtist,
            addFavourite,
            removeFavourite,
            changeSyncMode,
            copyArtistName,
            openMergeDialog,
            updateArtistCatalogue,
            updatingId,
        ]
    );

    const filteredFavourites = useMemo(() => {
        const q = searchTerm.toLowerCase();
        if (!q) return favourites;
        return favourites.filter((r) => String(r.name).toLowerCase().includes(q));
    }, [favourites, searchTerm]);

    // Server-filtered already (see loadHub) — filtering again here would re-introduce
    // the bug this replaced.
    const filteredBacklog = backlog;

    const showAllArtists = suggestTab === SUGGEST_TAB_ALL;
    const showDiscover = suggestTab === SUGGEST_TAB_DISCOVER;

    // collection_id → { last_sync_at, last_error } from GET /api/artists/sync/status.
    // A favourite missing from the map has never been synced; the row then says nothing
    // rather than inventing a date.
    const syncStateById = useMemo(() => {
        const map = new Map();
        (syncStatus?.artists ?? []).forEach((row) => map.set(row.collection_id, row));
        return map;
    }, [syncStatus]);

    const suggestions = discovery?.suggestions ?? [];

    const suggestTabClass = (id) =>
        `px-2.5 py-2 text-[12px] border-b-2 transition-colors ${
            suggestTab === id
                ? 'font-semibold text-ink-primary border-amber2'
                : 'text-ink-muted border-transparent hover:text-ink-secondary'
        }`;

    const loadMoreArtists = useCallback(
        () =>
            loadBrowse({
                query: searchTerm.trim(),
                sort: browseSort,
                offset: browseRows.length,
                append: true,
            }),
        [browseRows.length, browseSort, loadBrowse, searchTerm]
    );

    const browseEmptyHint = useMemo(() => {
        if (browseError) return 'Could not load the artist list — refresh to try again.';
        if (!libraryStatus?.loaded) return 'Load a library to browse your artists.';
        return searchTerm.trim()
            ? 'No artist in your library matches that search.'
            : 'The loaded library has no artists.';
    }, [browseError, libraryStatus?.loaded, searchTerm]);

    const localTotal = Number(local?.counts?.total) || 0;

    /**
     * Assign / exclude / clear one track for the open artist, then re-read the local half
     * so filters, counts and badges come from the backend again. Resolves to the track's
     * new row (null when it no longer belongs to the artist, or on failure).
     */
    const handleAssign = useCallback(
        async (trackId, { action, role } = {}) => {
            if (!selected || trackId == null) return null;
            try {
                const res = await setTrackAssignment(selected.collection_id, trackId, {
                    action,
                    role,
                    name: selected.name,
                });
                if (action === 'exclude') toast(`Removed from ${selected.name}`);
                else if (action === 'clear') toast('Back to automatic');
                else toast.success(`${LOCAL_ROLE_LABEL[role] || 'Assigned'} · ${selected.name}`);
                await loadLocal(selected, { quiet: true });
                // The artist's Rekordbox playlist follows this set on the next sync.
                setProjectionToken((n) => n + 1);
                return res?.track ?? null;
            } catch (e) {
                console.error('[ArtistHub] track assignment failed', e);
                toast.error(linksErrorMessage(e, 'Could not change that assignment.'));
                return null;
            }
        },
        [loadLocal, selected]
    );

    // A catalogue may only be read for an artist the store actually holds — that is a
    // favourite, or one already bound to an account. A browse row for an artist nobody
    // favourited has no collection row yet, so asking would 404.
    const selectedIsFavourite = useMemo(
        () =>
            !!selected &&
            (favourites.some((f) => f.collection_id === selected.collection_id) ||
                !!selected.favourite),
        [favourites, selected]
    );
    const scEnabled = !!selected && (selectedIsFavourite || !!selected.sc_linked);
    const scDisabledReason = scFavouriteOnlyReason(selected?.name);

    const catalogue = useArtistCatalogue({
        collectionId: selected?.collection_id,
        enabled: scEnabled,
    });

    // A link change flips `sc_linked` on the rows behind the detail view, and makes a
    // different account's links readable — the strip re-reads them.
    const handleLinkChanged = useCallback(() => {
        setLinksRefreshToken((n) => n + 1);
        loadHub(searchTerm.trim());
        if (suggestTab === SUGGEST_TAB_ALL) {
            loadBrowse({ query: searchTerm.trim(), sort: browseSort, offset: 0, append: false });
        }
    }, [browseSort, loadBrowse, loadHub, searchTerm, suggestTab]);

    const detailActions = useArtistDetailActions({
        artist: selected,
        catalogue,
        onLinkChanged: handleLinkChanged,
    });

    return (
        <div className="h-full flex flex-col p-4">
            {/* Header — back + artist name when one is open, else refresh + search */}
            <div className="flex flex-wrap justify-between items-center mb-4 gap-x-4 gap-y-2">
                {selected ? (
                    <div className="flex items-center gap-4 flex-1 min-w-[16rem]">
                        <button
                            onClick={() => setSelected(null)}
                            title="Back to all artists"
                            aria-label="Back to all artists"
                            className="flex items-center gap-1.5 pl-2 pr-3 py-1.5 hover:bg-white/10 rounded-full transition-colors text-ink-secondary hover:text-white shrink-0"
                        >
                            <ArrowLeft size={20} />
                            <span className="text-sm font-medium">Artists</span>
                        </button>
                        <div className="min-w-0">
                            <h1 className="text-2xl font-bold text-white flex items-center gap-2.5 truncate">
                                <User size={26} className="text-amber2 shrink-0" />
                                <span className="truncate">{selected.name}</span>
                            </h1>
                            <ArtistDetailSummary
                                localShown={localTotal}
                                localTotal={localTotal}
                                catalogue={catalogue}
                                scEnabled={scEnabled}
                            />
                        </div>
                    </div>
                ) : (
                    <div />
                )}

                <div className="flex items-center gap-3 min-w-0 ml-auto flex-wrap justify-end">
                    {selected && (
                        <ArtistDetailActions
                            artist={selected}
                            catalogue={catalogue}
                            actions={detailActions}
                            scEnabled={scEnabled}
                            disabledReason={scDisabledReason}
                        />
                    )}
                    {!selected && (
                        <button
                            onClick={() => openMergeDialog(null)}
                            title={
                                duplicateCount === null
                                    ? 'Open the merge screen — the duplicate scan has not run'
                                    : duplicateCount > 0
                                      ? `${duplicateCount} artist${
                                            duplicateCount === 1 ? '' : 's'
                                        } spelled more than one way — review and merge`
                                      : 'No duplicate spellings found — opens the merge screen and its run history'
                            }
                            className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-mx-sm text-[11px] border transition-colors ${
                                duplicateCount > 0
                                    ? 'bg-amber2/10 border-amber2/40 text-amber2 hover:bg-amber2/20'
                                    : 'bg-mx-card border-line-subtle text-ink-muted hover:text-ink-secondary'
                            }`}
                        >
                            <GitMerge size={13} />
                            {duplicateCount === null
                                ? 'Duplicates'
                                : duplicateCount > 0
                                  ? `Duplicates · ${duplicateCount}`
                                  : 'No duplicates'}
                        </button>
                    )}
                    {!selected && (
                        <button
                            onClick={refreshPanels}
                            disabled={isLoading}
                            className={`p-2 rounded-full transition-all border border-white/5 hover:bg-white/10 text-ink-secondary hover:text-amber2 ${
                                isLoading ? 'animate-spin opacity-50' : ''
                            }`}
                            title="Refresh the hub"
                        >
                            <RotateCw size={16} />
                        </button>
                    )}
                    <div className="relative group w-64">
                        <Search
                            size={16}
                            className="absolute left-3 top-1/2 -translate-y-1/2 text-ink-muted group-focus-within:text-amber2 transition-colors"
                        />
                        <input
                            className="input-glass w-full pl-10 bg-black/20 text-sm rounded-full py-2"
                            placeholder={selected ? 'Search tracks...' : 'Search artists...'}
                            value={selected ? trackFilter : searchTerm}
                            onChange={(e) =>
                                selected
                                    ? setTrackFilter(e.target.value)
                                    : setSearchTerm(e.target.value)
                            }
                        />
                    </div>
                </div>
            </div>

            {selected ? (
                <ArtistDetail
                    artist={selected}
                    catalogue={catalogue}
                    actions={detailActions}
                    scEnabled={scEnabled}
                    disabledReason={scDisabledReason}
                    linksDisabledReason={linksFavouriteOnlyReason(selected?.name)}
                    linksRefreshToken={linksRefreshToken}
                >
                    <LocalTracksPanel
                        artist={selected}
                        local={local}
                        loading={tracksLoading}
                        trackFilter={trackFilter}
                        onSelectTrack={onSelectTrack}
                        onEditTrack={onEditTrack}
                        onPlayTrack={onPlayTrack}
                        onAssign={handleAssign}
                    />
                </ArtistDetail>
            ) : (
                <div className="flex-1 min-h-0 grid grid-cols-1 xl:grid-cols-[1fr_400px] gap-4">
                    {/* Favourites */}
                    <div className="bg-mx-panel border border-line-subtle rounded-xl flex flex-col min-h-0 overflow-hidden">
                        <PanelHead
                            label={`Favourite artists · ${favourites.length}`}
                            right={
                                <button
                                    type="button"
                                    disabled={syncBusy || favourites.length === 0}
                                    title={
                                        favourites.length === 0
                                            ? 'Favourite an artist first — a pass only refreshes favourites.'
                                            : SYNC_NOW_TITLE
                                    }
                                    onClick={syncNow}
                                    className="flex items-center gap-1.5 px-2.5 py-1 rounded-mx-sm text-[11px] bg-mx-card border border-line-subtle text-ink-primary hover:border-amber2/50 hover:text-amber2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:text-ink-muted disabled:hover:border-line-subtle"
                                >
                                    {syncBusy ? (
                                        <Loader2 size={12} className="animate-spin" />
                                    ) : (
                                        <RefreshCw size={12} />
                                    )}
                                    Sync now
                                </button>
                            }
                        />

                        <div className="flex-1 min-h-0 overflow-y-auto p-3">
                            {isLoading && favourites.length === 0 ? (
                                <EmptyHint>Loading…</EmptyHint>
                            ) : filteredFavourites.length === 0 ? (
                                <EmptyHint>
                                    {favourites.length === 0
                                        ? 'No favourite artists yet — add one from the suggestions on the right.'
                                        : 'No favourite matches that search.'}
                                </EmptyHint>
                            ) : (
                                filteredFavourites.map((row) => {
                                    return (
                                        <div
                                            key={row.collection_id}
                                            role="button"
                                            tabIndex={0}
                                            onClick={() => openArtist(row)}
                                            onContextMenu={(e) => openArtistMenu(e, row)}
                                            onKeyDown={(e) => {
                                                if (e.key === 'Enter' || e.key === ' ') {
                                                    e.preventDefault();
                                                    openArtist(row);
                                                }
                                            }}
                                            className="flex items-center gap-3 px-3 py-2.5 mb-1.5 rounded-xl bg-mx-card/40 hover:bg-amber2/10 border border-white/5 hover:border-amber2/50 cursor-pointer transition-all"
                                        >
                                            <ArtistAvatar name={row.name} artwork={row.artwork} />
                                            <div className="flex-1 min-w-0">
                                                <div className="font-semibold text-[13px] text-ink-primary truncate">
                                                    {row.name}
                                                </div>
                                                <div className="mt-0.5 flex items-center gap-2 text-[11.5px] text-ink-muted flex-wrap">
                                                    <span className="font-mono">
                                                        {row.track_count} tracks
                                                    </span>
                                                    <AliasNote names={row.library_names} />
                                                    {(() => {
                                                        const state = syncStateById.get(
                                                            row.collection_id
                                                        );
                                                        const label = lastSyncedLabel(
                                                            state?.last_sync_at
                                                        );
                                                        if (!label) return null;
                                                        const note = syncStateNote(
                                                            state?.last_error
                                                        );
                                                        return (
                                                            <span
                                                                title={note.title}
                                                                className={note.className}
                                                            >
                                                                · {label}
                                                                {note.suffix}
                                                            </span>
                                                        );
                                                    })()}
                                                </div>
                                            </div>
                                            <div className="flex items-center gap-2 shrink-0">
                                                <ScLinkChip linked={!!row.sc_linked} />
                                                <SyncModeControl
                                                    value={row.sync_mode}
                                                    onChange={(mode) => changeSyncMode(row, mode)}
                                                />
                                                <button
                                                    disabled={
                                                        !row.sc_linked ||
                                                        updatingId === row.collection_id
                                                    }
                                                    title={
                                                        row.sc_linked
                                                            ? `Fetch ${row.name}'s catalogue from SoundCloud now`
                                                            : SC_NOT_LINKED_REASON
                                                    }
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        updateArtistCatalogue(row);
                                                    }}
                                                    className="flex items-center gap-1.5 px-2.5 py-1 rounded-mx-sm text-[11px] bg-mx-card border border-line-subtle text-ink-primary hover:border-amber2/50 hover:text-amber2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:text-ink-muted disabled:hover:border-line-subtle"
                                                >
                                                    {updatingId === row.collection_id ? (
                                                        <Loader2
                                                            size={12}
                                                            className="animate-spin"
                                                        />
                                                    ) : (
                                                        <RefreshCw size={12} />
                                                    )}
                                                    Update
                                                </button>
                                                <button
                                                    disabled={busyId === row.collection_id}
                                                    title="Remove from favourites"
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        removeFavourite(row);
                                                    }}
                                                    className="p-1.5 rounded-mx-sm text-amber2 hover:text-bad hover:bg-bad/10 transition-colors disabled:opacity-40"
                                                >
                                                    <Star size={14} fill="currentColor" />
                                                </button>
                                            </div>
                                        </div>
                                    );
                                })
                            )}
                        </div>

                        <div className="border-t border-line-subtle px-3.5 py-2.5 text-[11.5px] text-ink-muted leading-relaxed">
                            <b className="text-ink-secondary font-semibold">Update</b> fetches one
                            artist's SoundCloud catalogue now.{' '}
                            <b className="text-ink-secondary font-semibold">Auto</b> and{' '}
                            <b className="text-ink-secondary font-semibold">Review</b> put the
                            artist into the background pass — <b>Off</b> skips them entirely.
                            Neither mode ever downloads: a pass refreshes the catalogue, and every
                            download stays a button you press.
                            <div className="mt-1.5 flex items-center gap-2 flex-wrap">
                                <span
                                    className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                                        syncStatus?.idle ? 'bg-ok' : 'bg-ink-placeholder'
                                    }`}
                                />
                                <span className="text-ink-secondary">
                                    {idleSentence(syncStatus)}
                                </span>
                                {syncStatus && !syncStatus.enabled && (
                                    <span className="text-ink-muted">
                                        Background sync is off — turn it on in Settings → Network,
                                        or press Sync now.
                                    </span>
                                )}
                            </div>
                            {syncStatus?.last_run && (
                                <div className="mt-1 text-ink-muted">
                                    Last pass: {runSummary(syncStatus.last_run)}
                                </div>
                            )}
                            {(syncStatus?.unobservable?.length ?? 0) > 0 && (
                                <div className="mt-1 text-ink-muted">
                                    Not everything is observable — {syncStatus.unobservable.length}{' '}
                                    load path
                                    {syncStatus.unobservable.length === 1 ? '' : 's'} report
                                    nothing, so "idle" is a best reading, not a proof.
                                </div>
                            )}
                        </div>
                    </div>

                    {/* Suggestions */}
                    <div className="flex flex-col gap-4 min-h-0">
                        <div className="bg-mx-panel border border-line-subtle rounded-xl flex flex-col min-h-0 overflow-hidden">
                            <div className="flex items-stretch px-3 border-b border-line-subtle">
                                <button
                                    type="button"
                                    onClick={() => setSuggestTab(SUGGEST_TAB_BACKLOG)}
                                    className={suggestTabClass(SUGGEST_TAB_BACKLOG)}
                                >
                                    From your library
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setSuggestTab(SUGGEST_TAB_ALL)}
                                    className={suggestTabClass(SUGGEST_TAB_ALL)}
                                >
                                    All artists
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setSuggestTab(SUGGEST_TAB_DISCOVER)}
                                    title="Artists you do not own yet, from SoundCloud's related accounts plus the catalogues already cached here"
                                    className={`flex items-center gap-1.5 ${suggestTabClass(
                                        SUGGEST_TAB_DISCOVER
                                    )}`}
                                >
                                    <Cloud size={13} />
                                    Discover
                                </button>
                            </div>

                            {showDiscover ? (
                                <PanelHead
                                    label={
                                        discovery
                                            ? `Discover · ${suggestions.length} suggested from ${discovery.favourites} favourite${
                                                  discovery.favourites === 1 ? '' : 's'
                                              }`
                                            : 'Discover · SoundCloud'
                                    }
                                    right={
                                        <div className="flex items-center gap-2">
                                            {callBudgetNote(discovery) && (
                                                <span className="font-mono text-[11px] text-ink-muted bg-black/20 rounded-full px-2 py-[2px]">
                                                    {callBudgetNote(discovery)}
                                                </span>
                                            )}
                                            <button
                                                type="button"
                                                disabled={discoveryLoading}
                                                onClick={loadDiscovery}
                                                title="Ask SoundCloud again (spends calls from the per-run cap)"
                                                className="p-1 rounded-mx-sm text-ink-muted hover:text-amber2 transition-colors disabled:opacity-40"
                                            >
                                                <RotateCw
                                                    size={13}
                                                    className={
                                                        discoveryLoading ? 'animate-spin' : ''
                                                    }
                                                />
                                            </button>
                                        </div>
                                    }
                                />
                            ) : showAllArtists ? (
                                <PanelHead
                                    label={
                                        browseTotal > browseRows.length
                                            ? `All artists · showing ${browseRows.length} of ${browseTotal}`
                                            : `All artists · ${browseTotal}`
                                    }
                                    right={
                                        <Segmented
                                            options={BROWSE_SORTS}
                                            value={browseSort}
                                            onChange={setBrowseSort}
                                            titleFor={(option) => `Sort: ${option.label}`}
                                        />
                                    }
                                />
                            ) : (
                                <PanelHead
                                    label={
                                        backlogTotal > backlog.length
                                            ? `Local backlog · top ${backlog.length} of ${backlogTotal} · ranked by owned tracks`
                                            : 'Local backlog · ranked by owned tracks'
                                    }
                                    right={
                                        <span className="font-mono text-[11px] text-ink-muted bg-black/20 rounded-full px-2 py-[2px]">
                                            0 network calls
                                        </span>
                                    }
                                />
                            )}

                            <div className="flex-1 min-h-0 overflow-y-auto p-3">
                                {showDiscover ? (
                                    <>
                                        {discoveryError && (
                                            <SourceNote>
                                                {discoveryError} Nothing below was refreshed.
                                            </SourceNote>
                                        )}
                                        {discovery && (
                                            <>
                                                <SourceNote>{relatedNote(discovery)}</SourceNote>
                                                {suggestions.length === 0 && (
                                                    <SourceNote>
                                                        {coOccurrenceNote(discovery)}
                                                    </SourceNote>
                                                )}
                                            </>
                                        )}
                                        {discoveryLoading && suggestions.length === 0 ? (
                                            <EmptyHint>Asking SoundCloud…</EmptyHint>
                                        ) : suggestions.length === 0 ? (
                                            <EmptyHint>
                                                {discovery
                                                    ? emptyNote(discovery)
                                                    : discoveryError
                                                      ? 'No suggestions loaded — the request never got through.'
                                                      : 'Open this tab to look for artists you do not own yet.'}
                                            </EmptyHint>
                                        ) : (
                                            suggestions.map((candidate) => (
                                                <DiscoveryRow
                                                    key={candidate.urn || candidate.name}
                                                    candidate={candidate}
                                                    busy={
                                                        busyId === (candidate.urn || candidate.name)
                                                    }
                                                    onAdd={addSuggestedArtist}
                                                />
                                            ))
                                        )}
                                        {discovery?.truncated && suggestions.length > 0 && (
                                            <div className="px-2.5 py-2 text-[11px] text-ink-muted">
                                                Cut short by the per-run call cap — this is part of
                                                what the sources could offer, not all of it.
                                            </div>
                                        )}
                                    </>
                                ) : showAllArtists ? (
                                    <>
                                        {browseLoading && browseRows.length === 0 ? (
                                            <EmptyHint>Loading…</EmptyHint>
                                        ) : browseRows.length === 0 ? (
                                            <EmptyHint>{browseEmptyHint}</EmptyHint>
                                        ) : (
                                            browseRows.map((row) => (
                                                <SuggestionRow
                                                    key={row.collection_id}
                                                    row={row}
                                                    onOpen={openArtist}
                                                    onContextMenu={openArtistMenu}
                                                    action={
                                                        <button
                                                            type="button"
                                                            disabled={busyId === row.collection_id}
                                                            aria-pressed={!!row.is_favourite}
                                                            title={
                                                                row.is_favourite
                                                                    ? `Remove ${row.name} from favourites`
                                                                    : `Add ${row.name} to favourites`
                                                            }
                                                            onClick={(e) => {
                                                                e.stopPropagation();
                                                                toggleBrowseFavourite(row);
                                                            }}
                                                            className={`p-1.5 rounded-mx-sm transition-colors disabled:opacity-40 shrink-0 hover:bg-amber2/10 ${
                                                                row.is_favourite
                                                                    ? 'text-amber2'
                                                                    : 'text-ink-muted hover:text-amber2'
                                                            }`}
                                                        >
                                                            {busyId === row.collection_id ? (
                                                                <Loader2
                                                                    size={14}
                                                                    className="animate-spin"
                                                                />
                                                            ) : (
                                                                <Star
                                                                    size={14}
                                                                    fill={
                                                                        row.is_favourite
                                                                            ? 'currentColor'
                                                                            : 'none'
                                                                    }
                                                                />
                                                            )}
                                                        </button>
                                                    }
                                                />
                                            ))
                                        )}
                                        {browseRows.length > 0 &&
                                            browseTotal > browseRows.length && (
                                                <button
                                                    type="button"
                                                    disabled={browseAppending}
                                                    onClick={loadMoreArtists}
                                                    className="w-full flex items-center justify-center gap-1.5 px-2.5 py-2 mt-1 rounded-mx-sm text-[11px] bg-mx-card border border-line-subtle text-ink-primary hover:border-amber2/50 hover:text-amber2 transition-colors disabled:opacity-40"
                                                >
                                                    {browseAppending && (
                                                        <Loader2
                                                            size={12}
                                                            className="animate-spin"
                                                        />
                                                    )}
                                                    Load more · {browseTotal - browseRows.length}{' '}
                                                    left
                                                </button>
                                            )}
                                    </>
                                ) : isLoading && backlog.length === 0 ? (
                                    <EmptyHint>Loading…</EmptyHint>
                                ) : filteredBacklog.length === 0 ? (
                                    <EmptyHint>
                                        {libraryStatus?.loaded
                                            ? 'Nothing left to suggest from your library.'
                                            : 'Load a library to see suggestions.'}
                                    </EmptyHint>
                                ) : (
                                    filteredBacklog.map((row) => (
                                        <SuggestionRow
                                            key={row.collection_id}
                                            row={row}
                                            onOpen={openArtist}
                                            onContextMenu={openArtistMenu}
                                            action={
                                                <button
                                                    type="button"
                                                    disabled={busyId === row.collection_id}
                                                    onClick={(e) => {
                                                        e.stopPropagation();
                                                        addFavourite(row);
                                                    }}
                                                    title={`Add ${row.name} to favourites`}
                                                    className="flex items-center gap-1.5 px-2.5 py-1 rounded-mx-sm text-[11px] bg-mx-card border border-line-subtle text-ink-primary hover:border-amber2/50 hover:text-amber2 transition-colors disabled:opacity-40 shrink-0"
                                                >
                                                    {busyId === row.collection_id ? (
                                                        <Loader2
                                                            size={12}
                                                            className="animate-spin"
                                                        />
                                                    ) : (
                                                        <Plus size={12} />
                                                    )}
                                                    Add
                                                </button>
                                            }
                                        />
                                    ))
                                )}
                            </div>

                            <div className="border-t border-line-subtle px-3.5 py-2.5 text-[11.5px] text-ink-muted">
                                {showDiscover ? (
                                    <>
                                        Seeded from your favourites — one related-artist hop per
                                        linked favourite, never a hop on a result, plus a zero-call
                                        pass over catalogues already cached here.{' '}
                                        {discovery
                                            ? exclusionNote(discovery)
                                            : 'Nothing has been asked yet.'}{' '}
                                        Add puts the artist in your favourites; linking their
                                        SoundCloud account stays a separate, manual step.
                                    </>
                                ) : showAllArtists ? (
                                    'Every artist in the loaded library. Search and sort run on the server, so nothing below the loaded page is hidden from a search. The star adds or removes a favourite — the pane on the left follows.'
                                ) : (
                                    'Artists you already own, most tracks first. Favourites are excluded. No network calls.'
                                )}
                            </div>
                        </div>

                        <ProjectionPanel refreshToken={projectionToken} />

                        <div className="rounded-xl border border-line-subtle bg-mx-input/60 p-3.5 shrink-0">
                            <div className="flex items-center gap-2 mb-1.5">
                                <RefreshCw size={14} className="text-ink-muted" />
                                <span className="text-[12px] font-semibold text-ink-secondary">
                                    Background sync
                                </span>
                                <span
                                    className={`px-1.5 py-[1px] rounded-mx-xs text-[9px] font-semibold uppercase tracking-wider border ${
                                        syncStatus?.enabled
                                            ? 'bg-ok/[0.07] border-ok/30 text-ok'
                                            : 'bg-mx-card border-line-subtle text-ink-muted'
                                    }`}
                                >
                                    {syncStatus === null
                                        ? 'unknown'
                                        : syncStatus.enabled
                                          ? 'on'
                                          : 'off'}
                                </span>
                            </div>
                            <p className="text-[11.5px] text-ink-muted leading-relaxed">
                                Runs only while the app is open and idle, only over favourites set
                                to Auto or Review, capped at 20 artists and 60 SoundCloud calls per
                                pass. It refreshes catalogues and{' '}
                                <b className="text-ink-secondary font-semibold">never downloads</b>.
                                Switch it on under Settings → Network, or press Sync now to run one
                                pass by hand.
                            </p>
                            <p className="mt-1.5 text-[11.5px] text-ink-secondary">
                                {idleSentence(syncStatus)}
                            </p>
                        </div>
                    </div>
                </div>
            )}
            {mergeOpen && (
                <MergeDialog
                    seedName={mergeSeed}
                    onClose={() => setMergeOpen(false)}
                    onApplied={handleMergeApplied}
                />
            )}
            {artistMenu.node}
        </div>
    );
};

export default ArtistHubView;
