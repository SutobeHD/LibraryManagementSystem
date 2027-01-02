import {
    useState,
    useEffect,
    useLayoutEffect,
    useRef,
    useCallback,
    useMemo,
    useDeferredValue,
    useSyncExternalStore,
} from 'react';
import api, {
    getScAuthMode,
    fetchLibraryTracks,
    exportRekordboxXml,
    rekordboxXmlExportSummary,
} from '../api/api';
import { loadListWithRetry } from '../utils/loadRetry';
import { log } from '../utils/log';
import { SEARCH_SYNTAX_HINT, filterTracks } from '../utils/trackSearch';
import { rememberPlaylist } from '../utils/lastPlaylist';
import { labelPlaylistsSummary } from '../utils/labelPlaylists';
import { onLibraryTracksChanged, onPlaylistsChanged } from '../utils/libraryEvents';
import { playlistAnalysis } from '../utils/playlistAnalysis';
import { duplicatePlaylist } from '../utils/playlistCopy';
import { folderHold, isTrackDrag, trackDroppedOn, trackOverNode } from '../utils/trackDrag';
import { refreshTracks } from '../utils/trackRefresh';
import { libraryErrorText } from '../utils/xmlLibrary';
import {
    ORDER_LOCKED_HINT,
    planMove,
    positionAfterRemovals,
    storedPosition,
} from '../utils/playlistEntries';
import { useToast } from './ToastContext';
import {
    Folder,
    ListMusic,
    ChevronRight,
    ChevronDown,
    Music,
    Database,
    Settings,
    Plus,
    Sparkles,
    RotateCw,
    MoreVertical,
    Edit2,
    FolderPlus,
    ArrowRightLeft,
    X,
    Upload,
    Star,
    Tag,
    GripVertical,
    Library,
    Disc,
} from 'lucide-react';
import TrackTable from './TrackTable';
import { askAnalysisDepth } from './analysisDepth';
import { useContextMenu } from './shared/ContextMenu';
import { playlistMenuItems, isRootNode } from './shared/viewMenus';
import SoundCloudProgressModal from './SoundCloudProgressModal';
import RenameModal from './RenameModal';
import SmartPlaylistEditor from './SmartPlaylistEditor';
import { confirmModal } from './ConfirmModal';
import { promptModal } from './PromptModal';
import {
    CLEAN_TITLES_PREVIEW_ROWS,
    LABEL_PLAYLISTS_TIMEOUT_MS,
    LABEL_PLAYLISTS_TOAST_MS,
    SMART_PLAYLIST_LABEL_THRESHOLD,
} from '../config/constants';

const PlaylistNode = ({
    node,
    level = 0,
    onSelect,
    onContextMenu,
    onMoveNode,
    onDropTrack,
    onRename,
    selectedId,
}) => {
    const [open, setOpen] = useState(level < 1);
    const [dragOver, setDragOver] = useState(null); // "top", "center", "bottom"
    const [hold] = useState(() => folderHold(() => setOpen(true)));
    useEffect(() => hold.stop, [hold]);
    const isFolder = node.Type === '0';
    const isIntelligent = node.Type === '4';
    const isRegularPlaylist = node.Type === '1';

    const handleContextMenu = (e) => {
        e.preventDefault();
        e.stopPropagation();
        onContextMenu(e, node);
    };

    const handleDragStart = (e) => {
        if (isIntelligent) {
            e.preventDefault();
            return;
        }
        e.stopPropagation();
        const payload = { id: node.ID, type: node.Type, name: node.Name };
        try {
            e.dataTransfer.setData('application/json', JSON.stringify(payload));
            e.dataTransfer.setData('text/plain', node.ID); // fallback for some WebView2 quirks
        } catch (err) {
            // WebView2 occasionally rejects dataTransfer.setData mid-drag —
            // ignore but trace so we notice if it becomes systematic.
            log.debug('PlaylistBrowser drag setData failed', err);
        }
        e.dataTransfer.effectAllowed = 'move';
    };

    const handleDragOver = (e) => {
        if (isTrackDrag(e.dataTransfer)) {
            setDragOver(trackOverNode(e, node));
            if (isFolder && !open) hold.start();
            return;
        }
        if (isIntelligent) return;
        e.preventDefault();
        e.stopPropagation();
        const rect = e.currentTarget.getBoundingClientRect();
        const y = e.clientY - rect.top;
        const h = rect.height;
        if (y < h * 0.25) setDragOver('top');
        else if (y > h * 0.75) setDragOver('bottom');
        else setDragOver('center');
        e.dataTransfer.dropEffect = 'move';
    };

    const handleDragLeave = (e) => {
        setDragOver(null);
        // Also fired between the icon and the name: that is not leaving the row.
        if (!e.currentTarget.contains(e.relatedTarget)) hold.stop();
    };

    const handleDrop = (e) => {
        e.preventDefault();
        e.stopPropagation();
        setDragOver(null);
        hold.stop();
        if (isTrackDrag(e.dataTransfer)) {
            const trackId = trackDroppedOn(e.dataTransfer, node);
            if (trackId) onDropTrack(node.ID, trackId);
            return;
        }
        try {
            const data = JSON.parse(e.dataTransfer.getData('application/json'));
            if (!data.id || data.id === node.ID) return;
            const position =
                dragOver === 'top' ? 'before' : dragOver === 'bottom' ? 'after' : 'inside';
            if (onMoveNode) onMoveNode(data.id, node.ID, position);
        } catch (err) {
            console.error('Drop failed', err);
        }
    };

    const isSelected = selectedId === node.ID;

    return (
        <div data-pl-row={node.ID}>
            <div
                data-pl-id={node.ID}
                className={`flex items-center gap-2 px-3 py-1.5 transition-all duration-150 group relative
                    ${isSelected ? 'bg-amber2/15 text-white' : 'text-ink-secondary hover:text-ink-primary hover:bg-white/5'}
                    ${dragOver === 'top' ? 'border-t-2 border-amber2' : ''}
                    ${dragOver === 'bottom' ? 'border-b-2 border-amber2' : ''}
                    ${dragOver === 'center' ? 'ring-1 ring-amber2 bg-amber2/10' : ''}
                `}
                style={{
                    paddingLeft: `${12 + level * 16}px`,
                    cursor: isIntelligent ? 'pointer' : 'grab',
                    userSelect: 'none',
                }}
                onClick={() => {
                    if (isFolder) setOpen(!open);
                    else onSelect(node);
                }}
                onContextMenu={handleContextMenu}
                onAuxClick={(e) => {
                    if (e.button === 2) handleContextMenu(e);
                }}
                draggable={!isIntelligent}
                onDragStart={handleDragStart}
                onDragOver={handleDragOver}
                onDragLeave={handleDragLeave}
                onDrop={handleDrop}
            >
                {dragOver === 'top' && (
                    <div className="absolute top-0 left-0 right-0 h-0.5 bg-amber2 z-10" />
                )}
                {dragOver === 'bottom' && (
                    <div className="absolute bottom-0 left-0 right-0 h-0.5 bg-amber2 z-10" />
                )}

                {isFolder ? (
                    <>
                        {open ? (
                            <ChevronDown size={14} className="text-amber-500 shrink-0" />
                        ) : (
                            <ChevronRight size={14} className="text-amber-500/60 shrink-0" />
                        )}
                        <Folder size={14} className="text-amber-500 shrink-0" />
                    </>
                ) : isIntelligent ? (
                    <>
                        <Sparkles size={14} className="text-purple-400 shrink-0" />
                    </>
                ) : (
                    <>
                        <ListMusic size={14} className="text-amber2/60 shrink-0" />
                    </>
                )}

                <span
                    className={`text-[13px] truncate flex-1 ${isIntelligent ? 'text-purple-300' : ''} ${isSelected ? 'font-semibold' : ''}`}
                >
                    {node.Name}
                </span>

                {isIntelligent && (
                    <span className="text-[9px] text-purple-500/60 font-bold uppercase tracking-wider shrink-0">
                        Smart
                    </span>
                )}

                {!isIntelligent && (
                    <button
                        onClick={(e) => {
                            e.stopPropagation();
                            onRename(node);
                        }}
                        className="opacity-0 group-hover:opacity-100 p-1 hover:bg-white/10 rounded transition-all shrink-0"
                    >
                        <Edit2 size={11} className="text-ink-muted" />
                    </button>
                )}
            </div>
            {isFolder &&
                open &&
                node.Children &&
                node.Children.map((child) => (
                    <PlaylistNode
                        key={child.ID}
                        node={child}
                        level={level + 1}
                        onSelect={onSelect}
                        onContextMenu={onContextMenu}
                        onMoveNode={onMoveNode}
                        onDropTrack={onDropTrack}
                        onRename={onRename}
                        selectedId={selectedId}
                    />
                ))}
        </div>
    );
};

// Its own component: a counted track must not render the tree and the table again.
const PlaylistAnalysisBar = () => {
    const run = useSyncExternalStore(playlistAnalysis.subscribe, playlistAnalysis.current);
    if (!run) return null;
    return (
        <div data-playlist-analysis className="px-3 py-2 border-t border-white/5">
            <div className="flex items-center gap-2 text-[11px] text-ink-secondary">
                <span className="flex flex-1 min-w-0" role="status">
                    <span className="truncate" title={run.name}>
                        Analysing {run.name}
                    </span>
                    <span className="shrink-0 font-mono">
                        : {run.done} of {run.total}
                    </span>
                </span>
                <button
                    onClick={playlistAnalysis.stop}
                    className="shrink-0 text-amber2 hover:underline"
                    title="Stop after the current track"
                >
                    Stop
                </button>
            </div>
            <div className="mt-1.5 h-0.5 rounded bg-white/10 overflow-hidden">
                <div
                    className="h-full bg-amber2"
                    style={{ width: `${(100 * run.done) / run.total}%` }}
                />
            </div>
        </div>
    );
};

// Virtual root rows: the Collection entry and the empty tree area.
const COLLECTION_ROOT = { ID: 'ROOT', Name: 'Collection', Type: '0', ParentID: null };
const LIBRARY_ROOT = { ID: 'ROOT', Name: 'Library', Type: '0', ParentID: null };

// Non-folder, non-intelligent playlists for the "Add to Playlist" submenu.
const flattenPlaylists = (nodes) => {
    let result = [];
    for (const n of nodes) {
        if (n.Type === '1') result.push(n);
        if (n.Children) result = result.concat(flattenPlaylists(n.Children));
    }
    return result;
};

const PlaylistBrowser = ({ onSelectTrack, onEditTrack, onPlayTrack, libraryStatus }) => {
    const toast = useToast();
    const [tree, setTree] = useState([]);
    const [selectedPlaylist, setSelectedPlaylist] = useState(null);
    // Default to the Collection (whole library) so the view shows tracks on
    // first open instead of an empty "select a playlist" placeholder.
    const [showCollection, setShowCollection] = useState(true);
    const [tracks, setTracks] = useState([]);
    const [allTracks, setAllTracks] = useState([]);
    const [loading, setLoading] = useState(false);
    const [playlistFailed, setPlaylistFailed] = useState(false);
    // 'idle' (no library yet) | 'loading' | 'ready' | 'failed'
    const [treeState, setTreeState] = useState('idle');
    const [collectionState, setCollectionState] = useState('idle');
    const [isProcessing, setIsProcessing] = useState(false);
    const playlistMenu = useContextMenu();
    const openPlaylistMenu = playlistMenu.open;
    const [showSmartEditor, setShowSmartEditor] = useState(false);
    const [smartEditorParent, setSmartEditorParent] = useState('ROOT');
    const [smartEditorEditing, setSmartEditorEditing] = useState(null);
    const [scExporting, setScExporting] = useState(false);
    const [showScProgress, setShowScProgress] = useState(false);
    const [renameNode, setRenameNode] = useState(null);
    const [collectionSearch, setCollectionSearch] = useState('');
    const [playlistSearch, setPlaylistSearch] = useState('');
    // TrackTable's sorted order, read only by the SoundCloud export. A ref, not
    // state: storing it re-rendered this view and the whole table again.
    const displayTracksRef = useRef([]);
    const handleSortedTracksChange = useCallback((sorted) => {
        displayTracksRef.current = sorted;
    }, []);

    const allPlaylists = useMemo(() => flattenPlaylists(tree), [tree]);

    // Counts the requests per list: only the newest one may fill the view.
    const treeRunRef = useRef(0);
    const collectionRunRef = useRef(0);
    const playlistRunRef = useRef(0);

    const loadTree = useCallback(async () => {
        const run = ++treeRunRef.current;
        const isCurrent = () => run === treeRunRef.current;
        setTreeState('loading');
        try {
            const rows = await loadListWithRetry(
                (config) => api.get('/api/playlists/tree', config),
                { isCurrent }
            );
            if (rows === null) return;
            setTree(rows);
            setTreeState('ready');
        } catch (err) {
            console.error('Failed to load playlist tree:', err);
            setTreeState('failed');
            toast.error(`Playlists not loaded: ${libraryErrorText(err, 'no answer')}`);
        }
    }, [toast]);

    const loadAllTracks = useCallback(async () => {
        const run = ++collectionRunRef.current;
        const isCurrent = () => run === collectionRunRef.current;
        setCollectionState('loading');
        try {
            const rows = await loadListWithRetry(fetchLibraryTracks, { isCurrent });
            if (rows === null) return;
            setAllTracks(rows);
            setCollectionState('ready');
        } catch (err) {
            console.error('Failed to load all tracks', err);
            setCollectionState('failed');
            toast.error(`Collection not loaded: ${libraryErrorText(err, 'no answer')}`);
        }
    }, [toast]);

    const reloadLibrary = () => {
        loadTree();
        loadAllTracks();
    };

    useEffect(() => {
        if (!libraryStatus?.loaded) return undefined;
        loadTree();
        loadAllTracks();
        return () => {
            // Closed, or another library: the answers on their way are not wanted any more.
            treeRunRef.current += 1;
            collectionRunRef.current += 1;
        };
    }, [libraryStatus?.loaded, loadTree, loadAllTracks]);

    // Smart Rename / Batch Comment change rows and imports add some while this view stays
    // mounted but hidden: update the Collection (read it again after an import) and re-read
    // the open playlist (a smart one may list other tracks now), or Play and the editor get
    // the old file path and new tracks are missing. Keeps the playlist search; a late answer
    // for a left playlist is dropped.
    useEffect(() => {
        let current = true;
        const stop = onLibraryTracksChanged((changes) => {
            if (changes.length > 0) setAllTracks((rows) => refreshTracks(rows, changes));
            else loadAllTracks();
            if (!selectedPlaylist) return;
            api.get(`/api/playlist/${selectedPlaylist.ID}/tracks?_=${Date.now()}`)
                .then((res) => {
                    if (!current) return;
                    setTracks(res.data);
                    setPlaylistFailed(false);
                })
                .catch((err) => console.error('[PlaylistBrowser] playlist reload failed', err));
        });
        return () => {
            current = false;
            stop();
        };
    }, [selectedPlaylist, loadAllTracks]);

    // Another view made or filled playlists (import, SoundCloud, artist playlists): read the
    // tree and the open playlist again. Nodes keep their key, so open folders stay open.
    useEffect(() => {
        if (!libraryStatus?.loaded) return undefined;
        let current = true;
        const stop = onPlaylistsChanged(() => {
            loadTree();
            if (!selectedPlaylist) return;
            api.get(`/api/playlist/${selectedPlaylist.ID}/tracks?_=${Date.now()}`)
                .then((res) => {
                    if (!current) return;
                    setTracks(res.data);
                    setPlaylistFailed(false);
                })
                .catch((err) => console.error('[PlaylistBrowser] playlist reload failed', err));
        });
        return () => {
            current = false;
            stop();
        };
    }, [libraryStatus?.loaded, selectedPlaylist, loadTree]);

    // Smart Rename starts with the playlist shown here; the Collection, a deleted playlist
    // and a newly mounted view (another library) leave none.
    useEffect(() => rememberPlaylist(selectedPlaylist?.ID), [selectedPlaylist]);

    const handleSelectCollection = () => {
        setSelectedPlaylist(null);
        setShowCollection(true);
        setPlaylistSearch('');
        if (collectionState === 'failed') loadAllTracks();
    };

    const handleSelect = async (node) => {
        const run = ++playlistRunRef.current;
        setSelectedPlaylist(node);
        setShowCollection(false);
        setLoading(true);
        setPlaylistSearch('');
        try {
            const rows = await loadListWithRetry(
                (config) => api.get(`/api/playlist/${node.ID}/tracks?_=${Date.now()}`, config),
                { isCurrent: () => run === playlistRunRef.current }
            );
            if (rows === null) return;
            setTracks(rows);
            setPlaylistFailed(false);
        } catch (err) {
            console.error('Failed to load playlist tracks', err);
            setTracks([]);
            setPlaylistFailed(true);
            toast.error(`"${node.Name}" not loaded: ${libraryErrorText(err, 'no answer')}`);
        }
        setLoading(false);
    };

    // "Auto Playlists > By Label": one playlist per label with enough tracks. A re-run
    // reuses each playlist and only adds missing tracks. Labels only — the "Artists"
    // folder belongs to the Artist Hub projection.
    const handleSmartPlaylists = async () => {
        setIsProcessing(true);
        toast.info('Building label playlists…');
        try {
            const res = await api.post(
                '/api/library/smart-playlists',
                { label_threshold: SMART_PLAYLIST_LABEL_THRESHOLD },
                { timeout: LABEL_PLAYLISTS_TIMEOUT_MS }
            );
            loadTree();
            const { ok, text } = labelPlaylistsSummary(res.data, SMART_PLAYLIST_LABEL_THRESHOLD);
            toast.addToast(text, ok ? 'success' : 'error', LABEL_PLAYLISTS_TOAST_MS);
        } catch (err) {
            console.error('[PlaylistBrowser] smart-playlists failed', err);
            toast.error(
                `Label playlists failed: ${err?.response?.data?.detail || err?.message || err}`
            );
        } finally {
            setIsProcessing(false);
        }
    };

    const handleCleanTitles = async () => {
        const currentTracks = showCollection ? filteredCollectionTracks : tracks;
        if (!currentTracks.length) return;
        setIsProcessing(true);
        try {
            const trackIds = currentTracks.map((t) => t.id);
            const preview = await api.post('/api/library/clean-titles', {
                track_ids: trackIds,
                dry_run: true,
            });
            const changes = preview.data?.success || [];
            if (!changes.length) {
                toast.info('No title repeats its artist.');
                return;
            }
            const sample = changes
                .slice(0, CLEAN_TITLES_PREVIEW_ROWS)
                .map((c) => `${c.old}  →  ${c.new}`)
                .join('\n');
            const more = changes.length - CLEAN_TITLES_PREVIEW_ROWS;
            const ok = await confirmModal({
                title: `Remove the artist from ${changes.length} title(s)?`,
                message: more > 0 ? `${sample}\n… and ${more} more` : sample,
                confirmLabel: 'Clean titles',
            });
            if (!ok) return;
            const res = await api.post('/api/library/clean-titles', {
                track_ids: changes.map((c) => c.id),
            });
            const failed = res.data?.errors?.length || 0;
            const cleaned = res.data?.success?.length || 0;
            if (failed) toast.error(`Cleaned ${cleaned} title(s), ${failed} failed.`);
            else toast.success(`Cleaned ${cleaned} title(s).`);
            if (selectedPlaylist) handleSelect(selectedPlaylist);
            else loadAllTracks();
        } catch (err) {
            console.error('[PlaylistBrowser] clean titles failed', err);
            toast.error('Cleanup failed.');
        } finally {
            setIsProcessing(false);
        }
    };

    // `node`: the right-clicked row; a folder becomes the parent.
    const parentIdFor = (node) =>
        node?.Type === '0'
            ? node.ID
            : selectedPlaylist?.Type === '0'
              ? selectedPlaylist.ID
              : 'ROOT';

    const handleCreatePlaylist = async (node) => {
        const name = await promptModal({
            title: 'New playlist',
            message: 'Enter playlist name:',
            placeholder: 'My Playlist',
        });
        if (!name) return;
        try {
            await api.post('/api/playlists/create', { name, parent_id: parentIdFor(node) });
            loadTree();
            toast.success('Playlist created!');
        } catch (err) {
            toast.error('Failed to create playlist.');
        }
    };

    const handleCreateFolder = async (node) => {
        const name = await promptModal({
            title: 'New folder',
            message: 'Enter folder name:',
            placeholder: 'My Folder',
        });
        if (!name) return;
        try {
            await api.post('/api/playlists/create', {
                name,
                type: '0',
                parent_id: parentIdFor(node),
            });
            loadTree();
            toast.success('Folder created!');
        } catch (err) {
            toast.error('Failed to create folder.');
        }
    };

    const handleRename = (node) => {
        setRenameNode(node);
    };

    const confirmRename = async (newName) => {
        if (!renameNode || !newName || newName === renameNode.Name) {
            setRenameNode(null);
            return;
        }
        try {
            await api.post('/api/playlists/rename', { pid: renameNode.ID, name: newName });
            loadTree();
            toast.success('Renamed successfully');
        } catch (err) {
            toast.error('Failed to rename.');
        }
        setRenameNode(null);
    };

    const handleDuplicate = async (node) => {
        const result = await duplicatePlaylist(node, api, { onStart: toast.info });
        if (!result) {
            toast.info('Es wird noch eine Playlist dupliziert');
            return;
        }
        if (result.error) console.error('[PlaylistBrowser] duplicate failed', result.error);
        if (result.reload) loadTree();
        toast.addToast(result.text, result.type, result.duration);
    };

    const handleDelete = async (node) => {
        if (
            !(await confirmModal({
                title: `Delete "${node.Name}"?`,
                message: 'This cannot be undone.',
                confirmLabel: 'Delete',
                danger: true,
            }))
        )
            return;
        try {
            await api.post('/api/playlists/delete', { pid: node.ID });
            loadTree();
            if (selectedPlaylist?.ID === node.ID) {
                setSelectedPlaylist(null);
                setShowCollection(true);
            }
            toast.success(`"${node.Name}" deleted.`);
        } catch (err) {
            toast.error('Failed to delete.');
        }
    };

    // The Collection / library root exports the whole collection, not a playlist "ROOT".
    const handleExportXml = async (node) => {
        try {
            toast.success(
                rekordboxXmlExportSummary(await exportRekordboxXml(isRootNode(node) ? null : node))
            );
        } catch (err) {
            console.error('[PlaylistBrowser] Rekordbox XML export failed', err);
            const detail = err.response?.data?.detail;
            toast.error(
                `Rekordbox XML export of "${node.Name}" failed${detail ? `: ${detail}` : ''}`
            );
        }
    };

    // Rows whose removal is on its way: a double click must not take out an equal next row.
    const removingRows = useRef(new WeakSet());
    // Removals run one after the other; `gone` = positions already taken out of `list`.
    const removals = useRef({ list: null, gone: [], last: Promise.resolve() });

    // `row` is the clicked row of `tracks`: the playlist can hold the track more than once.
    const handleRemoveTrack = (trackId, row) => {
        if (!selectedPlaylist || removingRows.current.has(row)) return;
        removingRows.current.add(row);
        if (removals.current.list !== tracks) {
            removals.current = { list: tracks, gone: [], last: removals.current.last };
        }
        const { gone, last } = removals.current;
        removals.current.last = last.then(() => removeRow(trackId, row, gone));
    };

    const removeRow = async (trackId, row, gone) => {
        const position = storedPosition(tracks, row);
        try {
            await api.post('/api/playlists/remove-track', {
                pid: selectedPlaylist.ID,
                track_id: trackId,
                index: positionAfterRemovals(position, gone),
            });
            gone.push(position);
            handleSelect(selectedPlaylist);
            toast.success('Track removed from playlist.');
        } catch (err) {
            removingRows.current.delete(row);
            console.error('[PlaylistBrowser] remove from playlist failed', err);
            toast.error(libraryErrorText(err, 'Failed to remove track.'));
            if (err.response?.status === 409) handleSelect(selectedPlaylist);
        }
    };

    // TrackTable asks for confirmation (with the track title) before calling this.
    const handleDeleteFromCollection = async (trackId) => {
        try {
            await api.delete(`/api/track/${trackId}`);
            toast.success('Track removed from the library.');
            if (selectedPlaylist) handleSelect(selectedPlaylist);
            loadAllTracks();
            loadTree();
        } catch (err) {
            console.error('[PlaylistBrowser] delete track failed', err);
            toast.error(err.response?.data?.detail || 'Failed to remove the track.');
        }
    };

    const handleAddToPlaylist = async (playlistId, trackId) => {
        try {
            await api.post('/api/playlists/add-track', { pid: playlistId, track_id: trackId });
            toast.success('Track added to playlist!');
            if (selectedPlaylist?.ID === playlistId) handleSelect(selectedPlaylist);
        } catch (err) {
            const reason = err.response?.data?.detail;
            toast.error(typeof reason === 'string' ? reason : 'Failed to add track to playlist.');
        }
    };

    const handleMoveNode = async (sourceId, targetId, position = 'inside') => {
        try {
            let actualParentId = 'ROOT';

            if (position === 'inside') {
                actualParentId = targetId;
            } else {
                // Sibling move: inherit target's parent
                const findParent = (nodes, tid) => {
                    for (const n of nodes) {
                        if (n.Children && n.Children.some((c) => c.ID === tid)) return n.ID;
                        if (n.Children) {
                            const found = findParent(n.Children, tid);
                            if (found) return found;
                        }
                    }
                    return 'ROOT';
                };
                actualParentId = findParent(tree, targetId);
            }

            await api.post('/api/playlists/move', {
                pid: sourceId,
                parent_id: actualParentId,
                target_id: targetId,
                position: position,
            });
            loadTree();
            toast.success('Item moved successfully!');
        } catch (err) {
            toast.error('Failed to move item.');
        }
    };

    const handleSync = async () => {
        setIsProcessing(true);
        try {
            await api.post('/api/library/sync');
            toast.success('Changes committed and synced!');
            loadTree();
        } catch (err) {
            toast.error('Sync failed.');
        } finally {
            setIsProcessing(false);
        }
    };

    const onPlaylistContextMenu = (e, node) => playlistMenu.open(e, node, node.Name);

    const buildPlaylistItems = (node) =>
        playlistMenuItems(node, {
            select: handleSelect,
            // The analysis is written to master.db, which an XML library does not have.
            analyze:
                libraryStatus?.mode === 'live'
                    ? (n) =>
                          playlistAnalysis.start(n, {
                              api,
                              ask: askAnalysisDepth,
                              notify: toast.addToast,
                          })
                    : undefined,
            editSmart: (n) => {
                setSmartEditorEditing({ id: n.ID, name: n.Name, criteria: n.SmartList || {} });
                setShowSmartEditor(true);
            },
            rename: handleRename,
            duplicate: handleDuplicate,
            exportXml: handleExportXml,
            remove: handleDelete,
            createFolder: handleCreateFolder,
            createPlaylist: handleCreatePlaylist,
            createSmart: (n) => {
                setSmartEditorParent(n?.Type === '0' ? n.ID : 'ROOT');
                setShowSmartEditor(true);
            },
        });

    const handleExportSoundCloud = async () => {
        if (!selectedPlaylist || !tracks.length) return;
        setScExporting(true);
        setShowScProgress(true);
        try {
            const isTauri = !!(
                window.__TAURI_INTERNALS__ ||
                window.__TAURI_METADATA__ ||
                window.__TAURI__
            );
            if (!isTauri) {
                toast.error('SoundCloud export is only available in the desktop app.');
                return;
            }
            const { invoke } = await import('@tauri-apps/api/core');
            const sorted = displayTracksRef.current;
            const exportTracks = sorted.length > 0 ? sorted : tracks;
            const scTracks = exportTracks.map((t) => ({
                artist: t.Artist || '',
                title: t.Title || '',
                duration_ms: Math.round((t.TotalTime || 0) * 1000),
            }));
            const result = await invoke('export_to_soundcloud', {
                playlistName: selectedPlaylist.Name,
                tracks: scTracks,
                mode: await getScAuthMode(),
            });
            toast.success(result);
        } catch (err) {
            toast.error(`SoundCloud export failed: ${err}`);
        } finally {
            setScExporting(false);
            setShowScProgress(false);
        }
    };

    // ── FAILSAFE: document-level contextmenu listener ────────────────────
    // React's per-node onContextMenu sometimes silently fails inside Tauri
    // WebView2 when an ancestor toggles draggable mid-render. We catch
    // contextmenu events at the document and resolve the right node from a
    // data-pl-id attribute. Works regardless of React reconciliation timing.
    useEffect(() => {
        const handleDocCtx = (e) => {
            // 1. Track-row right-click handled by TrackTable's own listener — skip
            if (e.target.closest && e.target.closest('[data-track-row]')) return;
            const cell = e.target.closest && e.target.closest('[data-pl-id]');
            if (!cell) return;
            const id = cell.getAttribute('data-pl-id');
            // Walk current tree to resolve the full node object
            const findInTree = (nodes) => {
                for (const n of nodes || []) {
                    if (String(n.ID) === id) return n;
                    const hit = findInTree(n.Children);
                    if (hit) return hit;
                }
                return null;
            };
            const node = findInTree(tree);
            if (node) openPlaylistMenu(e, node, node.Name);
        };
        document.addEventListener('contextmenu', handleDocCtx, true); // capture phase
        return () => document.removeEventListener('contextmenu', handleDocCtx, true);
    }, [tree, openPlaylistMenu]);

    // Deferred: the keystroke render reuses the previous result (memo hit) and
    // the re-filter + table update run in a background render React can drop
    // when the next key arrives.
    const deferredCollectionSearch = useDeferredValue(collectionSearch);
    const deferredPlaylistSearch = useDeferredValue(playlistSearch);

    const filteredCollectionTracks = useMemo(
        () => filterTracks(allTracks, deferredCollectionSearch),
        [allTracks, deferredCollectionSearch]
    );

    const filteredPlaylistTracks = useMemo(
        () => filterTracks(tracks, deferredPlaylistSearch),
        [tracks, deferredPlaylistSearch]
    );

    const currentViewTracks = showCollection ? filteredCollectionTracks : filteredPlaylistTracks;
    const isIntelligentSelected = selectedPlaylist?.Type === '4';
    // A folder lists its own tracks and those of its playlists as one list without doubles:
    // a row is no position there.
    const canEditPlaylist =
        !!selectedPlaylist && !isIntelligentSelected && selectedPlaylist.Type !== '0';
    const canDeleteTracks = libraryStatus?.mode !== 'live';
    const tablePlaylistId = showCollection ? 'COLLECTION' : selectedPlaylist?.ID;

    const handleReorderTrack = (trackId, newIndex, fromIndex, visibleRows) => {
        const move = planMove(tracks, visibleRows, fromIndex, newIndex);
        if (!move) {
            toast.info(ORDER_LOCKED_HINT);
            return;
        }
        api.post('/api/playlists/reorder', {
            pid: selectedPlaylist.ID,
            track_id: trackId,
            ...move,
        })
            .then(() => {
                toast.success('Track reordered');
                handleSelect(selectedPlaylist);
            })
            .catch((err) => {
                console.error('[PlaylistBrowser] reorder failed', err);
                toast.error(libraryErrorText(err, 'Reorder failed'));
                if (err.response?.status === 409) handleSelect(selectedPlaylist);
            });
    };

    // Latest handlers behind stable wrappers, so the memoised table below keeps
    // its props across renders that change nothing it shows.
    const tableHandlersRef = useRef(null);
    useLayoutEffect(() => {
        tableHandlersRef.current = {
            reorder: handleReorderTrack,
            remove: handleRemoveTrack,
            deleteFromCollection: handleDeleteFromCollection,
            addToPlaylist: handleAddToPlaylist,
        };
    });
    const tableHandlers = useMemo(
        () => ({
            reorder: (...args) => tableHandlersRef.current.reorder(...args),
            remove: (...args) => tableHandlersRef.current.remove(...args),
            deleteFromCollection: (...args) =>
                tableHandlersRef.current.deleteFromCollection(...args),
            addToPlaylist: (...args) => tableHandlersRef.current.addToPlaylist(...args),
        }),
        []
    );

    // TrackTable renders every row and is not memoised itself. As a memoised
    // element React skips it on renders that leave its inputs alone: the
    // keystroke render before the deferred search lands (~600 ms per key at
    // 4.7k rows otherwise), context-menu / modal / spinner state, etc.
    const trackTable = useMemo(
        () => (
            <TrackTable
                tracks={currentViewTracks}
                onSelectTrack={onSelectTrack}
                onEditTrack={onEditTrack}
                onPlay={onPlayTrack}
                variant="minimal"
                onSortedTracksChange={handleSortedTracksChange}
                onReorder={canEditPlaylist ? tableHandlers.reorder : undefined}
                dragToPlaylists
                onRemove={canEditPlaylist ? tableHandlers.remove : undefined}
                // The live Rekordbox library cannot delete tracks (rbox 0.1.7): no menu item there.
                onDelete={canDeleteTracks ? tableHandlers.deleteFromCollection : undefined}
                onAddToPlaylist={tableHandlers.addToPlaylist}
                availablePlaylists={allPlaylists}
                playlistId={tablePlaylistId}
            />
        ),
        [
            currentViewTracks,
            onSelectTrack,
            onEditTrack,
            onPlayTrack,
            handleSortedTracksChange,
            canEditPlaylist,
            canDeleteTracks,
            tableHandlers,
            allPlaylists,
            tablePlaylistId,
        ]
    );

    // Determine what to show in the main content area
    const currentViewTitle = showCollection ? 'Collection' : selectedPlaylist?.Name || '';
    const currentViewCount = showCollection ? allTracks.length : tracks.length;
    // Without rows a running or failed load must not look like an empty library.
    const collectionLoading = collectionState === 'loading' && allTracks.length === 0;
    const collectionFailed = collectionState === 'failed' && allTracks.length === 0;
    const tableLoading = showCollection ? collectionLoading : loading;
    const tableFailed = showCollection ? collectionFailed : playlistFailed;

    return (
        <div className="flex h-full relative">
            <RenameModal
                isOpen={!!renameNode}
                initialValue={renameNode?.Name}
                onClose={() => setRenameNode(null)}
                onConfirm={confirmRename}
                title={`Rename ${renameNode?.Type === '0' ? 'Folder' : 'Playlist'}`}
            />
            {/* SIDEBAR */}
            <div
                className="border-r border-white/5 overflow-y-auto bg-mx-deepest/30 backdrop-blur-md flex flex-col shrink-0 relative"
                style={{ width: '280px' }}
            >
                {/* Sidebar Header */}
                <div className="sticky top-0 bg-mx-deepest/90 z-10 border-b border-white/5 backdrop-blur-xl shrink-0">
                    <div className="flex justify-between items-center px-3 py-3">
                        <h3 className="text-[10px] font-bold text-ink-muted uppercase tracking-widest">
                            Library
                        </h3>
                        <div className="flex gap-0.5">
                            <button
                                onClick={reloadLibrary}
                                className="p-1.5 hover:bg-white/5 rounded text-ink-muted"
                                title="Refresh"
                            >
                                <RotateCw
                                    size={12}
                                    className={
                                        treeState === 'loading' || collectionState === 'loading'
                                            ? 'animate-spin'
                                            : ''
                                    }
                                />
                            </button>
                            <button
                                onClick={() => handleCreatePlaylist()}
                                className="p-1.5 hover:bg-white/5 rounded text-amber2"
                                title="New Playlist"
                            >
                                <Plus size={12} />
                            </button>
                            <button
                                onClick={() => handleCreateFolder()}
                                className="p-1.5 hover:bg-white/5 rounded text-amber-500"
                                title="New Folder"
                            >
                                <FolderPlus size={12} />
                            </button>
                            <button
                                onClick={handleSmartPlaylists}
                                disabled={isProcessing}
                                className="p-1.5 hover:bg-white/5 rounded text-purple-400 disabled:opacity-30"
                                aria-label="Label playlists"
                                title={`Label playlists: one playlist per label with ${SMART_PLAYLIST_LABEL_THRESHOLD}+ tracks in Auto Playlists › By Label. Running it again only adds missing tracks.`}
                            >
                                <Tag size={12} className={isProcessing ? 'animate-pulse' : ''} />
                            </button>
                        </div>
                    </div>
                    <PlaylistAnalysisBar />
                </div>

                {/* Collection Node */}
                <div
                    className={`flex items-center gap-2.5 px-3 py-2.5 cursor-pointer transition-all border-b border-white/5
                        ${showCollection ? 'bg-amber2/10 text-white' : 'text-ink-secondary hover:text-ink-primary hover:bg-white/5'}`}
                    onClick={handleSelectCollection}
                    // The collection acts as the library root: create / smart / folder
                    // actions are reachable here too.
                    onContextMenu={(e) => playlistMenu.open(e, COLLECTION_ROOT, 'Collection')}
                >
                    <div
                        className={`p-1.5 rounded-lg ${showCollection ? 'bg-amber2/20' : 'bg-white/5'}`}
                    >
                        <Database size={14} className="text-amber2" />
                    </div>
                    <div className="flex-1 min-w-0">
                        <div className="text-[13px] font-semibold truncate">Collection</div>
                        <div className="text-[10px] text-ink-muted font-mono">
                            {collectionLoading
                                ? 'Loading…'
                                : collectionFailed
                                  ? 'Not loaded'
                                  : `${allTracks.length} tracks`}
                        </div>
                    </div>
                </div>

                {/* Playlist Tree */}
                <div className="px-1 pt-2 pb-1">
                    <div className="text-[9px] font-bold text-ink-placeholder uppercase tracking-widest px-2 mb-1">
                        Playlists
                    </div>
                </div>
                <div
                    className="flex-1 overflow-y-auto pb-4"
                    onContextMenu={(e) => {
                        // Right-click on empty area inside the tree → ROOT-level options
                        if (e.target === e.currentTarget)
                            playlistMenu.open(e, LIBRARY_ROOT, 'Library');
                    }}
                    onDragOver={(e) => {
                        if (isTrackDrag(e.dataTransfer)) return;
                        e.preventDefault();
                        e.dataTransfer.dropEffect = 'move';
                    }}
                    onDrop={(e) => {
                        e.preventDefault();
                        if (isTrackDrag(e.dataTransfer)) return;
                        try {
                            const data = JSON.parse(e.dataTransfer.getData('application/json'));
                            if (data.id && handleMoveNode) {
                                handleMoveNode(data.id, 'ROOT', 'inside');
                            }
                        } catch (err) {
                            console.error('Drop failed', err);
                        }
                    }}
                >
                    {tree.length === 0 && treeState === 'loading' && (
                        <div className="px-3 py-2 text-[11px] text-ink-muted">
                            Loading playlists…
                        </div>
                    )}
                    {tree.length === 0 && treeState === 'failed' && (
                        <div className="px-3 py-2 text-[11px] text-ink-muted">
                            Playlists not loaded.{' '}
                            <button onClick={loadTree} className="text-amber2 hover:underline">
                                Try again
                            </button>
                        </div>
                    )}
                    {tree.map((n) => (
                        <PlaylistNode
                            key={n.ID}
                            node={n}
                            onSelect={handleSelect}
                            onContextMenu={onPlaylistContextMenu}
                            onMoveNode={handleMoveNode}
                            onDropTrack={handleAddToPlaylist}
                            onRename={handleRename}
                            selectedId={selectedPlaylist?.ID}
                        />
                    ))}
                </div>

                {playlistMenu.render(buildPlaylistItems)}

                {showSmartEditor && (
                    <SmartPlaylistEditor
                        parentId={smartEditorParent}
                        existing={smartEditorEditing}
                        onClose={() => {
                            setShowSmartEditor(false);
                            setSmartEditorEditing(null);
                        }}
                        onSaved={() => {
                            setShowSmartEditor(false);
                            setSmartEditorEditing(null);
                            loadTree();
                        }}
                    />
                )}
            </div>

            {/* MAIN CONTENT AREA */}
            <div className="flex-1 bg-transparent flex flex-col overflow-hidden relative">
                {selectedPlaylist || showCollection ? (
                    <div className="flex-1 overflow-y-auto flex flex-col">
                        {/* Header */}
                        <div className="pb-head p-5 border-b border-white/5 bg-mx-shell/40 backdrop-blur-xl flex justify-between items-end shrink-0">
                            <div className="flex items-center gap-4">
                                <div
                                    className={`pb-head-icon p-2.5 rounded-xl ${showCollection ? 'bg-amber2/15' : isIntelligentSelected ? 'bg-purple-500/15' : 'bg-mx-card'}`}
                                >
                                    {showCollection ? (
                                        <Database size={24} className="text-amber2" />
                                    ) : isIntelligentSelected ? (
                                        <Sparkles size={24} className="text-purple-400" />
                                    ) : (
                                        <ListMusic size={24} className="text-amber2" />
                                    )}
                                </div>
                                <div>
                                    <h1 className="pb-head-title text-2xl font-bold text-white tracking-tight flex items-center gap-2">
                                        {currentViewTitle}
                                        {isIntelligentSelected && (
                                            <span className="text-xs bg-purple-500/20 text-purple-400 px-2 py-0.5 rounded-full font-bold uppercase tracking-wider">
                                                Intelligent
                                            </span>
                                        )}
                                    </h1>
                                    <p className="text-ink-muted font-mono text-xs mt-0.5">
                                        {tableLoading
                                            ? 'LOADING…'
                                            : tableFailed
                                              ? 'NOT LOADED'
                                              : `${currentViewTracks.length}${
                                                    currentViewTracks.length !== currentViewCount
                                                        ? ` / ${currentViewCount}`
                                                        : ''
                                                } TRACKS`}
                                    </p>
                                </div>
                            </div>

                            <div className="flex items-center gap-2">
                                {/* Search */}
                                <div className="relative group">
                                    <input
                                        type="text"
                                        placeholder="Search..."
                                        title={SEARCH_SYNTAX_HINT}
                                        value={showCollection ? collectionSearch : playlistSearch}
                                        onChange={(e) =>
                                            showCollection
                                                ? setCollectionSearch(e.target.value)
                                                : setPlaylistSearch(e.target.value)
                                        }
                                        className="bg-mx-shell/60 border border-white/5 rounded-lg py-1.5 pl-3 pr-3 text-xs text-ink-primary focus:outline-none focus:border-amber2/50 w-48 transition-all"
                                    />
                                </div>
                                {selectedPlaylist && !isIntelligentSelected && (
                                    <>
                                        <button
                                            onClick={handleExportSoundCloud}
                                            disabled={scExporting || !tracks.length}
                                            className="flex items-center gap-1.5 px-3 py-1.5 bg-gradient-to-r from-orange-600 to-orange-500 hover:from-orange-500 hover:to-orange-400 rounded-lg text-xs font-bold transition-all border border-orange-400/20 shadow-lg shadow-orange-500/10 disabled:opacity-30 text-white"
                                        >
                                            <Upload
                                                size={12}
                                                className={scExporting ? 'animate-pulse' : ''}
                                            />
                                            {scExporting ? 'Exporting...' : 'SoundCloud'}
                                        </button>
                                        <button
                                            onClick={handleCleanTitles}
                                            disabled={isProcessing || !tracks.length}
                                            className="flex items-center gap-1.5 px-3 py-1.5 bg-mx-card hover:bg-mx-hover rounded-lg text-xs font-bold transition-all border border-white/5 disabled:opacity-30"
                                        >
                                            <Edit2 size={12} className="text-orange-400" />
                                            Clean
                                        </button>
                                    </>
                                )}
                            </div>
                        </div>

                        {/* Track Table */}
                        {tableLoading ? (
                            <div className="flex-1 flex items-center justify-center">
                                <div className="text-amber2 animate-pulse flex flex-col items-center">
                                    <div className="w-10 h-10 border-4 border-amber2 border-t-transparent rounded-full animate-spin mb-4"></div>
                                    <span className="text-sm font-medium">Loading tracks...</span>
                                </div>
                            </div>
                        ) : tableFailed ? (
                            <div className="flex-1 flex flex-col items-center justify-center text-ink-muted">
                                <Database size={48} className="mb-4 opacity-30 text-amber2" />
                                <p className="mb-4 text-sm">
                                    {showCollection ? 'The collection' : 'This playlist'} could not
                                    be loaded. The backend may still be busy.
                                </p>
                                <button
                                    onClick={() =>
                                        showCollection
                                            ? reloadLibrary()
                                            : handleSelect(selectedPlaylist)
                                    }
                                    className="px-4 py-1.5 bg-mx-card hover:bg-mx-hover rounded-lg text-xs font-bold border border-white/5"
                                >
                                    Try again
                                </button>
                            </div>
                        ) : (
                            <div className="flex-1 overflow-hidden flex flex-col p-3 pt-1">
                                {trackTable}
                            </div>
                        )}
                    </div>
                ) : (
                    <div className="flex-1 flex flex-col items-center justify-center text-ink-muted">
                        <ListMusic size={64} className="mb-6 opacity-20" />
                        <p className="text-xl font-light text-ink-muted">
                            Select a playlist to view tracks
                        </p>
                    </div>
                )}
            </div>

            <SoundCloudProgressModal
                isOpen={showScProgress}
                onClose={() => setShowScProgress(false)}
            />
        </div>
    );
};

export default PlaylistBrowser;
