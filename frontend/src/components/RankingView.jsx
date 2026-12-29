import React, { useState, useEffect, useMemo, useDeferredValue } from 'react';
import api from '../api/api';
import { loadListWithRetry } from '../utils/loadRetry';
import { log } from '../utils/log';
import {
    Star,
    Zap,
    SkipForward,
    SkipBack,
    Folder,
    ChevronRight,
    ChevronDown,
    Tag,
    Disc,
    Pause,
    Play,
    ListMusic,
    Search,
    ArrowRight,
    User,
    Volume2,
} from 'lucide-react';
import WaveformEditor from './WaveformEditor';
import { confirmModal } from './ConfirmModal';
import { onLibraryTracksChanged } from '../utils/libraryEvents';
import { isSameSelection, refreshTrack, refreshTracks } from '../utils/trackRefresh';
import { useContextMenu } from './shared/ContextMenu';
import { MENU_ACTIONS } from './shared/menuActions';
import { rankingSourceMenuItems } from './shared/viewMenus';
import GenreSuggestions from './GenreSuggestions';
import { useHotkeys } from 'react-hotkeys-hook';
import { toast } from 'react-hot-toast';
import {
    GENRES,
    SUBGENRE_GROUPS,
    COMPONENT_TAGS,
    TYPE_TAGS,
    hasCommentTag,
    toggleCommentTag,
} from '../config/tagTaxonomy';
import {
    SERVICE_MARK,
    changedFields,
    changedMyTags,
    createLeaveGuard,
    createSaveGate,
    emptyQueueText,
    followRow,
    formOf,
    hasUnsavedEdits,
    queueProgress,
    rankingQueue,
    rankingScreen,
    saveRankedTrack,
    spaceAction,
} from '../utils/rankingSession';
import { onOtherSoundStart } from '../utils/soundEvents';
import useShownPlayback from '../utils/useShownPlayback';

const SOURCE_ENDPOINTS = {
    playlist: '/api/playlists/tree',
    artist: '/api/artists',
    label: '/api/labels',
    album: '/api/albums',
};

const TagSection = ({ title, children }) => (
    <div>
        <div className="text-[9px] font-black text-ink-placeholder uppercase tracking-[0.2em] mb-2 px-1">
            {title}
        </div>
        {children}
    </div>
);

const TagRow = ({ tags, comment, onToggle }) => (
    <div className="flex flex-wrap gap-1.5">
        {tags.map((tag) => {
            const isActive = hasCommentTag(comment, tag);
            return (
                <button
                    key={tag}
                    type="button"
                    onClick={() => onToggle(tag)}
                    className={`px-2.5 py-1 rounded-md text-[10px] font-bold border transition-all ${
                        isActive
                            ? 'bg-amber2/20 border-amber2 text-amber2 shadow-[0_0_10px_rgba(232,164,42,0.2)]'
                            : 'bg-black/20 border-white/5 text-ink-muted hover:border-white/20 hover:text-ink-primary'
                    }`}
                >
                    {tag}
                </button>
            );
        })}
    </div>
);

const PlaylistNode = ({ node, level = 0, onSelect, onMenu }) => {
    const [isOpen, setIsOpen] = useState(false);
    // Backend returns 'Children' (uppercase)
    const children = node.Children || [];
    const hasChildren = children.length > 0;

    return (
        <div>
            <div
                onClick={() => (hasChildren ? setIsOpen(!isOpen) : onSelect(node))}
                onContextMenu={(e) =>
                    onMenu?.(
                        e,
                        node,
                        hasChildren && { open: isOpen, toggle: () => setIsOpen(!isOpen) }
                    )
                }
                className="flex items-center gap-2 py-2 pr-2 cursor-pointer hover:bg-white/5 text-ink-secondary hover:text-white select-none transition-colors rounded-r-xl mr-2"
                style={{ paddingLeft: `${level * 16 + 12}px` }}
            >
                {hasChildren ? (
                    isOpen ? (
                        <ChevronDown size={14} />
                    ) : (
                        <ChevronRight size={14} />
                    )
                ) : (
                    <span className="w-3.5"></span>
                )}
                {node.Type === '0' ? (
                    <Folder size={16} className="text-amber-500 shrink-0" />
                ) : (
                    <ListMusic size={16} className="text-amber2 shrink-0" />
                )}
                <span className="truncate text-sm">{node.Name}</span>
            </div>
            {isOpen && hasChildren && (
                <div className="border-l border-white/5 ml-4">
                    {children.map((c) => (
                        <PlaylistNode
                            key={c.ID}
                            node={c}
                            level={level}
                            onSelect={onSelect}
                            onMenu={onMenu}
                        />
                    ))}
                </div>
            )}
        </div>
    );
};

const COLORS = [
    { id: 0, hex: 'transparent', name: 'None' },
    { id: 1, hex: '#db2777', name: 'Pink' },
    { id: 2, hex: '#dc2626', name: 'Red' },
    { id: 3, hex: '#ea580c', name: 'Orange' },
    { id: 4, hex: '#ca8a04', name: 'Yellow' },
    { id: 5, hex: '#16a34a', name: 'Green' },
    { id: 6, hex: '#06b6d4', name: 'Aqua' },
    { id: 7, hex: '#2563eb', name: 'Blue' },
    { id: 8, hex: '#7c3aed', name: 'Purple' },
];

const SERVICE_MARK_COLOR = COLORS.find((c) => c.id === SERVICE_MARK.ColorID).name.toLowerCase();
const SERVICE_MARK_TITLE = `Sets ${SERVICE_MARK.Rating} stars and the color ${SERVICE_MARK_COLOR}, replacing the current rating and color`;

// One toast slot for save results, so retries replace the message instead of stacking.
const SAVE_TOAST = { id: 'ranking-save' };
const SAVE_WARNING_TOAST = { ...SAVE_TOAST, icon: '⚠️', duration: 6000 };

const askDiscard = () =>
    confirmModal({
        title: 'Discard changes?',
        message: 'Your changes to this track are not saved.',
        confirmLabel: 'Discard',
        cancelLabel: 'Keep editing',
        danger: true,
    });

const RankingView = ({ libraryStatus, appMode, active = true }) => {
    const [tree, setTree] = useState([]);
    const [selectedPlaylist, setSelectedPlaylist] = useState(null);
    const [queue, setQueueState] = useState([]);
    // The rows as they are now, for a save that ends after a batch changed them.
    const queueRef = React.useRef(queue);
    const setQueue = (rows) => {
        queueRef.current = rows;
        setQueueState(rows);
    };
    const [currentIndex, setCurrentIndex] = useState(0);
    const [currentTrack, setCurrentTrack] = useState(null);
    const [sourceState, setSourceState] = useState('loading'); // 'loading' | 'ready' | 'failed'
    const [emptyText, setEmptyText] = useState('');
    const [isSaving, setIsSaving] = useState(false);
    const [saveError, setSaveError] = useState(null);
    // Counts source changes and exits: an answer from an earlier run changes nothing.
    const runRef = React.useRef(0);
    const [saveGate] = useState(createSaveGate);
    const [leaveGuard] = useState(() => createLeaveGuard(askDiscard));
    const shownTrackRef = React.useRef(null);
    // Track ID -> fields sent in a save that failed; Skip and Previous keep them.
    const unsureFieldsRef = React.useRef(new Map());
    const [genres, setGenres] = useState([]);
    const [isPlaying, setIsPlaying] = useShownPlayback(active); // Auto-play default
    const isMountedRef = React.useRef(true);
    const wavesurferRef = React.useRef(null);
    const menu = useContextMenu();

    useEffect(() => {
        isMountedRef.current = true;
        // Ensure any other global audio is paused?
        // For now, we assume WaveformEditor stops itself or we need a global context.
        // Let's just create a DOM event to pause others?
        const audioElements = document.querySelectorAll('audio');
        audioElements.forEach((a) => a.pause());
        // No explicit stop on unmount: WaveformEditor's own unmount stops + destroys its WaveSurfer.
        // Leaving the tab keeps the view mounted: useShownPlayback pauses it.
        return () => {
            isMountedRef.current = false;
        };
    }, []);

    // Track State
    const [rating, setRating] = useState(0);
    const [colorId, setColorId] = useState(0);
    const [comment, setComment] = useState('');
    const [genre, setGenre] = useState('');
    // MyTag (live mode only — falls silently to no-op in xml mode)
    const [allMyTags, setAllMyTags] = useState([]); // [{id, name, group}]
    // null until the track's tags were read: unread tags are never written back.
    const [trackMyTagIds, setTrackMyTagIds] = useState(null);
    const [storedMyTagIds, setStoredMyTagIds] = useState(null);
    const [newMyTagName, setNewMyTagName] = useState('');
    const myTagSupported = appMode === 'live' || libraryStatus?.mode === 'live';
    const [volume, setVolumeState] = useState(() => {
        const saved = localStorage.getItem('rb_volume');
        return saved !== null ? parseFloat(saved) : 1;
    });
    const setVolume = (v) => {
        setVolumeState(v);
        localStorage.setItem('rb_volume', String(v));
    };

    useHotkeys(
        'space',
        (e) => {
            // In the "Discard changes?" dialog space belongs to its buttons.
            if (leaveGuard.asking()) return;
            const action = spaceAction({ active, hasTrack: !!currentTrack, repeat: e.repeat });
            if (action === 'ignore') return;
            e.preventDefault();
            if (action === 'save') saveAndNext();
        },
        // The view stays mounted while another tab is open; space is not ours then.
        { enabled: active },
        [active, currentTrack, rating, colorId, comment, genre, trackMyTagIds, currentIndex, queue]
    );

    // The Track-Editor started: one sound at a time.
    useEffect(() => onOtherSoundStart('ranking', () => setIsPlaying(false)), [setIsPlaying]);

    useEffect(() => {
        if (!libraryStatus?.loaded) return undefined;
        let cancelled = false;
        loadListWithRetry((config) => api.get('/api/genres', config), {
            isCurrent: () => !cancelled,
        })
            .then((rows) => {
                if (rows !== null) setGenres(rows);
            })
            .catch((err) => console.error('[RankingView] Failed to load genres:', err));
        return () => {
            cancelled = true;
        };
    }, [libraryStatus?.loaded]);

    // Source State
    const [sourceMode, setSourceMode] = useState('playlist'); // 'playlist', 'artist', 'label', 'album'
    const [sourceItems, setSourceItems] = useState([]);
    // Playlist tree or source items: 'idle' (no library yet) | 'loading' | 'ready' | 'failed'
    const [listState, setListState] = useState('idle');
    const [listTry, setListTry] = useState(0);
    const [searchTerm, setSearchTerm] = useState('');
    // Typing re-filters a list of thousands of cards — let the input stay responsive.
    const deferredSearchTerm = useDeferredValue(searchTerm);

    // One load per (source tab, library load, "Try again") — the tree is not fetched again on
    // mount.
    useEffect(() => {
        if (!libraryStatus?.loaded) return;
        setSearchTerm('');
        let cancelled = false;
        const endpoint = SOURCE_ENDPOINTS[sourceMode];
        const show = sourceMode === 'playlist' ? setTree : setSourceItems;
        if (sourceMode !== 'playlist') setSourceItems([]);
        setListState('loading');
        loadListWithRetry((config) => api.get(endpoint, config), { isCurrent: () => !cancelled })
            .then((rows) => {
                if (rows === null) return;
                show(rows);
                setListState('ready');
                log.debug(`[RankingView] Loaded ${endpoint}:`, rows);
            })
            .catch((err) => {
                console.error(`[RankingView] Failed to load ${endpoint}:`, err);
                setListState('failed');
            });
        return () => {
            cancelled = true;
        };
    }, [sourceMode, libraryStatus?.loaded, listTry]);

    const filteredItems = useMemo(() => {
        if (sourceMode === 'playlist') return [];
        const term = deferredSearchTerm.trim().toLowerCase();
        if (!term) return sourceItems;
        return sourceItems.filter((i) => (i.name || '').toLowerCase().includes(term));
    }, [sourceItems, deferredSearchTerm, sourceMode]);

    const loadTrack = (track) => {
        if (!track) return;
        shownTrackRef.current = track;
        setSaveError(null);
        setCurrentTrack(track);
        const form = formOf(track);
        setRating(form.Rating);
        setColorId(form.ColorID);
        setComment(form.Comment);
        setGenre(form.Genre);
        setIsPlaying(true);
        setTrackMyTagIds(null);
        setStoredMyTagIds(null);
        // Load this track's MyTag assignments (live mode only).
        if (myTagSupported && track.ID) {
            api.get(`/api/track/${encodeURIComponent(track.ID)}/mytags`)
                .then((res) => {
                    if (!isSameSelection(shownTrackRef.current, track)) return;
                    const ids = (res.data || []).map((t) => String(t.id));
                    setTrackMyTagIds(ids);
                    setStoredMyTagIds(ids);
                })
                .catch((err) => console.error('[RankingView] Failed to load MyTags:', err));
        }
    };

    // Smart Rename / Batch Comment: the queue is read once per source, so its rows would keep
    // the old path (no audio) and the old comment, which the next save would write back.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => {
                setQueue(refreshTracks(queueRef.current, changes));
                const before = shownTrackRef.current;
                const after = refreshTrack(before, changes);
                if (after === before) return;
                shownTrackRef.current = after;
                setCurrentTrack(after);
                setRating((value) => followRow('Rating', value, before, after));
                setColorId((value) => followRow('ColorID', value, before, after));
                setComment((value) => followRow('Comment', value, before, after));
                setGenre((value) => followRow('Genre', value, before, after));
            }),
        []
    );

    // Pull the global MyTag list once when entering live mode.
    useEffect(() => {
        if (!myTagSupported) {
            setAllMyTags([]);
            return;
        }
        api.get('/api/mytags')
            .then((res) => setAllMyTags(Array.isArray(res.data) ? res.data : []))
            .catch(() => setAllMyTags([]));
    }, [myTagSupported]);

    const toggleTag = (tag) => setComment((prev) => toggleCommentTag(prev, tag));

    const toggleMyTag = (tagId) => {
        const id = String(tagId);
        setTrackMyTagIds(
            (prev) => prev && (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])
        );
    };

    const createMyTag = async () => {
        const name = newMyTagName.trim();
        if (!name) return;
        try {
            const res = await api.post('/api/mytags', { name });
            const newTag = { id: String(res.data.id), name: res.data.name };
            setAllMyTags((prev) => [...prev, newTag]);
            setTrackMyTagIds((prev) => prev && [...prev, newTag.id]);
            setNewMyTagName('');
            toast.success(`MyTag "${name}" created`);
        } catch (e) {
            toast.error(e.response?.data?.detail || 'Could not create MyTag');
        }
    };

    const handleServiceMark = () => {
        setRating(SERVICE_MARK.Rating);
        setColorId(SERVICE_MARK.ColorID);
    };

    const showTrack = (tracks, index) => {
        setCurrentIndex(index);
        if (index < tracks.length) {
            loadTrack(tracks[index]);
        } else {
            shownTrackRef.current = null;
            setCurrentTrack(null);
        }
    };

    // Also ends a run: answers still on their way belong to the old one. A running save
    // keeps the gate closed until it settles.
    const startRun = () => {
        runRef.current += 1;
        shownTrackRef.current = null;
        unsureFieldsRef.current.clear();
        setIsSaving(false);
        setSaveError(null);
        setIsPlaying(false);
        setCurrentTrack(null);
        setCurrentIndex(0);
        setQueue([]);
        return runRef.current;
    };

    const editedFields = { Rating: rating, ColorID: colorId, Comment: comment, Genre: genre };
    const isUnsaved = () =>
        hasUnsavedEdits(currentTrack, editedFields, storedMyTagIds, trackMyTagIds);

    const previousTrack = () => {
        if (currentIndex === 0) return;
        // Read at the end: a batch can change the rows while the question is open.
        leaveGuard.leave(isUnsaved(), () => showTrack(queueRef.current, currentIndex - 1));
    };

    const exitRanking = () => {
        // A running save already has the edits and goes on after the exit.
        leaveGuard.leave(!saveGate.busy() && isUnsaved(), () => {
            startRun();
            setSelectedPlaylist(null);
        });
    };

    const saveAndNext = async () => {
        if (!currentTrack || saveGate.busy() || leaveGuard.asking()) return;
        setIsSaving(true);
        setSaveError(null);
        const run = runRef.current;
        const fields = changedFields(
            currentTrack,
            editedFields,
            unsureFieldsRef.current.get(currentTrack.ID)
        );
        const myTagIds = myTagSupported ? changedMyTags(storedMyTagIds, trackMyTagIds) : null;
        const result = await saveGate.run(() =>
            saveRankedTrack(api.post, { track: currentTrack, fields, myTagIds })
        );

        if (result.error) {
            console.error('[RankingView] Save failed:', result.error);
            toast.error(`"${currentTrack.Title}": ${result.error}`, SAVE_TOAST);
        } else if (result.warning) {
            console.warn('[RankingView] Save incomplete:', result.warning);
            toast(result.warning, SAVE_WARNING_TOAST);
        } else if (myTagIds || Object.keys(fields).length > 0) {
            toast.success('Saved', SAVE_TOAST);
        } else {
            toast('No changes to save', SAVE_TOAST);
        }
        if (run !== runRef.current) return;
        setIsSaving(false);
        if (!result.advance) {
            unsureFieldsRef.current.set(currentTrack.ID, Object.keys(fields));
            setSaveError(result.error);
            return;
        }
        unsureFieldsRef.current.delete(currentTrack.ID);
        // Going back, or meeting the track twice in the list, must show what was saved.
        const saved = queueRef.current.map((t) =>
            t.ID === currentTrack.ID ? { ...t, ...fields } : t
        );
        setQueue(saved);
        showTrack(saved, currentIndex + 1);
    };

    const skipTrack = () => {
        if (!saveGate.busy() && !leaveGuard.asking()) showTrack(queue, currentIndex + 1);
    };

    const handleSelectSource = async (item) => {
        const run = startRun();
        setSelectedPlaylist(item);
        setSourceState('loading');
        // A queue read before a running save lands would show, and write back, old values.
        await saveGate.idle();
        if (!isMountedRef.current || run !== runRef.current) return;

        let endpoint = '';
        if (sourceMode === 'playlist') endpoint = `/api/playlist/${item.ID}/tracks`;
        else if (sourceMode === 'artist') endpoint = `/api/artist/${item.id}/tracks`;
        else if (sourceMode === 'label') endpoint = `/api/label/${item.id}/tracks`;
        else if (sourceMode === 'album') endpoint = `/api/album/${item.id}/tracks`;

        // Tracks + filter setting in parallel. Settings are NOT cached: this view stays mounted
        // (hidden) while the user edits ranking_filter_mode in Settings, and no settings-saved
        // event exists to invalidate a cache.
        Promise.all([
            api.get(endpoint),
            api.get('/api/settings').catch((err) => {
                console.warn('[RankingView] Settings unavailable, ranking all tracks:', err);
                return { data: {} };
            }),
        ])
            .then(([res, settingsRes]) => {
                if (!isMountedRef.current || run !== runRef.current) return;

                const filterMode = settingsRes.data?.ranking_filter_mode || 'all';
                const tracks = rankingQueue(res.data, filterMode);
                setQueue(tracks);
                setSourceState('ready');
                if (tracks.length > 0) showTrack(tracks, 0);
                else setEmptyText(emptyQueueText(res.data.length, filterMode));
            })
            .catch((err) => {
                console.error('[RankingView] Failed to load source tracks:', err);
                if (isMountedRef.current && run === runRef.current) setSourceState('failed');
            });
    };

    // `folder`: { open, toggle } for a playlist folder — it expands instead of ranking.
    const openSourceMenu = (e, item, name, folder) =>
        menu.open(
            e,
            rankingSourceMenuItems(
                { name, folder: !!folder, open: folder?.open },
                {
                    start: () => handleSelectSource(item),
                    toggle: folder?.toggle,
                    copy: MENU_ACTIONS.copy,
                }
            ),
            name
        );

    if (!selectedPlaylist) {
        // Nothing to show yet: say why instead of "No playlists found".
        const listMissing = (sourceMode === 'playlist' ? tree : sourceItems).length === 0;
        const SOURCE_TABS = [
            { id: 'playlist', label: 'Playlists', Icon: ListMusic },
            { id: 'artist', label: 'Artists', Icon: User },
            { id: 'label', label: 'Labels', Icon: Tag },
            { id: 'album', label: 'Albums', Icon: Disc },
        ];
        return (
            <div className="h-full flex flex-col">
                {menu.node}
                {/* Source tabs — identical flat strip to the Library workspace nav */}
                <div className="flex items-stretch h-9 bg-mx-shell/40 border-b border-line-subtle shrink-0 px-2 gap-1 select-none">
                    {SOURCE_TABS.map(({ id, label, Icon }) => {
                        const active = sourceMode === id;
                        return (
                            <button
                                key={id}
                                onClick={() => setSourceMode(id)}
                                className={`flex items-center gap-1.5 px-3 my-1 rounded-sm text-[11px] whitespace-nowrap transition-colors ${active ? 'bg-mx-selected text-ink-primary font-medium' : 'text-ink-secondary hover:text-ink-primary hover:bg-mx-hover'}`}
                            >
                                <Icon size={13} className={active ? 'text-amber2' : 'opacity-70'} />
                                {label}
                            </button>
                        );
                    })}
                    {sourceMode !== 'playlist' && (
                        <div className="flex-1 flex items-center justify-end">
                            <div className="relative w-56 my-1">
                                <Search
                                    size={13}
                                    className="absolute left-2.5 top-1/2 -translate-y-1/2 text-ink-muted"
                                />
                                <input
                                    className="input-glass w-full pl-8 py-1 text-[11px] rounded-full bg-black/20"
                                    placeholder={`Search ${sourceMode}s...`}
                                    value={searchTerm}
                                    onChange={(e) => setSearchTerm(e.target.value)}
                                />
                            </div>
                        </div>
                    )}
                </div>

                {/* Content — full width. Click an item to start power ranking. */}
                <div className="flex-1 overflow-y-auto">
                    {listMissing && listState === 'loading' ? (
                        <div className="text-center text-ink-muted text-sm py-16">Loading…</div>
                    ) : listMissing && listState === 'failed' ? (
                        <div className="text-center text-ink-muted text-sm py-16">
                            The list could not be loaded. The backend may still be busy.{' '}
                            <button
                                onClick={() => setListTry((n) => n + 1)}
                                className="text-amber2 hover:underline"
                            >
                                Try again
                            </button>
                        </div>
                    ) : sourceMode === 'playlist' ? (
                        <div className="py-2">
                            {tree.length === 0 ? (
                                <div className="text-center text-ink-muted text-sm py-16">
                                    No playlists found
                                </div>
                            ) : (
                                tree.map((n) => (
                                    <PlaylistNode
                                        key={n.ID}
                                        node={n}
                                        onSelect={handleSelectSource}
                                        onMenu={(e, node, folder) =>
                                            openSourceMenu(e, node, node.Name, folder)
                                        }
                                    />
                                ))
                            )}
                        </div>
                    ) : (
                        <div className="p-4 grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4">
                            {filteredItems.map((item) => (
                                <div
                                    key={item.id}
                                    onClick={() => handleSelectSource(item)}
                                    onContextMenu={(e) => openSourceMenu(e, item, item.name)}
                                    className="bg-mx-card/40 hover:bg-amber2/10 border border-white/5 hover:border-amber2/50 p-6 rounded-xl cursor-pointer transition-all group flex flex-col items-center justify-center text-center gap-2"
                                >
                                    <div className="w-16 h-16 rounded-full bg-mx-shell flex items-center justify-center mb-2 group-hover:scale-110 transition-transform border border-white/5 text-ink-muted group-hover:text-amber2">
                                        {sourceMode === 'artist' ? (
                                            <User size={32} />
                                        ) : sourceMode === 'label' ? (
                                            <Tag size={32} />
                                        ) : (
                                            <Disc size={32} />
                                        )}
                                    </div>
                                    <div className="font-bold text-ink-primary group-hover:text-white truncate w-full">
                                        {item.name}
                                    </div>
                                    <div className="text-xs text-ink-muted font-mono bg-black/20 px-2 py-1 rounded-full">
                                        {item.track_count} tracks
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            </div>
        );
    }

    const progress = queueProgress(currentIndex, queue.length);
    const screen = rankingScreen(sourceState, currentIndex, queue.length);

    return (
        <div className="h-full flex flex-col bg-transparent overflow-hidden relative">
            <div className="absolute top-0 w-full h-1 bg-mx-card">
                <div
                    className="h-full bg-amber2 transition-all duration-300 shadow-[0_0_10px_rgba(232,164,42,0.5)]"
                    style={{ width: `${progress.percent}%` }}
                ></div>
            </div>

            <div className="bg-mx-shell/80 p-4 border-b border-white/5 flex justify-between items-center shrink-0 z-10 backdrop-blur-md">
                <h2 className="text-xl font-bold flex items-center gap-2 text-white">
                    <Zap className="text-amber2" size={20} />{' '}
                    {selectedPlaylist.Name || selectedPlaylist.name}
                </h2>
                <div className="flex items-center gap-4">
                    {sourceState === 'ready' && (
                        <div className="text-ink-secondary text-sm font-mono bg-black/20 px-3 py-1 rounded-full border border-white/5">
                            {progress.label}
                        </div>
                    )}
                    <button
                        onClick={exitRanking}
                        className="text-xs text-amber2 hover:text-white uppercase font-bold tracking-widest hover:underline border border-amber2/30 px-3 py-1 rounded-full hover:bg-amber2/10 transition-colors"
                    >
                        Exit Full Screen
                    </button>
                </div>
            </div>

            {screen === 'track' && currentTrack ? (
                <div className="flex-1 overflow-y-auto p-4 flex flex-col items-center relative custom-scrollbar">
                    {/* Cleaned-up wrapper: no triple-stacked glass card. Content sits flat on
                        the shell, separated only by the existing background and a single
                        bottom hairline. */}
                    <div className="w-full max-w-[1400px] relative z-10 animate-slide-up px-2 md:px-6 py-6 mb-20">
                        {/* Header */}
                        <div className="flex justify-between items-start mb-6 pb-5 border-b border-line-subtle gap-8">
                            <div className="flex-1 min-w-0">
                                <h1
                                    className="text-4xl md:text-5xl font-bold text-ink-primary mb-2 leading-tight tracking-tight truncate"
                                    title={currentTrack.Title}
                                >
                                    {currentTrack.Title}
                                </h1>
                                <p
                                    className="text-2xl md:text-3xl text-amber2 font-light truncate"
                                    title={currentTrack.Artist}
                                >
                                    {currentTrack.Artist || 'Unknown Artist'}
                                </p>
                            </div>
                            <div className="text-right shrink-0">
                                <div className="text-6xl font-mono text-ink-muted font-bold tracking-tighter">
                                    {Math.round(currentTrack.BPM)}{' '}
                                    <span className="text-xl text-ink-placeholder">BPM</span>
                                </div>
                            </div>
                        </div>

                        {/* Waveform — own clean container, no overlapping controls */}
                        <div className="h-56 mb-3 rounded-mx-md overflow-hidden border border-line-subtle bg-mx-deepest/60 shrink-0">
                            <WaveformEditor
                                ref={wavesurferRef}
                                track={currentTrack}
                                simpleMode={true}
                                isPlayingExternal={isPlaying}
                                onPlayPause={setIsPlaying}
                                volume={volume}
                                active={active}
                            />
                        </div>

                        {/* Transport — separate row, flat against the shell */}
                        <div className="flex items-center justify-between gap-4 mb-10 px-1">
                            <div className="flex items-center gap-4">
                                <button
                                    onClick={previousTrack}
                                    disabled={isSaving}
                                    className="text-ink-muted hover:text-ink-primary p-2 transition-colors"
                                    title="Previous track"
                                >
                                    <SkipBack size={22} />
                                </button>

                                <button
                                    onClick={() => setIsPlaying(!isPlaying)}
                                    className="bg-amber2 text-mx-deepest rounded-full p-3.5 hover:bg-amber2-hover transition-colors"
                                    title={isPlaying ? 'Pause' : 'Play'}
                                >
                                    {isPlaying ? (
                                        <Pause size={22} fill="currentColor" />
                                    ) : (
                                        <Play size={22} fill="currentColor" className="ml-0.5" />
                                    )}
                                </button>

                                <button
                                    onClick={() => {
                                        if (wavesurferRef.current) {
                                            wavesurferRef.current.setTime(
                                                wavesurferRef.current.getCurrentTime() + 10
                                            );
                                        }
                                    }}
                                    className="text-ink-muted hover:text-ink-primary p-2 transition-colors"
                                    title="Skip forward 10s"
                                >
                                    <SkipForward size={22} />
                                </button>
                            </div>

                            <div className="flex items-center gap-2 group/vol">
                                <Volume2
                                    size={16}
                                    className="text-ink-muted group-hover/vol:text-ink-secondary transition-colors"
                                />
                                <input
                                    type="range"
                                    min="0"
                                    max="1"
                                    step="0.01"
                                    value={volume}
                                    onChange={(e) => setVolume(parseFloat(e.target.value))}
                                    className="w-32 h-1 bg-mx-input rounded-full appearance-none cursor-pointer accent-amber2 [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:w-3 [&::-webkit-slider-thumb]:h-3 [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:bg-amber2 transition-all"
                                />
                            </div>
                        </div>

                        {/* Locked while a save runs: what is typed then would be lost. */}
                        <fieldset disabled={isSaving} className="grid grid-cols-2 gap-10 min-w-0">
                            {/* Left Column: Rating & Color — flat, hairline-separated rows */}
                            <div className="space-y-6">
                                <div className="py-4 border-b border-line-subtle">
                                    <div className="flex justify-between items-center mb-4">
                                        <label className="mx-caption">Rate Track</label>
                                        <button
                                            onClick={handleServiceMark}
                                            title={SERVICE_MARK_TITLE}
                                            className="px-3 py-1 text-[10px] font-bold uppercase tracking-wider rounded-mx-sm bg-mx-input border border-line-subtle text-ink-secondary hover:text-amber2 hover:border-amber2/40 hover:bg-amber2/5 transition-colors"
                                        >
                                            Mark as Service
                                        </button>
                                    </div>
                                    <div className="flex gap-2 justify-between">
                                        {[1, 2, 3, 4, 5].map((star) => (
                                            <button
                                                key={star}
                                                onClick={() => setRating(star)}
                                                className="transition-transform hover:scale-110 focus:outline-none"
                                            >
                                                <Star
                                                    size={32}
                                                    className={`transition-colors duration-200 ${rating >= star ? 'text-amber2 fill-amber2' : 'text-ink-placeholder hover:text-ink-muted'}`}
                                                />
                                            </button>
                                        ))}
                                    </div>
                                </div>

                                <div className="py-4">
                                    <label className="mx-caption mb-4 block">Color Code</label>
                                    <div className="flex gap-3 flex-wrap items-center">
                                        {COLORS.slice(1).map((c) => (
                                            <button
                                                key={c.id}
                                                onClick={() => setColorId(c.id)}
                                                className={`w-7 h-7 rounded-full border-2 transition-all hover:scale-110 ${colorId === c.id ? 'border-ink-primary scale-110 ring-1 ring-amber2/40' : 'border-transparent opacity-75 hover:opacity-100'}`}
                                                style={{ backgroundColor: c.hex }}
                                                title={c.name}
                                            />
                                        ))}
                                        <button
                                            onClick={() => setColorId(0)}
                                            className="text-[10px] text-ink-muted hover:text-ink-secondary self-center ml-2 uppercase tracking-widest"
                                        >
                                            Clear
                                        </button>
                                    </div>
                                </div>
                            </div>

                            {/* Right Column: Metadata */}
                            <div className="space-y-6">
                                <div>
                                    <label className="text-[10px] font-bold text-ink-muted uppercase mb-2 flex items-center gap-2 tracking-widest">
                                        <Disc size={12} /> Genre
                                    </label>
                                    <input
                                        list="genres"
                                        value={genre}
                                        onChange={(e) => setGenre(e.target.value)}
                                        placeholder="Select or type new..."
                                        className="input-glass w-full text-lg"
                                    />
                                    <datalist id="genres">
                                        {genres.map((g) => (
                                            <option key={g.id} value={g.name} />
                                        ))}
                                    </datalist>
                                    <GenreSuggestions
                                        trackId={currentTrack?.ID}
                                        currentGenre={genre}
                                        onPick={setGenre}
                                    />
                                </div>
                                <div>
                                    <div>
                                        <label className="text-[10px] font-bold text-ink-muted uppercase mb-2 flex items-center justify-between tracking-widest">
                                            <div className="flex items-center gap-2">
                                                <Tag size={12} /> Tags & Comments
                                            </div>
                                        </label>

                                        {/* Tag chips: genre tree, components, set-energy type (config/tagTaxonomy.js) */}
                                        <div className="space-y-4 mb-4 max-h-[400px] overflow-y-auto pr-2 custom-scrollbar">
                                            <TagSection title="Genre">
                                                <TagRow
                                                    tags={GENRES}
                                                    comment={comment}
                                                    onToggle={toggleTag}
                                                />
                                            </TagSection>
                                            <TagSection title="Subgenre">
                                                <div className="space-y-2">
                                                    {SUBGENRE_GROUPS.map(([genre, subs]) => (
                                                        <div
                                                            key={genre}
                                                            className="flex items-center gap-2"
                                                        >
                                                            <span
                                                                className={`w-24 shrink-0 text-[9px] uppercase tracking-widest truncate ${hasCommentTag(comment, genre) ? 'text-amber2/80' : 'text-ink-placeholder'}`}
                                                                title={genre}
                                                            >
                                                                {genre}
                                                            </span>
                                                            <TagRow
                                                                tags={subs}
                                                                comment={comment}
                                                                onToggle={toggleTag}
                                                            />
                                                        </div>
                                                    ))}
                                                </div>
                                            </TagSection>
                                            <TagSection title="Components">
                                                <TagRow
                                                    tags={COMPONENT_TAGS}
                                                    comment={comment}
                                                    onToggle={toggleTag}
                                                />
                                            </TagSection>
                                            <TagSection title="Type">
                                                <TagRow
                                                    tags={TYPE_TAGS}
                                                    comment={comment}
                                                    onToggle={toggleTag}
                                                />
                                            </TagSection>
                                        </div>

                                        <textarea
                                            value={comment}
                                            onChange={(e) => setComment(e.target.value)}
                                            placeholder="Add specific tags..."
                                            className="input-glass w-full h-24 resize-none text-sm"
                                        />
                                    </div>
                                </div>

                                {/* Pioneer "My Tag" — only available in Live (master.db) mode */}
                                {myTagSupported && (
                                    <div>
                                        <label className="text-[10px] font-bold text-ink-muted uppercase mb-2 flex items-center gap-2 tracking-widest">
                                            <Tag size={12} /> Pioneer My Tag
                                            <span className="ml-auto text-[9px] text-ink-placeholder normal-case tracking-normal">
                                                writes to master.db
                                            </span>
                                        </label>
                                        <div className="flex flex-wrap gap-1.5 mb-3 max-h-32 overflow-y-auto custom-scrollbar pr-1">
                                            {allMyTags.length === 0 && (
                                                <span className="text-[11px] text-ink-placeholder italic">
                                                    No My Tags defined yet — create one below.
                                                </span>
                                            )}
                                            {allMyTags.map((t) => {
                                                const active = !!trackMyTagIds?.includes(
                                                    String(t.id)
                                                );
                                                // Two groups can hold a tag of the same name.
                                                const sameName = allMyTags.some(
                                                    (o) => o.id !== t.id && o.name === t.name
                                                );
                                                return (
                                                    <button
                                                        key={t.id}
                                                        type="button"
                                                        onClick={() => toggleMyTag(t.id)}
                                                        disabled={!trackMyTagIds}
                                                        title={t.group || undefined}
                                                        className={`px-2.5 py-1 rounded-md text-[10px] font-bold border transition-all ${
                                                            active
                                                                ? 'bg-emerald-500/20 border-emerald-400 text-emerald-300'
                                                                : 'bg-black/20 border-white/5 text-ink-muted hover:border-white/20 hover:text-ink-primary'
                                                        }`}
                                                    >
                                                        {t.name}
                                                        {sameName && t.group && (
                                                            <span className="ml-1 font-normal opacity-70">
                                                                {t.group}
                                                            </span>
                                                        )}
                                                    </button>
                                                );
                                            })}
                                        </div>
                                        <div className="flex gap-2">
                                            <input
                                                type="text"
                                                value={newMyTagName}
                                                onChange={(e) => setNewMyTagName(e.target.value)}
                                                onKeyDown={(e) =>
                                                    e.key === 'Enter' && createMyTag()
                                                }
                                                placeholder="New My Tag name…"
                                                className="input-glass flex-1 text-xs"
                                            />
                                            <button
                                                type="button"
                                                onClick={createMyTag}
                                                disabled={!newMyTagName.trim()}
                                                className="px-3 py-1.5 rounded-md text-[10px] font-bold bg-emerald-500/20 border border-emerald-400/40 text-emerald-300 hover:bg-emerald-500/30 disabled:opacity-30"
                                            >
                                                + Add
                                            </button>
                                        </div>
                                    </div>
                                )}
                            </div>
                        </fieldset>

                        {/* Footer: Persistent Save & Next Actions */}
                        {saveError && (
                            <div
                                role="alert"
                                className="mt-8 mx-auto max-w-2xl px-4 py-3 rounded-mx-sm border border-bad/40 bg-bad/10 text-sm text-ink-primary"
                            >
                                <div className="font-semibold">{saveError}</div>
                                <div className="text-ink-secondary">
                                    Your entries are still here. Save again, or skip the track
                                    without saving.
                                </div>
                            </div>
                        )}
                        <div className="mt-8 flex flex-col justify-center items-center gap-5 pb-8">
                            <button
                                onClick={saveAndNext}
                                aria-disabled={isSaving}
                                className="group relative px-16 py-6 bg-amber2 hover:bg-amber2-hover rounded-2xl font-black text-2xl uppercase tracking-widest text-black shadow-[0_0_40px_rgba(232,164,42,0.4)] hover:shadow-[0_0_60px_rgba(232,164,42,0.6)] transform transition-all hover:-translate-y-1 hover:scale-105 active:scale-95 flex items-center gap-4"
                            >
                                <span className="relative z-10">
                                    {isSaving ? 'Saving...' : 'Save & Next'}
                                </span>
                                <ArrowRight
                                    size={32}
                                    className="relative z-10 group-hover:translate-x-2 transition-transform"
                                />
                                <div className="absolute inset-0 rounded-2xl bg-gradient-to-r from-transparent via-white/20 to-transparent translate-x-[-100%] group-hover:animate-shimmer" />
                            </button>
                            <button
                                onClick={skipTrack}
                                disabled={isSaving}
                                title="Go to the next track; changes to this one are discarded"
                                className="px-3 py-1 text-[10px] font-bold uppercase tracking-wider rounded-mx-sm bg-mx-input border border-line-subtle text-ink-secondary hover:text-amber2 hover:border-amber2/40 hover:bg-amber2/5 transition-colors disabled:opacity-50"
                            >
                                Skip without saving
                            </button>
                        </div>
                    </div>
                </div>
            ) : (
                <div className="flex-1 flex items-center justify-center text-white flex-col animate-fade-in">
                    {screen === 'loading' || screen === 'track' ? (
                        // Loading State
                        <div className="flex flex-col items-center">
                            <div className="w-16 h-16 border-4 border-amber2 border-t-transparent rounded-full animate-spin mb-6"></div>
                            <h2 className="text-2xl font-bold mb-2">Loading Track...</h2>
                        </div>
                    ) : screen === 'failed' ? (
                        <div className="flex flex-col items-center">
                            <h2 className="text-2xl font-bold mb-4">Source list failed to load</h2>
                            <button
                                onClick={() => handleSelectSource(selectedPlaylist)}
                                className="text-xs text-amber2 hover:text-white uppercase font-bold tracking-widest border border-amber2/30 px-3 py-1 rounded-full hover:bg-amber2/10 transition-colors"
                            >
                                Try again
                            </button>
                        </div>
                    ) : screen === 'empty' ? (
                        <div className="flex flex-col items-center">
                            <ListMusic size={48} className="text-ink-placeholder mb-6" />
                            <h2 className="text-2xl font-bold mb-2">Nothing to rank</h2>
                            <p className="text-ink-secondary">{emptyText}</p>
                        </div>
                    ) : (
                        // Actually Completed State
                        <div className="flex flex-col items-center">
                            <div className="w-24 h-24 bg-green-500/20 rounded-full flex items-center justify-center mb-6 shadow-[0_0_30px_rgba(34,197,94,0.2)]">
                                <Zap size={48} className="text-green-500" fill="currentColor" />
                            </div>
                            <h2 className="text-4xl font-bold mb-2">Queue Completed!</h2>
                            <p className="text-ink-secondary">All tracks have been processed.</p>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
};

export default RankingView;
