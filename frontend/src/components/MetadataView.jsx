import React, { useState, useEffect, useMemo, useDeferredValue } from 'react';
import { createPortal } from 'react-dom';
import { toast } from 'react-hot-toast';
import api from '../api/api';
import TrackTable from './TrackTable';
import PlaylistBrowser from './PlaylistBrowser';
import { promptModal } from './PromptModal';
import MergeDialog from './artistHub/MergeDialog';
import { Search, User, ArrowLeft, Tag, Disc, GitMerge, RotateCw } from 'lucide-react';
import { onLibraryTracksChanged } from '../utils/libraryEvents';
import { refreshTracks } from '../utils/trackRefresh';
import { useContextMenu } from './shared/ContextMenu';
import { MENU_ACTIONS } from './shared/menuActions';
import { catalogItemMenuItems, catalogViewMenuItems } from './shared/viewMenus';

/**
 * MetadataView — library browser. The active mode (playlists / artists /
 * labels / albums) is driven by the workspace nav in main.jsx via the
 * `mode` prop; this view no longer carries its own title + tab bar.
 */
const MetadataView = ({
    mode = 'playlists',
    onSelectTrack,
    onEditTrack,
    onPlayTrack,
    libraryStatus,
    navSlot = null,
}) => {
    const activeTab = mode; // controlled by the Library workspace nav
    const [items, setItems] = useState([]);
    const [selectedItem, setSelectedItem] = useState(null);
    const [tracks, setTracks] = useState([]);
    const [searchTerm, setSearchTerm] = useState('');
    const [trackFilter, setTrackFilter] = useState('');

    const [isLoading, setIsLoading] = useState(false);
    // Artist merges leave this view: they rewrite master.db rows, audio tags and the
    // USB layout, so they go through the Artist-Hub dialog (preview + journal +
    // revert). Labels and albums keep the alias-only mapping merge below.
    const [mergeArtist, setMergeArtist] = useState(null);
    const menu = useContextMenu();

    const loadItems = () => {
        if (!libraryStatus?.loaded) return;
        if (activeTab === 'playlists') return; // PlaylistBrowser handles its own loading

        setIsLoading(true);
        let endpoint = '';
        if (activeTab === 'artists') endpoint = '/api/artists';
        else if (activeTab === 'labels') endpoint = '/api/labels';
        else if (activeTab === 'albums') endpoint = '/api/albums';

        if (endpoint) {
            api.get(endpoint)
                .then((res) => {
                    setItems(res.data);
                })
                .catch((e) => {
                    console.error('Failed to load items', e);
                    toast.error(`Failed to load ${activeTab}`);
                })
                .finally(() => setIsLoading(false));
        } else {
            setIsLoading(false);
        }
    };

    useEffect(() => {
        setItems([]);
        loadItems();
        setSelectedItem(null);
        setSearchTerm('');
        setTrackFilter('');
    }, [activeTab, libraryStatus?.loaded]);

    // Smart Rename / Batch Comment change rows while a label or album list stays open here.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => setTracks((rows) => refreshTracks(rows, changes))),
        []
    );

    const handleSelect = (item) => {
        setSelectedItem(item);
        let type = activeTab.slice(0, -1); // artist, label, album
        api.get(`/api/${type}/${item.id}/tracks`).then((res) => setTracks(res.data));
    };

    // Keystroke render reuses the old result; the re-filter runs in the background.
    const deferredSearchTerm = useDeferredValue(searchTerm);
    const deferredTrackFilter = useDeferredValue(trackFilter);

    // Lower-cased once per loaded list, not per row per keystroke. '\n' joins the
    // fields so a query never matches across them (an input value has no '\n').
    const itemHays = useMemo(() => items.map((a) => String(a.name ?? '').toLowerCase()), [items]);
    const trackHays = useMemo(
        () =>
            tracks.map((t) =>
                `${t.Title || ''}\n${t.Artist || ''}\n${t.Album || ''}`.toLowerCase()
            ),
        [tracks]
    );

    const filteredItems = useMemo(() => {
        if (!deferredSearchTerm) return items;
        const q = deferredSearchTerm.toLowerCase();
        return items.filter((a, i) => itemHays[i].includes(q));
    }, [items, itemHays, deferredSearchTerm]);

    const filteredTracks = useMemo(() => {
        const q = (selectedItem ? deferredTrackFilter : deferredSearchTerm).toLowerCase();
        if (!q) return tracks;
        return tracks.filter((t, i) => trackHays[i].includes(q));
    }, [tracks, trackHays, deferredTrackFilter, deferredSearchTerm, selectedItem]);

    const handleMerge = async (sourceName) => {
        if (activeTab === 'artists') {
            setMergeArtist(sourceName);
            return;
        }

        const targetName = await promptModal({
            title: 'Merge variations',
            message: `Merge all variations of "${sourceName}" into which name?`,
            defaultValue: sourceName,
        });
        if (!targetName || targetName === sourceName) return;

        try {
            await api.post('/api/metadata/merge', {
                category: activeTab,
                source_name: sourceName,
                target_name: targetName,
            });
            loadItems();
        } catch (e) {
            toast.error('Merge failed');
        }
    };

    const controls = (
        <div className="flex items-center gap-1.5">
            {!selectedItem && (
                <button
                    onClick={loadItems}
                    disabled={isLoading}
                    className={`p-1 rounded-sm transition-colors text-ink-secondary hover:text-ink-primary hover:bg-mx-hover ${isLoading ? 'animate-spin opacity-50' : ''}`}
                    title="Refresh View"
                >
                    <RotateCw size={12} />
                </button>
            )}
            <div className="relative group w-56">
                <Search
                    size={12}
                    className="absolute left-2 top-1/2 -translate-y-1/2 text-ink-muted group-focus-within:text-amber2 transition-colors"
                />
                <input
                    className="w-full h-5 pl-6 pr-2 text-[11px] bg-mx-input border border-line-subtle rounded-sm text-ink-primary placeholder:text-ink-placeholder focus:outline-none focus:border-amber2"
                    placeholder={selectedItem ? 'Search tracks...' : `Search ${activeTab}...`}
                    value={selectedItem ? trackFilter : searchTerm}
                    onChange={(e) =>
                        selectedItem
                            ? setTrackFilter(e.target.value)
                            : setSearchTerm(e.target.value)
                    }
                />
            </div>
        </div>
    );

    // Playlists mode → PlaylistBrowser owns the whole area (its own search + tree).
    if (activeTab === 'playlists' && !selectedItem) {
        return (
            <div className="h-full">
                <PlaylistBrowser
                    onSelectTrack={onSelectTrack}
                    onEditTrack={onEditTrack}
                    onPlayTrack={onPlayTrack}
                    libraryStatus={libraryStatus}
                />
            </div>
        );
    }

    return (
        <div className="h-full flex flex-col px-4 pb-4 pt-2">
            {/* Header — back + item name when an item is open. Search + refresh live in the
                Library nav row (portal) when main.jsx provides the slot. */}
            {(selectedItem || !navSlot) && (
                <div className="flex justify-between items-center mb-3 gap-4">
                    {selectedItem ? (
                        <div className="flex items-center gap-4 min-w-0">
                            <button
                                onClick={() => setSelectedItem(null)}
                                className="p-2 hover:bg-white/10 rounded-full transition-colors text-ink-secondary hover:text-white shrink-0"
                            >
                                <ArrowLeft size={22} />
                            </button>
                            <div className="min-w-0">
                                <h1 className="text-2xl font-bold text-white flex items-center gap-2.5 truncate">
                                    {activeTab === 'artists' ? (
                                        <User size={26} className="text-amber2 shrink-0" />
                                    ) : activeTab === 'labels' ? (
                                        <Tag size={26} className="text-purple-400 shrink-0" />
                                    ) : (
                                        <Disc size={26} className="text-amber-400 shrink-0" />
                                    )}
                                    <span className="truncate">{selectedItem.name}</span>
                                </h1>
                                <p className="text-ink-secondary text-sm mt-0.5">
                                    {filteredTracks.length} /{' '}
                                    {selectedItem.track_count || tracks.length} Tracks
                                </p>
                            </div>
                        </div>
                    ) : (
                        <div />
                    )}

                    {!navSlot && controls}
                </div>
            )}
            {navSlot && createPortal(controls, navSlot)}

            {/* Content Area */}
            <div className="flex-1 overflow-hidden relative">
                {selectedItem ? (
                    <div className="absolute inset-0 overflow-y-auto pb-4 p-2">
                        <TrackTable
                            tracks={filteredTracks}
                            onSelectTrack={onSelectTrack}
                            onEditTrack={onEditTrack}
                            onPlay={onPlayTrack}
                            playlistId={`${activeTab.toUpperCase()}_${selectedItem.id}`}
                        />
                    </div>
                ) : (
                    <div
                        className="p-4 grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 gap-4 overflow-y-auto h-full pb-20"
                        onContextMenu={(e) =>
                            menu.open(
                                e,
                                catalogViewMenuItems({ loading: isLoading }, { refresh: loadItems })
                            )
                        }
                    >
                        {filteredItems.map((a) => (
                            <div
                                key={a.id}
                                onClick={() => handleSelect(a)}
                                onContextMenu={(e) =>
                                    menu.open(
                                        e,
                                        catalogItemMenuItems(a, {
                                            ...MENU_ACTIONS,
                                            open: handleSelect,
                                            merge: handleMerge,
                                        }),
                                        a.name
                                    )
                                }
                                className="bg-mx-card/40 hover:bg-amber2/10 border border-white/5 hover:border-amber2/50 p-6 rounded-xl cursor-pointer transition-all group flex flex-col items-center justify-center text-center gap-2 relative"
                            >
                                <button
                                    onClick={(e) => {
                                        e.stopPropagation();
                                        handleMerge(a.name);
                                    }}
                                    className="absolute top-2 right-2 p-2 rounded-lg bg-black/40 text-ink-muted hover:text-amber2 opacity-0 group-hover:opacity-100 transition-all border border-white/5"
                                    title="Merge/Rename"
                                >
                                    <GitMerge size={14} />
                                </button>

                                <div className="w-16 h-16 rounded-full bg-mx-shell flex items-center justify-center mb-2 group-hover:scale-110 transition-transform shadow-lg overflow-hidden relative border border-white/5">
                                    {a.Artwork ? (
                                        <img
                                            src={`${api.defaults.baseURL || ''}/api/artwork?path=${encodeURIComponent(a.Artwork)}`}
                                            alt={a.name}
                                            className="w-full h-full object-cover"
                                            loading="lazy"
                                            onError={(e) => (e.target.style.display = 'none')}
                                        />
                                    ) : activeTab === 'artists' ? (
                                        <User size={32} className="text-ink-muted" />
                                    ) : activeTab === 'labels' ? (
                                        <Tag size={32} className="text-ink-muted" />
                                    ) : (
                                        <Disc size={32} className="text-ink-muted" />
                                    )}
                                </div>
                                <div className="font-bold text-ink-primary group-hover:text-white truncate w-full">
                                    {a.name}
                                </div>
                                <div className="text-xs text-ink-muted font-mono bg-black/20 px-2 py-1 rounded-full">
                                    {a.track_count} Tracks
                                </div>
                            </div>
                        ))}
                    </div>
                )}
            </div>

            {menu.node}
            {mergeArtist !== null && (
                <MergeDialog
                    seedName={mergeArtist}
                    onClose={() => setMergeArtist(null)}
                    onApplied={loadItems}
                />
            )}
        </div>
    );
};

export default MetadataView;
