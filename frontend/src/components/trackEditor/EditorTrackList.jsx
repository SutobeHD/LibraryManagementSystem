import React, { useDeferredValue, useEffect, useMemo, useState } from 'react';
import { Search } from 'lucide-react';
import api, { fetchLibraryTracks } from '../../api/api';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { SEARCH_SYNTAX_HINT, filterTracks } from '../../utils/trackSearch';
import TrackTable from '../TrackTable';
import { editorTrackId, flattenPlaylists } from './editorModel';
import LeftTracks from './LeftTracks';
import { EDITOR_LIST_PREFIX } from './openTrackEditor';

export const COLLECTION = 'collection';
export const OPENED = 'opened';

const COLUMNS = ['index', 'Title', 'Artist', 'BPM', 'Key', 'TotalTime'];
const MIN_WIDTH = 520;
const NO_TRACKS = [];
const INDENT = '\u00a0\u00a0';

/** Behind the time: the track has edits of its cues or beatgrid that are only in this app. */
const EditDot = ({ cues, grid }) => {
    if (!cues && !grid) return null;
    const names = [cues && 'Cues', grid && 'Beatgrid'].filter(Boolean).join(' and ');
    const text =
        cues?.unsaved || grid?.unsaved
            ? `${names}: edits not saved yet`
            : `${names} edited in this app`;
    return (
        <span
            role="img"
            aria-label={text}
            title={text}
            className="block w-[6px] h-[6px] mx-auto rounded-full bg-info"
        />
    );
};

/**
 * Track list of the page: the Collection, one playlist, or the list a track was opened
 * from elsewhere (`opened`: `{ tracks, playlistId, serial }`). `libraryKey` is '' until a library
 * is loaded and changes with it. `edited` and `editedGrids` are the Maps of useEditedTracks,
 * `leftRows` its rows without a track. `active` is false while the page is hidden.
 */
const EditorTrackList = ({
    libraryKey,
    source,
    onSource,
    opened,
    markedId,
    markedRow,
    edited,
    editedGrids,
    leftRows,
    active,
    onOpen,
    onOpenStudio,
    onSorted,
}) => {
    const [playlists, setPlaylists] = useState([]);
    const [loaded, setLoaded] = useState({ key: null, tracks: NO_TRACKS, error: '' });
    const [query, setQuery] = useState('');
    const [version, setVersion] = useState(0);
    const deferredQuery = useDeferredValue(query);

    // An old search could hide the track that was just opened with its list.
    const [seenSerial, setSeenSerial] = useState(opened?.serial);
    if (opened?.serial !== seenSerial) {
        setSeenSerial(opened?.serial);
        setQuery('');
    }

    useEffect(() => onLibraryTracksChanged(() => setVersion((n) => n + 1)), []);

    useEffect(() => {
        if (!libraryKey) return undefined;
        const controller = new AbortController();
        api.get('/api/playlists/tree', { signal: controller.signal })
            .then((res) => setPlaylists(flattenPlaylists(res.data)))
            .catch((err) => {
                if (!controller.signal.aborted)
                    console.error('[TrackEditor] playlists not loaded', err);
            });
        return () => controller.abort();
    }, [libraryKey]);

    const key = `${libraryKey}|${source}`;
    useEffect(() => {
        if (!libraryKey || source === OPENED) return undefined;
        const controller = new AbortController();
        const config = { signal: controller.signal };
        const request =
            source === COLLECTION
                ? fetchLibraryTracks(config)
                : api.get(`/api/playlist/${encodeURIComponent(source)}/tracks`, config);
        request
            .then((res) =>
                setLoaded({
                    key,
                    tracks: Array.isArray(res.data) ? res.data : NO_TRACKS,
                    error: '',
                })
            )
            .catch((err) => {
                if (controller.signal.aborted) return;
                console.error('[TrackEditor] track list not loaded', err);
                setLoaded({ key, tracks: NO_TRACKS, error: 'Track list could not be loaded' });
            });
        return () => controller.abort();
    }, [libraryKey, source, key, version]);

    const current = loaded.key === key ? loaded : null;
    const tracks = source === OPENED ? opened?.tracks || NO_TRACKS : (current?.tracks ?? NO_TRACKS);
    const shown = useMemo(() => filterTracks(tracks, deferredQuery), [tracks, deferredQuery]);

    let notice = '';
    if (!tracks.length) {
        if (!libraryKey) notice = 'No library is loaded';
        else if (source !== OPENED && !current) notice = 'Loading tracks...';
        else notice = current?.error || 'No tracks in this list';
    } else if (!shown.length) {
        notice = 'No track matches the search';
    }

    const openedName = playlists.find((p) => p.id === String(opened?.playlistId))?.name;

    const dotColumn = useMemo(
        () => [
            {
                id: 'edited',
                label: '',
                width: '20px',
                render: (t) => (
                    <EditDot
                        cues={edited.get(editorTrackId(t))}
                        grid={editedGrids.get(editorTrackId(t))}
                    />
                ),
            },
        ],
        [edited, editedGrids]
    );

    // Not memoised itself, and the page re-renders on every play / pause.
    const table = useMemo(
        () => (
            <TrackTable
                // Another list starts in its own order, not in the last one's sorting.
                key={source === OPENED ? `${OPENED}:${opened?.serial}` : source}
                tracks={shown}
                variant="minimal"
                playlistId={`${EDITOR_LIST_PREFIX}${source}`}
                columnsStorageKey="track_editor_columns"
                defaultColumnIds={COLUMNS}
                minWidth={MIN_WIDTH}
                markedId={markedId}
                markedRow={markedRow}
                customColumns={dotColumn}
                onEditTrack={onOpen}
                onOpenStudio={onOpenStudio}
                onSortedTracksChange={onSorted}
            />
        ),
        [
            source,
            opened?.serial,
            shown,
            markedId,
            markedRow,
            dotColumn,
            onOpen,
            onOpenStudio,
            onSorted,
        ]
    );

    return (
        <section className="flex-1 min-w-0 min-h-0 flex flex-col bg-mx-shell">
            <div className="h-8 shrink-0 px-[10px] flex items-center gap-2">
                <select
                    value={source}
                    aria-label="Playlist"
                    onChange={(e) => {
                        onSource(e.target.value);
                        // Gives the keys back to the page.
                        e.currentTarget.blur();
                    }}
                    className="w-[170px] h-6 px-1 bg-mx-input border border-line rounded-mx-sm text-[11px] text-ink-primary focus:outline-none focus:border-amber2"
                >
                    <option value={COLLECTION}>Collection</option>
                    {opened?.tracks && (
                        <option value={OPENED}>
                            {openedName ? `Opened from ${openedName}` : 'Opened list'}
                        </option>
                    )}
                    {playlists.map((p) => (
                        <option key={p.id} value={p.id} disabled={p.folder}>
                            {INDENT.repeat(p.depth)}
                            {p.name}
                        </option>
                    ))}
                </select>
                <span className="font-mono text-[11px] text-ink-muted whitespace-nowrap">
                    {shown.length === tracks.length
                        ? `${tracks.length} tracks`
                        : `${shown.length} / ${tracks.length} tracks`}
                </span>
                <span className="flex-1" />
                <div className="relative">
                    <Search
                        size={12}
                        className="absolute left-2 top-1/2 -translate-y-1/2 text-ink-muted"
                    />
                    <input
                        type="text"
                        value={query}
                        placeholder="Search..."
                        title={SEARCH_SYNTAX_HINT}
                        onChange={(e) => setQuery(e.target.value)}
                        onKeyDown={(e) => {
                            if (e.key === 'Escape') e.currentTarget.blur();
                        }}
                        className="w-[210px] h-6 pl-7 pr-2 bg-mx-input border border-line rounded-mx-sm text-[11px] text-ink-primary focus:outline-none focus:border-amber2"
                    />
                </div>
            </div>
            <div className="relative flex-1 min-h-0">
                {table}
                {notice && (
                    <p className="absolute inset-x-0 top-12 text-center text-[12px] text-ink-muted pointer-events-none">
                        {notice}
                    </p>
                )}
            </div>
            <LeftTracks rows={leftRows} active={active} />
        </section>
    );
};

export default EditorTrackList;
