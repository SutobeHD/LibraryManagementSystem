/**
 * DawBrowser — Left panel file/library browser for the DJ Edit DAW
 *
 * Lists tracks from the library and recent .rbep projects.
 * Tracks can be clicked to load into the editor.
 * Now includes Palette tab and collapse toggle.
 */

import React, { useState, useEffect, useMemo } from 'react';
import { Search, Music, FolderOpen, Grid, ChevronDown, ChevronUp, FileAudio } from 'lucide-react';
import api, { fetchLibraryTracks } from '../../api/api';
import { onLibraryTracksChanged } from '../../utils/libraryEvents';
import { refreshTracks } from '../../utils/trackRefresh';

// The backend ignores `limit` and returns the whole library, and these rows are
// not virtualized — cap what reaches the DOM. Search reaches the rest.
const ROW_LIMIT = 200;

const DawBrowser = React.memo((props) => {
    const { onLoadTrack, onOpenProject, projectFile, isCollapsed, onToggleCollapse } = props;
    const [searchQuery, setSearchQuery] = useState('');
    const [tracks, setTracks] = useState([]);
    const [projects, setProjects] = useState(null); // null until the first answer
    const [activeSection, setActiveSection] = useState('library'); // 'library' | 'projects' | 'palette'
    const [isLoading, setIsLoading] = useState(false);

    // Smart Rename / Batch Comment: a double-click must load the file from its new path.
    useEffect(
        () =>
            onLibraryTracksChanged((changes) => setTracks((rows) => refreshTracks(rows, changes))),
        []
    );

    // Load library tracks — retries once after 3s if backend not ready on mount
    useEffect(() => {
        let retryTimer = null;
        const fetchTracks = async (isRetry = false) => {
            if (!isRetry) setIsLoading(true);
            try {
                const res = await fetchLibraryTracks();
                // Endpoint may return plain array or { tracks: [...] } — handle both
                const tracks = Array.isArray(res.data) ? res.data : res.data?.tracks || [];
                setTracks(tracks);
                if (tracks.length === 0 && !isRetry) {
                    // Library might still be loading — retry in 3s
                    retryTimer = setTimeout(() => fetchTracks(true), 3000);
                }
            } catch (err) {
                console.warn('[DawBrowser] Failed to load tracks:', err);
                if (!isRetry) {
                    // Backend may not be ready yet — retry once after 3s
                    retryTimer = setTimeout(() => fetchTracks(true), 3000);
                }
            }
            if (!isRetry) setIsLoading(false);
        };
        fetchTracks();
        return () => {
            if (retryTimer) clearTimeout(retryTimer);
        };
    }, []);

    // Saved .rbep projects: read when the section opens and when a save gives the open
    // project a (new) file, so a project just saved is listed.
    const isProjectsOpen = activeSection === 'projects';
    useEffect(() => {
        if (!isProjectsOpen) return undefined;
        let isCurrent = true;
        const fetchProjects = async () => {
            try {
                // /api/projects/rbep/list returns [{ name, filename, size, modified }] - no path;
                // a click opens the file via /api/projects/rbep/{name}/raw
                const res = await api.get('/api/projects/rbep/list');
                const raw = Array.isArray(res.data) ? res.data : res.data?.projects || [];
                if (isCurrent) setProjects(raw);
            } catch (err) {
                console.warn('[DawBrowser] Failed to load projects:', err);
                if (isCurrent) setProjects((known) => known ?? []);
            }
        };
        fetchProjects();
        return () => {
            isCurrent = false;
        };
    }, [isProjectsOpen, projectFile]);

    // Library rows carry Title/Artist; lower-case keys are the fallback shape.
    const filteredTracks = useMemo(() => {
        if (!searchQuery) return tracks;
        const q = searchQuery.toLowerCase();
        return tracks.filter(
            (t) =>
                (t.title || t.Title || '').toLowerCase().includes(q) ||
                (t.artist || t.Artist || '').toLowerCase().includes(q)
        );
    }, [tracks, searchQuery]);

    const visibleTracks = useMemo(() => filteredTracks.slice(0, ROW_LIMIT), [filteredTracks]);

    return (
        <div className="w-full h-full flex flex-col bg-mx-deepest/80 border-t border-white/5">
            {/* Header / Tabs / Search */}
            <div className="flex items-center justify-between px-2 py-1 border-b border-white/5 bg-mx-shell/50 h-[32px] shrink-0">
                <div className="flex gap-1 overflow-x-auto no-scrollbar">
                    <TabButton
                        icon={<Music size={10} />}
                        label="Library"
                        active={activeSection === 'library'}
                        onClick={() => setActiveSection('library')}
                    />
                    <TabButton
                        icon={<FolderOpen size={10} />}
                        label="Projects"
                        active={activeSection === 'projects'}
                        onClick={() => setActiveSection('projects')}
                    />
                    <TabButton
                        icon={<Grid size={10} />}
                        label="Palette"
                        active={activeSection === 'palette'}
                        onClick={() => setActiveSection('palette')}
                    />
                </div>

                <div className="flex items-center gap-2">
                    {/* Search only visible if not collapsed (or if enough space) */}
                    <div
                        className={`flex items-center gap-2 bg-mx-card/50 rounded px-2 py-0.5 border border-white/5 w-48 transition-opacity ${isCollapsed ? 'opacity-0 pointer-events-none' : 'opacity-100'}`}
                    >
                        <Search size={10} className="text-ink-muted shrink-0" />
                        <input
                            type="text"
                            placeholder="Search..."
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            className="bg-transparent text-[10px] text-white placeholder-slate-600 w-full focus:outline-none"
                            disabled={isCollapsed}
                        />
                    </div>

                    {/* Collapse Toggle */}
                    <button
                        onClick={onToggleCollapse}
                        className="p-1 text-ink-muted hover:text-white transition-colors"
                        title={isCollapsed ? 'Expand' : 'Collapse'}
                    >
                        {isCollapsed ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
                    </button>
                </div>
            </div>

            {/* Content Area (Hidden if collapsed via parent height, but we render content anyway) */}
            <div
                className={`flex-1 overflow-hidden flex flex-col ${isCollapsed ? 'invisible' : 'visible'}`}
            >
                {activeSection === 'library' && (
                    <>
                        {/* Column Headers */}
                        <div className="flex items-center px-4 py-1 text-[10px] font-bold text-ink-muted border-b border-white/5 bg-mx-shell/30 shrink-0">
                            <div className="w-1/3">Title</div>
                            <div className="w-1/4">Artist</div>
                            <div className="w-16 text-right">BPM</div>
                            <div className="w-16 text-right ml-4">Key</div>
                        </div>

                        {/* List */}
                        <div className="flex-1 overflow-y-auto custom-scrollbar bg-mx-deepest/30">
                            {isLoading ? (
                                <div className="flex items-center justify-center py-8">
                                    <div className="w-4 h-4 border-2 border-amber2/30 border-t-amber2 rounded-full animate-spin" />
                                </div>
                            ) : filteredTracks.length === 0 ? (
                                <p className="text-xs text-ink-placeholder text-center py-8">
                                    {searchQuery ? 'No matches' : 'No tracks loaded'}
                                </p>
                            ) : (
                                visibleTracks.map((track, idx) => (
                                    // Index fallback prevents duplicate `undefined` keys when
                                    // the backend returns tracks without `id`/`TrackID` (e.g.,
                                    // freshly imported rows). Without this fallback, React
                                    // emits the "Each child in a list should have a unique
                                    // key prop" warning every render.
                                    <div
                                        key={track.id ?? track.TrackID ?? `idx-${idx}`}
                                        onDoubleClick={() => onLoadTrack?.(track)}
                                        className="flex items-center px-4 py-1 hover:bg-white/5 transition-colors group cursor-pointer border-b border-white/5 text-xs text-ink-primary"
                                    >
                                        <div className="w-1/3 truncate font-medium text-white group-hover:text-amber2">
                                            {track.title || track.Title || 'Untitled'}
                                        </div>
                                        <div className="w-1/4 truncate text-ink-secondary">
                                            {track.artist || track.Artist || 'Unknown'}
                                        </div>
                                        <div className="w-16 text-right font-mono text-ink-muted">
                                            {(track.bpm || track.BPM)?.toFixed(1) || '-'}
                                        </div>
                                        <div className="w-16 text-right ml-4 font-mono text-ink-muted">
                                            {track.key || track.Key || '-'}
                                        </div>
                                    </div>
                                ))
                            )}
                            {!isLoading && filteredTracks.length > visibleTracks.length && (
                                <p className="text-[10px] text-ink-placeholder text-center py-2">
                                    {visibleTracks.length} of {filteredTracks.length} shown — search
                                    to narrow down
                                </p>
                            )}
                        </div>
                    </>
                )}

                {activeSection === 'projects' && (
                    <div className="flex-1 overflow-y-auto custom-scrollbar p-2">
                        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-2">
                            {projects?.length === 0 ? (
                                <p className="col-span-full text-xs text-ink-placeholder text-center py-8">
                                    No recent projects
                                </p>
                            ) : (
                                projects?.map((prj, idx) => (
                                    <button
                                        key={idx}
                                        onClick={() => onOpenProject?.(prj)}
                                        className="flex items-center gap-2 px-3 py-2 rounded bg-mx-card/40 hover:bg-white/10 border border-white/5 text-left transition-all"
                                    >
                                        <FileAudio size={16} className="text-amber2/70 shrink-0" />
                                        <div className="min-w-0">
                                            <div className="text-xs text-white truncate group-hover:text-amber2">
                                                {prj.name || 'Untitled'}
                                            </div>
                                            <div className="text-[10px] text-ink-muted truncate">
                                                {prj.filename}
                                            </div>
                                        </div>
                                    </button>
                                ))
                            )}
                        </div>
                    </div>
                )}

                {activeSection === 'palette' && (
                    <div className="flex-1 flex flex-col items-center justify-center text-ink-placeholder">
                        <Grid size={32} className="mb-2 opacity-50" />
                        <p className="text-xs font-semibold">Palette Browser</p>
                        <p className="text-[10px] opacity-75">Work in progress</p>
                    </div>
                )}
            </div>
        </div>
    );
});

const TabButton = ({ icon, label, active, onClick }) => (
    <button
        onClick={onClick}
        className={`flex items-center px-3 py-1 text-[10px] uppercase font-bold rounded-t-lg transition-colors border-b-2 ${
            active
                ? 'bg-white/5 text-amber2 border-amber2'
                : 'text-ink-muted hover:text-ink-primary border-transparent hover:bg-white/5'
        }`}
    >
        <span className="mr-1">{icon}</span>
        {label}
    </button>
);

DawBrowser.displayName = 'DawBrowser';

export default DawBrowser;
